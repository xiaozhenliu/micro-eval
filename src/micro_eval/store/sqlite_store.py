"""SQLite-backed store for cross-run queries and trend analysis.

Provides an indexed view over run data while preserving JSON as the source of
truth for run details. Existing JSON runs can be imported; new runs are indexed
on finalization. The SQLite DB is a derived cache — it can always be rebuilt
from the JSON files.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path, PurePosixPath

from micro_eval.decision.drift import changed_dimensions
from micro_eval.models.decision import DecisionReport
from micro_eval.models.run import RunRecord
from micro_eval.store.run_store import RunStore

# v2 (GRO-1284): per-column dimension digests and cross-run dimension drift.
SCHEMA_VERSION = 2

_SCHEMA_SQL = """\
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    project_name TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    config_hash TEXT,
    output_dir TEXT NOT NULL,
    verdict TEXT,
    confidence TEXT,
    json_path TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_configurations (
    run_id TEXT NOT NULL,
    configuration_id TEXT NOT NULL,
    pass_rate REAL,
    mean_latency_ms REAL,
    total_cost_amount REAL,
    n_cells INTEGER DEFAULT 0,
    PRIMARY KEY (run_id, configuration_id),
    FOREIGN KEY (run_id) REFERENCES runs(run_id)
);

-- One digest per (run, column, dimension), copied from
-- SameStartSnapshot.dimension_digests. Digests only; never raw config values.
CREATE TABLE IF NOT EXISTS run_configuration_dimensions (
    run_id TEXT NOT NULL,
    configuration_id TEXT NOT NULL,
    dimension TEXT NOT NULL,
    digest TEXT NOT NULL,
    PRIMARY KEY (run_id, configuration_id, dimension),
    FOREIGN KEY (run_id) REFERENCES runs(run_id)
);

-- Drift records: run_id is the later run of two consecutive runs of the column
-- (both with dimension digests) whose digest for ``dimension`` changed.
CREATE TABLE IF NOT EXISTS dimension_drift (
    run_id TEXT NOT NULL,
    configuration_id TEXT NOT NULL,
    dimension TEXT NOT NULL,
    previous_run_id TEXT NOT NULL,
    previous_digest TEXT NOT NULL,
    current_digest TEXT NOT NULL,
    PRIMARY KEY (run_id, configuration_id, dimension)
);

