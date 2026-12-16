"""Decision report persistence and compatibility coverage."""

from __future__ import annotations

import json
from pathlib import Path

from micro_eval.models.decision import DecisionReport, DecisionStatus
from micro_eval.models.run import RunRecord, RunStatus
from micro_eval.store.run_store import RunStore


def _record() -> RunRecord:
    return RunRecord(
        id="run-store-test",
        project_name="store-test",
        status=RunStatus.completed,
        created_at="2026-06-12T10:30:00+00:00",
        output_dir=".micro-eval/runs",
        decision=DecisionReport(
            decision_report_id="run-store-test::decision::20260612T103000Z",
            verdict=DecisionStatus.inconclusive,
            confidence="low",
            timestamp="20260612T103000Z",
        ),
    )


def test_run_store_writes_decision_json_but_embedded_decision_wins(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    record = _record()

    store.write_run(record)
    decision_path = tmp_path / ".micro-eval" / "runs" / record.id / "decision.json"
    assert decision_path.exists()

    # decision.json is a rebuildable projection; run.json is the atomic commit
    # boundary (GRO-1065 plan 3.12.5). A stale sibling (e.g. written before a
    # committed vote) must never override the embedded decision.
    raw = json.loads(decision_path.read_text())
    raw["verdict"] = "not_comparable"
    decision_path.write_text(json.dumps(raw))

    loaded = store.read_run(record.id)

    assert loaded.decision is not None
    assert loaded.decision.verdict == DecisionStatus.inconclusive
    assert loaded.decision.decision_report_id == "run-store-test::decision::20260612T103000Z"


def test_run_store_falls_back_to_sibling_decision_when_embedded_missing(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    record = _record()
    run_dir = store.run_dir(record.id, record.output_dir)
    run_dir.mkdir(parents=True)
    embedded = record.model_dump(mode="json")
    embedded["decision"] = None
    (run_dir / "run.json").write_text(json.dumps(embedded, indent=2))
    (run_dir / "decision.json").write_text(record.decision.model_dump_json(indent=2))

    loaded = store.read_run(record.id)

    assert loaded.decision is not None
    assert loaded.decision.verdict == DecisionStatus.inconclusive
