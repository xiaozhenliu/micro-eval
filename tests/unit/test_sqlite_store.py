"""SQLite store and trend analysis tests (P3-e acceptance).

Verifies:
  - SqliteStore can index a RunRecord and query it back.
  - JSON runs can be imported into SQLite.
  - Trend series returns time-ordered points with drift breakpoints.
  - Configuration drift is marked correctly in trend data.
  - Legacy JSON compatibility is preserved (JSON remains source of truth).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from micro_eval.decision.aggregation import build_aggregation
from micro_eval.decision.summary import build_decision
from micro_eval.decision.trend import TrendSeries, compute_trend
from micro_eval.models.run import CellResult, CellStatus, RunRecord, RunStatus
from micro_eval.store.sqlite_store import SqliteStore


def _make_run(
    run_id: str,
    config_id: str = "cfg-a",
    created_at: str = "2026-06-14T00:00:00Z",
    pass_rate: float | None = 0.8,
    config_hash: str = "hash1",
) -> RunRecord:
    results = [
        CellResult(
            cell_id=f"{run_id}::task1::{config_id}::1",
            run_id=run_id,
            task_id="task1",
            configuration_id=config_id,
            configuration_name=config_id,
            repetition=1,
            status=CellStatus.passed,
            score=1.0,
            pass_fail="pass",
        ),
    ]
    record = RunRecord(
        id=run_id,
        project_name="test",
        status=RunStatus.completed,
        created_at=created_at,
        completed_at=created_at,
        output_dir=".micro-eval/runs",
        config_hash=config_hash,
        tasks=["task1"],
        configurations=[config_id],
        cells=[results[0].cell_id],
        results=results,
    )
    record.decision = build_decision(record)
    return record


class TestSqliteStore:
    def test_index_and_query(self, tmp_path: Path) -> None:
        store = SqliteStore(tmp_path)
        record = _make_run("run-001")
        store.index_run(record)
        series = store.trend_series("cfg-a")
        assert len(series) == 1
        assert series[0]["run_id"] == "run-001"
        store.close()

    def test_multiple_runs_ordered_by_time(self, tmp_path: Path) -> None:
        store = SqliteStore(tmp_path)
        store.index_run(_make_run("run-001", created_at="2026-06-14T01:00:00Z"))
        store.index_run(_make_run("run-002", created_at="2026-06-14T02:00:00Z"))
        store.index_run(_make_run("run-003", created_at="2026-06-14T03:00:00Z"))
        series = store.trend_series("cfg-a")
        assert [p["run_id"] for p in series] == ["run-001", "run-002", "run-003"]
        store.close()

    def test_drift_break_on_config_hash_change(self, tmp_path: Path) -> None:
        store = SqliteStore(tmp_path)
        store.index_run(_make_run("run-001", created_at="2026-06-14T01:00:00Z", config_hash="h1"))
        store.index_run(_make_run("run-002", created_at="2026-06-14T02:00:00Z", config_hash="h2"))
        store.index_run(_make_run("run-003", created_at="2026-06-14T03:00:00Z", config_hash="h2"))
        series = store.trend_series("cfg-a")
        assert series[0]["drift_break"] is False
        assert series[1]["drift_break"] is True
        assert series[2]["drift_break"] is False
        store.close()

    def test_configuration_ids(self, tmp_path: Path) -> None:
        store = SqliteStore(tmp_path)
        store.index_run(_make_run("run-001", config_id="alpha"))
        store.index_run(_make_run("run-002", config_id="beta"))
        ids = store.configuration_ids()
        assert "alpha" in ids
        assert "beta" in ids
        store.close()

    def test_import_json_runs(self, tmp_path: Path) -> None:
        runs_dir = tmp_path / ".micro-eval" / "runs"
        run_dir = runs_dir / "run-import-test"
        run_dir.mkdir(parents=True)
        record = _make_run("run-import-test")
        (run_dir / "run.json").write_text(record.model_dump_json(indent=2))
        if record.decision:
            (run_dir / "decision.json").write_text(record.decision.model_dump_json(indent=2))

        store = SqliteStore(tmp_path)
        count = store.import_json_runs()
        assert count == 1
        series = store.trend_series("cfg-a")
        assert len(series) == 1
        store.close()


class TestComputeTrend:
    def test_compute_trend_returns_series(self, tmp_path: Path) -> None:
        store = SqliteStore(tmp_path)
        store.index_run(_make_run("run-001", created_at="2026-06-14T01:00:00Z"))
        store.index_run(_make_run("run-002", created_at="2026-06-14T02:00:00Z"))
        store.close()

        trend = compute_trend(tmp_path, "cfg-a")
        assert isinstance(trend, TrendSeries)
        assert len(trend.points) == 2
        assert trend.configuration_id == "cfg-a"

    def test_drift_count_is_correct(self, tmp_path: Path) -> None:
        store = SqliteStore(tmp_path)
        store.index_run(_make_run("run-001", created_at="2026-06-14T01:00:00Z", config_hash="h1"))
        store.index_run(_make_run("run-002", created_at="2026-06-14T02:00:00Z", config_hash="h2"))
        store.index_run(_make_run("run-003", created_at="2026-06-14T03:00:00Z", config_hash="h3"))
        store.close()

        trend = compute_trend(tmp_path, "cfg-a")
        assert trend.drift_count == 2


class TestDimensionIndex:
    """GRO-1284: dimension digests, drift records, migration and rebuild."""

    @staticmethod
    def _run(run_id: str, created_at: str, subject: str | None) -> RunRecord:
        from micro_eval.models.environment import SameStartSnapshot

        record = _make_run(run_id, created_at=created_at)
        if subject is not None:
            digests = {name: name[0] * 64 for name in ("harness", "model", "params", "environment")}
            digests["subject"] = subject * 64
            record.same_start_snapshot = SameStartSnapshot(dimension_digests={"cfg-a": digests})
        return record

    @staticmethod
    def _write_json(root: Path, record: RunRecord) -> None:
        run_dir = root / ".micro-eval" / "runs" / record.id
        run_dir.mkdir(parents=True)
        (run_dir / "run.json").write_text(record.model_dump_json(indent=2))

    def test_index_stores_digests_and_drift(self, tmp_path: Path) -> None:
        store = SqliteStore(tmp_path)
        store.index_run(self._run("run-1", "2026-06-14T01:00:00Z", "a"))
        store.index_run(self._run("run-2", "2026-06-14T02:00:00Z", "b"))
        digest_rows = store._conn.execute(  # noqa: SLF001
            "SELECT COUNT(*) FROM run_configuration_dimensions"
        ).fetchone()[0]
        drift = store._conn.execute(  # noqa: SLF001
            "SELECT run_id, dimension, previous_run_id FROM dimension_drift"
        ).fetchall()
        store.close()
        assert digest_rows == 10
        assert [tuple(row) for row in drift] == [("run-2", "subject", "run-1")]

    def test_drift_is_independent_of_indexing_order(self, tmp_path: Path) -> None:
        store = SqliteStore(tmp_path)
        store.index_run(self._run("run-2", "2026-06-14T02:00:00Z", "b"))
        store.index_run(self._run("run-1", "2026-06-14T01:00:00Z", "a"))
        series = store.trend_series("cfg-a")
        store.close()
        assert [p["run_id"] for p in series] == ["run-1", "run-2"]
        assert [p["drift_break"] for p in series] == [False, True]
        assert series[1]["drift_dimensions"][0]["dimension"] == "subject"

    def test_v1_database_is_upgraded_and_backfilled(self, tmp_path: Path) -> None:
        import sqlite3

        records = [
            self._run("run-1", "2026-06-14T01:00:00Z", "a"),
            self._run("run-2", "2026-06-14T02:00:00Z", "b"),
            self._run("run-3", "2026-06-14T03:00:00Z", None),
        ]
        for record in records:
            self._write_json(tmp_path, record)
        # Build a v1 index: the old tables only, no dimension data.
        db_path = tmp_path / ".micro-eval" / "index.db"
        conn = sqlite3.connect(db_path)
        conn.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE runs (run_id TEXT PRIMARY KEY, project_name TEXT NOT NULL,
                status TEXT NOT NULL, created_at TEXT NOT NULL, completed_at TEXT,
                config_hash TEXT, output_dir TEXT NOT NULL, verdict TEXT, confidence TEXT,
                json_path TEXT NOT NULL);
            CREATE TABLE run_configurations (run_id TEXT NOT NULL,
                configuration_id TEXT NOT NULL, pass_rate REAL, mean_latency_ms REAL,
                total_cost_amount REAL, n_cells INTEGER DEFAULT 0,
                PRIMARY KEY (run_id, configuration_id));
            INSERT INTO meta VALUES ('schema_version', '1');
            """
        )
        for record in records:
            conn.execute(
                "INSERT INTO runs VALUES (?, 'test', 'completed', ?, ?, ?, ?, ?, ?, ?)",
                (record.id, record.created_at, record.created_at, record.config_hash,
                 record.output_dir, record.decision.verdict.value if record.decision else None,
                 record.decision.confidence if record.decision else None,
                 f".micro-eval/runs/{record.id}/run.json"),
            )
            conn.execute(
                "INSERT INTO run_configurations VALUES (?, 'cfg-a', 1.0, NULL, NULL, 1)",
                (record.id,),
            )
        conn.commit()
        conn.close()

        store = SqliteStore(tmp_path)
        upgraded = store.trend_series("cfg-a")
        version = store._conn.execute(  # noqa: SLF001
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()[0]
        store.close()

        assert version == "2"
        assert [p["drift_basis"] for p in upgraded] == [None, "dimension", "legacy"]
        assert [p["drift_break"] for p in upgraded] == [False, True, False]

        # A rebuilt index (fresh database, same JSON) gives the same series.
        db_path.unlink()
        fresh = SqliteStore(tmp_path)
        try:
            fresh.import_json_runs()
            assert fresh.trend_series("cfg-a") == upgraded
        finally:
            fresh.close()

    def test_migration_ignores_unreadable_or_outside_json_paths(self, tmp_path: Path) -> None:
        import sqlite3

        db_path = tmp_path / ".micro-eval" / "index.db"
        db_path.parent.mkdir(parents=True)
        conn = sqlite3.connect(db_path)
        conn.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE runs (run_id TEXT PRIMARY KEY, project_name TEXT NOT NULL,
                status TEXT NOT NULL, created_at TEXT NOT NULL, completed_at TEXT,
                config_hash TEXT, output_dir TEXT NOT NULL, verdict TEXT, confidence TEXT,
                json_path TEXT NOT NULL);
            INSERT INTO meta VALUES ('schema_version', '1');
            INSERT INTO runs VALUES ('r1', 'p', 'completed', '2026-06-14', NULL, 'h', 'o', NULL, NULL, '../outside.json');
            INSERT INTO runs VALUES ('r2', 'p', 'completed', '2026-06-14', NULL, 'h', 'o', NULL, NULL, 'missing.json');
            """
        )
        conn.commit()
        conn.close()

        store = SqliteStore(tmp_path)
        count = store._conn.execute(  # noqa: SLF001
            "SELECT COUNT(*) FROM run_configuration_dimensions"
        ).fetchone()[0]
        store.close()
        assert count == 0

    def test_migration_skips_run_dirs_reached_through_symlinks(self, tmp_path: Path) -> None:
        # The migration reads through RunStore.read_run (per-segment O_NOFOLLOW),
        # so a run directory that is a symlink is skipped whether it points
        # inside or outside the project. A resolve-then-open check would accept
        # the inside case and could be raced into the outside one.
        import sqlite3

        runs = tmp_path / "project" / ".micro-eval" / "runs"
        runs.mkdir(parents=True)
        project = tmp_path / "project"
        inside = project / "elsewhere" / "run-in"
        outside = tmp_path / "outside" / "run-out"
        for target, run_id in ((inside, "run-in"), (outside, "run-out")):
            target.mkdir(parents=True)
            record = self._run(run_id, "2026-06-14T01:00:00Z", "a")
            (target / "run.json").write_text(record.model_dump_json(indent=2))
            (runs / run_id).symlink_to(target, target_is_directory=True)

        db_path = project / ".micro-eval" / "index.db"
        conn = sqlite3.connect(db_path)
        conn.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE runs (run_id TEXT PRIMARY KEY, project_name TEXT NOT NULL,
                status TEXT NOT NULL, created_at TEXT NOT NULL, completed_at TEXT,
                config_hash TEXT, output_dir TEXT NOT NULL, verdict TEXT, confidence TEXT,
                json_path TEXT NOT NULL);
            INSERT INTO meta VALUES ('schema_version', '1');
            INSERT INTO runs VALUES ('run-in', 'p', 'completed', '2026-06-14', NULL, 'h',
                '.micro-eval/runs', NULL, NULL, '.micro-eval/runs/run-in/run.json');
            INSERT INTO runs VALUES ('run-out', 'p', 'completed', '2026-06-14', NULL, 'h',
                '.micro-eval/runs', NULL, NULL, '.micro-eval/runs/run-out/run.json');
            """
        )
        conn.commit()
        conn.close()

        store = SqliteStore(project)
        count = store._conn.execute(  # noqa: SLF001
            "SELECT COUNT(*) FROM run_configuration_dimensions"
        ).fetchone()[0]
        store.close()
        assert count == 0

    def test_migration_reads_runs_written_to_the_project_root(self, tmp_path: Path) -> None:
        # ``output_dir: .`` is a valid config: runs live at <root>/<run_id>/ and
        # json_path is "<run_id>/run.json" (or "./<run_id>/run.json"). The
        # migration must backfill them exactly like a rebuilt index does.
        import sqlite3

        records = [
            self._run("run-1", "2026-06-14T01:00:00Z", "a"),
            self._run("run-2", "2026-06-14T02:00:00Z", "b"),
        ]
        for record in records:
            record.output_dir = "."
            run_dir = tmp_path / record.id
            run_dir.mkdir()
            (run_dir / "run.json").write_text(record.model_dump_json(indent=2))
        db_path = tmp_path / ".micro-eval" / "index.db"
        db_path.parent.mkdir()
        conn = sqlite3.connect(db_path)
        conn.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE runs (run_id TEXT PRIMARY KEY, project_name TEXT NOT NULL,
                status TEXT NOT NULL, created_at TEXT NOT NULL, completed_at TEXT,
                config_hash TEXT, output_dir TEXT NOT NULL, verdict TEXT, confidence TEXT,
                json_path TEXT NOT NULL);
            CREATE TABLE run_configurations (run_id TEXT NOT NULL,
                configuration_id TEXT NOT NULL, pass_rate REAL, mean_latency_ms REAL,
                total_cost_amount REAL, n_cells INTEGER DEFAULT 0,
                PRIMARY KEY (run_id, configuration_id));
            INSERT INTO meta VALUES ('schema_version', '1');
            """
        )
        for record, json_path in zip(records, ("./run-1/run.json", "run-2/run.json")):
            conn.execute(
                "INSERT INTO runs VALUES (?, 'test', 'completed', ?, ?, ?, '.', ?, ?, ?)",
                (record.id, record.created_at, record.created_at, record.config_hash,
                 record.decision.verdict.value if record.decision else None,
                 record.decision.confidence if record.decision else None, json_path),
            )
            conn.execute(
                "INSERT INTO run_configurations VALUES (?, 'cfg-a', 1.0, NULL, NULL, 1)",
                (record.id,),
            )
        conn.commit()
        conn.close()

        store = SqliteStore(tmp_path)
        upgraded = store.trend_series("cfg-a")
        store.close()
        assert [p["drift_basis"] for p in upgraded] == [None, "dimension"]
        assert upgraded[1]["drift_dimensions"][0]["dimension"] == "subject"

        db_path.unlink()
        fresh = SqliteStore(tmp_path)
        try:
            fresh.import_json_runs(".")
            assert fresh.trend_series("cfg-a") == upgraded
        finally:
            fresh.close()


def test_trend_index_leaves_setup_failed_cells_out_of_the_pass_rate(tmp_path: Path) -> None:
    """GRO-1292: a setup failure never reached the agent, so it is not a failed sample."""
    record = _make_run("run-sf")
    ok = record.results[0]
    failed = ok.model_copy(update={
        "cell_id": "run-sf::task1::cfg-a::2", "repetition": 2, "status": CellStatus.error,
        "pass_fail": None, "failure_mode": "setup_failed",
    })
    record.results = [ok, failed]
    record.cells = [ok.cell_id, failed.cell_id]
    record.decision = build_decision(record)
    store = SqliteStore(tmp_path)
    store.index_run(record)
    series = store.trend_series("cfg-a")
    assert series[0]["value"] == 1.0
    store.close()