CREATE INDEX IF NOT EXISTS idx_run_config_id ON run_configurations(configuration_id);
CREATE INDEX IF NOT EXISTS idx_runs_created ON runs(created_at);
"""


def _dimension_rank(dimension: str) -> tuple[int, str]:
    order = ("harness", "model", "params", "subject", "environment")
    return (order.index(dimension) if dimension in order else len(order), dimension)


class SqliteStore:
    """Cross-run query layer backed by SQLite."""

    def __init__(self, project_root: Path | str, db_name: str = ".micro-eval/index.db") -> None:
        self._project_root = Path(project_root).resolve()
        self._db_path = self._project_root / db_name
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path))
        self._conn.row_factory = sqlite3.Row
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        # CREATE TABLE IF NOT EXISTS makes the v1 -> v2 table additions safe on
        # an existing database; the version row then drives the data backfill.
        self._conn.executescript(_SCHEMA_SQL)
        row = self._conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()
        if row is None:
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            self._conn.commit()
            return
        try:
            stored = int(row["value"])
        except ValueError:
            stored = 0
        if stored < SCHEMA_VERSION:
            self._migrate_to_current()

    def _migrate_to_current(self) -> None:
        """Backfill dimension digests and drift for runs indexed before v2.

        The index is a derived cache, so the data comes from each indexed run's
        run.json. A run.json that is missing, too large, outside the project
        root, reached through a symlink or unparsable is skipped; the run then
        simply has no dimension digests and takes the legacy fallback in trend
        queries.
        """
        rows = self._conn.execute("SELECT run_id, json_path FROM runs").fetchall()
        for row in rows:
            record = self._read_indexed_record(row["run_id"], row["json_path"])
            if record is None:
                continue
            self._write_dimension_digests(record)
        for config_id in self._indexed_configuration_ids():
            self._refresh_drift(config_id)
        self._conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        self._conn.commit()

    def _read_indexed_record(self, run_id: str, json_path: str) -> RunRecord | None:
        """Read an indexed run through the run store's anchored reader.

        ``json_path`` only supplies the output directory; the file itself is
        opened by ``RunStore.read_run``, which walks every segment from the
        project root with ``O_NOFOLLOW``, checks the size cap on the opened fd
        and rejects a mismatching embedded id. A check-then-open on the path
        here would let a directory swapped for a symlink between the check and
        the read redirect it outside the project.
        """
        parts = PurePosixPath(json_path).parts
        if len(parts) < 2 or parts[-1] != "run.json" or parts[-2] != run_id:
            return None
        # ``output_dir: .`` (the project root) is valid; PurePosixPath drops
        # the leading "." so only the run id and file name remain.
        output_dir = "/".join(parts[:-2]) or "."
        try:
            return RunStore(self._project_root).read_run(run_id, output_dir)
        except Exception:
            return None

    def _indexed_configuration_ids(self) -> list[str]:
        rows = self._conn.execute(
            "SELECT configuration_id FROM run_configurations "
            "UNION SELECT configuration_id FROM run_configuration_dimensions"
        ).fetchall()
        return [row["configuration_id"] for row in rows]

    def _write_dimension_digests(self, record: RunRecord) -> None:
        self._conn.execute(
            "DELETE FROM run_configuration_dimensions WHERE run_id = ?", (record.id,)
        )
        snapshot = record.same_start_snapshot
        if snapshot is None:
            return
        for config_id, digests in snapshot.dimension_digests.items():
            for dimension, digest in digests.items():
                self._conn.execute(
                    "INSERT INTO run_configuration_dimensions "
                    "(run_id, configuration_id, dimension, digest) VALUES (?, ?, ?, ?)",
                    (record.id, config_id, dimension, digest),
                )

    def _refresh_drift(self, configuration_id: str) -> None:
        """Recompute drift records of one column from the whole indexed history.

        Recomputing (rather than comparing at insert time) keeps the result
        independent of indexing order, so a rebuilt index matches the original.
        Only runs shown in the trend series (those with a run_configurations
        row) are consecutive neighbours.
        """
        runs = self._conn.execute(
            """\
            SELECT rc.run_id FROM run_configurations rc
            JOIN runs r ON rc.run_id = r.run_id
            WHERE rc.configuration_id = ?
            ORDER BY r.created_at ASC, r.run_id ASC""",
            (configuration_id,),
        ).fetchall()
        digests: dict[str, dict[str, str]] = {}
        for row in self._conn.execute(
            "SELECT run_id, dimension, digest FROM run_configuration_dimensions "
            "WHERE configuration_id = ?",
            (configuration_id,),
        ):
            digests.setdefault(row["run_id"], {})[row["dimension"]] = row["digest"]
        self._conn.execute(
            "DELETE FROM dimension_drift WHERE configuration_id = ?", (configuration_id,)
        )
        previous_id: str | None = None
        for row in runs:
            run_id = row["run_id"]
            if previous_id is not None and digests.get(previous_id) and digests.get(run_id):
                for change in changed_dimensions(digests[previous_id], digests[run_id]):
                    self._conn.execute(
                        "INSERT INTO dimension_drift (run_id, configuration_id, dimension, "
                        "previous_run_id, previous_digest, current_digest) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            run_id,
                            configuration_id,
                            change.dimension,
                            previous_id,
                            change.previous_digest,
                            change.current_digest,
                        ),
                    )
            previous_id = run_id

    def index_run(self, record: RunRecord, json_path: str | None = None) -> None:
        """Index a finalized run into SQLite."""
        verdict = record.decision.verdict if record.decision else None
        confidence = record.decision.confidence if record.decision else None
        path = json_path or f"{record.output_dir}/{record.id}/run.json"

        self._conn.execute(
            """\
            INSERT OR REPLACE INTO runs
            (run_id, project_name, status, created_at, completed_at,
             config_hash, output_dir, verdict, confidence, json_path)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                record.id,
                record.project_name,
                record.status.value if hasattr(record.status, "value") else record.status,
                record.created_at,
                record.completed_at,
                record.config_hash,
                record.output_dir,
                verdict,
                confidence,
                path,
            ),
        )

        touched = {
            row["configuration_id"]
            for row in self._conn.execute(
                "SELECT configuration_id FROM run_configurations WHERE run_id = ? "
                "UNION SELECT configuration_id FROM run_configuration_dimensions "
                "WHERE run_id = ?",
                (record.id, record.id),
            )
        }
        self._conn.execute(
            "DELETE FROM run_configurations WHERE run_id = ?", (record.id,)
        )
        if record.decision and record.decision.aggregation:
            for config_id, stats in record.decision.aggregation.per_configuration.items():
                cost_amount = None
                if stats.total_cost and stats.total_cost.amount is not None:
                    cost_amount = stats.total_cost.amount
                self._conn.execute(
                    """\
                    INSERT INTO run_configurations
                    (run_id, configuration_id, pass_rate, mean_latency_ms, total_cost_amount, n_cells)
                    VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        record.id,
                        config_id,
                        stats.pass_rate,
                        stats.mean_latency_ms,
                        cost_amount,
                        stats.n_cells,
                    ),
                )
                touched.add(config_id)
        self._write_dimension_digests(record)
        if record.same_start_snapshot is not None:
            touched.update(record.same_start_snapshot.dimension_digests)
        for config_id in sorted(touched):
            self._refresh_drift(config_id)
        self._conn.commit()

    def import_json_runs(self, output_dir: str = ".micro-eval/runs") -> int:
        """Import all JSON runs into SQLite. Returns count of imported runs."""
        runs_dir = self._project_root / output_dir
        if not runs_dir.exists():
            return 0
        count = 0
        for path in sorted(runs_dir.iterdir()):
            run_json = path / "run.json"
            if not path.is_dir() or not run_json.exists():
                continue
            try:
                record = RunRecord.model_validate_json(run_json.read_text())
                if record.decision is None:
                    # run.json embeds the committed decision; the sibling
                    # decision.json only serves old runs without one (GRO-1065
                    # plan 3.12.5: a stale projection must not override it).
                    decision_json = path / "decision.json"
                    if decision_json.exists():
                        record.decision = DecisionReport.model_validate_json(
                            decision_json.read_text()
                        )
                rel_path = str(run_json.relative_to(self._project_root))
                self.index_run(record, json_path=rel_path)
                count += 1
            except Exception:
                continue
        return count

    def trend_series(
        self, configuration_id: str, *, metric: str = "pass_rate", limit: int = 50
    ) -> list[dict]:
        """Return a time-ordered series of a metric for one configuration.

        Each entry: {run_id, created_at, value, verdict, confidence, drift_break,
        drift_basis, previous_run_id, drift_dimensions}.

        ``drift_basis`` says how the break was judged against the previous
        point: ``"dimension"`` when both runs have dimension digests (then
        ``drift_dimensions`` lists ``{dimension, previous_digest,
        current_digest}`` for every changed dimension), ``"legacy"`` when either
        run predates them (whole-run ``config_hash`` comparison, no dimension
        detail), ``None`` for the first point.
        """
        rows = self._conn.execute(
            """\
            SELECT r.run_id, r.created_at, r.verdict, r.confidence, r.config_hash,
                   rc.pass_rate, rc.mean_latency_ms, rc.total_cost_amount, rc.n_cells
            FROM run_configurations rc
            JOIN runs r ON rc.run_id = r.run_id
            WHERE rc.configuration_id = ?
            ORDER BY r.created_at ASC, r.run_id ASC
            LIMIT ?""",
            (configuration_id, limit),
        ).fetchall()
        with_dimensions = {
            row["run_id"]
            for row in self._conn.execute(
                "SELECT DISTINCT run_id FROM run_configuration_dimensions "
                "WHERE configuration_id = ?",
                (configuration_id,),
            )
        }
        drift_by_run: dict[str, list[dict]] = {}
        for row in self._conn.execute(
            "SELECT run_id, dimension, previous_digest, current_digest "
            "FROM dimension_drift WHERE configuration_id = ?",
            (configuration_id,),
        ):
            drift_by_run.setdefault(row["run_id"], []).append(
                {
                    "dimension": row["dimension"],
                    "previous_digest": row["previous_digest"],
                    "current_digest": row["current_digest"],
                }
            )

        series: list[dict] = []
        prev_hash: str | None = None
        prev_run_id: str | None = None
        for row in rows:
            value = row[metric] if metric in ("pass_rate", "mean_latency_ms", "total_cost_amount", "n_cells") else row["pass_rate"]
            basis: str | None = None
            dimensions: list[dict] = []
            if prev_run_id is None:
                drift_break = False
            elif prev_run_id in with_dimensions and row["run_id"] in with_dimensions:
                basis = "dimension"
                dimensions = sorted(
                    drift_by_run.get(row["run_id"], []),
                    key=lambda item: _dimension_rank(item["dimension"]),
                )
                drift_break = bool(dimensions)
            else:
                basis = "legacy"
                drift_break = row["config_hash"] != prev_hash
            series.append({
                "run_id": row["run_id"],
                "created_at": row["created_at"],
                "value": value,
                "verdict": row["verdict"],
                "confidence": row["confidence"],
                "drift_break": drift_break,
                "drift_basis": basis,
                "previous_run_id": prev_run_id,
                "drift_dimensions": dimensions,
            })
            prev_hash = row["config_hash"]
            prev_run_id = row["run_id"]
        return series

    def configuration_ids(self) -> list[str]:
        """Return all known configuration IDs."""
        rows = self._conn.execute(
            "SELECT DISTINCT configuration_id FROM run_configurations ORDER BY configuration_id"
        ).fetchall()
        return [row["configuration_id"] for row in rows]

    def close(self) -> None:
        self._conn.close()
