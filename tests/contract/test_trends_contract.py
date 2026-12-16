"""Trends API contract (GRO-1284): per-column, per-dimension breakpoints.

One deterministic scenario is indexed with the real ``SqliteStore`` and read
with ``compute_all_trends``. The checked-in SQL dump (``trends/index.sql``) and
the expected response (``trends/expected.json``) are the shared fixture: the
Python reader must reproduce ``expected.json`` from a fresh index, and the
Next.js route test (``ui/src/__tests__/trends-route.test.ts``) loads the same
files, so the two readers cannot drift apart. Set
``MICRO_EVAL_UPDATE_TRENDS_FIXTURE=1`` to rewrite the fixture after an
intentional change.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import asdict
from pathlib import Path

from micro_eval.decision.trend import compute_all_trends
from micro_eval.models.decision import AggregationResult, ConfigurationStats, DecisionReport, DecisionStatus
from micro_eval.models.environment import SameStartSnapshot
from micro_eval.models.run import RunRecord, RunStatus
from micro_eval.store.sqlite_store import SqliteStore

FIXTURE_DIR = Path(__file__).parent / "trends"
DIMENSIONS = ("harness", "model", "params", "subject", "environment")


def _column(**overrides: str) -> dict[str, str]:
    return {**{name: name[0] * 64 for name in DIMENSIONS}, **overrides}


def _run(run_id: str, day: int, columns: dict[str, dict[str, str]] | None, chash: str) -> RunRecord:
    created_at = f"2026-06-{day:02d}T10:00:00+00:00"
    stats = {
        cid: ConfigurationStats(n_cells=2, n_successful=2, pass_rate=0.5 + day / 100)
        for cid in ("base", "cand")
    }
    record = RunRecord(
        id=run_id,
        project_name="trends-contract",
        status=RunStatus.completed,
        created_at=created_at,
        completed_at=created_at,
        output_dir=".micro-eval/runs",
        config_hash=chash,
        decision=DecisionReport(
            decision_report_id=f"{run_id}::decision",
            verdict=DecisionStatus.inconclusive,
            confidence="low",
            timestamp=created_at,
            aggregation=AggregationResult(per_configuration=stats),
        ),
    )
    if columns is not None:
        record.same_start_snapshot = SameStartSnapshot(dimension_digests=columns)
    return record


def _scenario() -> list[RunRecord]:
    steady = {"base": _column(), "cand": _column()}
    return [
        # Two old runs (no dimension digests): whole-run hash comparison.
        _run("run-01", 1, None, "hash-a"),
        _run("run-02", 2, None, "hash-b"),
        # First run with digests: old -> new pair uses the legacy comparison.
        _run("run-03", 3, steady, "hash-b"),
        # Candidate skill content changes; the run hash moves for other reasons too.
        _run("run-04", 4, {"base": _column(), "cand": _column(subject="x" * 64)}, "hash-c"),
        # Only the run hash moves (e.g. repetitions): no dimension drift.
        _run("run-05", 5, {"base": _column(), "cand": _column(subject="x" * 64)}, "hash-d"),
        # Harness and environment change together on the candidate.
        _run("run-06", 6, {
            "base": _column(),
            "cand": _column(subject="x" * 64, harness="y" * 64, environment="z" * 64),
        }, "hash-d"),
    ]


def _build(tmp_path: Path) -> tuple[str, str]:
    store = SqliteStore(tmp_path)
    try:
        for record in _scenario():
            store.index_run(record, json_path=f".micro-eval/runs/{record.id}/run.json")
    finally:
        store.close()
    conn = sqlite3.connect(tmp_path / ".micro-eval" / "index.db")
    try:
        dump = "\n".join(conn.iterdump()) + "\n"
    finally:
        conn.close()
    expected = json.dumps(
        [asdict(series) for series in compute_all_trends(tmp_path)], indent=2, sort_keys=True
    ) + "\n"
    return dump, expected


def test_trends_fixture_matches_fresh_index(tmp_path: Path) -> None:
    dump, expected = _build(tmp_path)
    if os.environ.get("MICRO_EVAL_UPDATE_TRENDS_FIXTURE"):
        FIXTURE_DIR.mkdir(exist_ok=True)
        (FIXTURE_DIR / "index.sql").write_text(dump, encoding="utf-8")
        (FIXTURE_DIR / "expected.json").write_text(expected, encoding="utf-8")
    assert (FIXTURE_DIR / "index.sql").read_text(encoding="utf-8") == dump
    assert (FIXTURE_DIR / "expected.json").read_text(encoding="utf-8") == expected


def test_trends_response_shape_and_content(tmp_path: Path) -> None:
    _build(tmp_path)
    series = {s["configuration_id"]: s for s in json.loads(
        (FIXTURE_DIR / "expected.json").read_text(encoding="utf-8")
    )}
    assert series["base"]["breakpoints"][0]["basis"] == "legacy"
    cand = series["cand"]
    assert [(b["run_id"], b["basis"], b["dimensions"]) for b in cand["breakpoints"]] == [
        ("run-02", "legacy", []),
        ("run-04", "dimension", ["subject"]),
        ("run-06", "dimension", ["harness", "environment"]),
    ]
    assert cand["dimension_breakpoints"] == {
        "subject": ["run-04"], "harness": ["run-06"], "environment": ["run-06"],
    }
    # run-05 moved only the run hash: judged per dimension, so not a breakpoint.
    run_05 = next(p for p in cand["points"] if p["run_id"] == "run-05")
    assert run_05["drift_basis"] == "dimension" and run_05["drift_break"] is False
