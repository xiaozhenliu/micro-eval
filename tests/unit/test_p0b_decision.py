"""P0-b decision guardrail coverage."""

from __future__ import annotations

from micro_eval.decision.summary import build_decision
from micro_eval.models.environment import CellSnapshot, SnapshotGateResult
from micro_eval.models.run import CellResult, CellStatus, RunRecord, RunStatus


def test_snapshot_gate_warning_downgrades_decision_to_not_comparable() -> None:
    record = RunRecord(
        id="run-test",
        project_name="test",
        status=RunStatus.completed,
        created_at="2026-06-02T00:00:00+00:00",
        output_dir=".micro-eval/runs",
        cells=["cell-1"],
        configurations=["baseline", "candidate"],
        results=[
            CellResult(
                cell_id="cell-1",
                run_id="run-test",
                task_id="task",
                configuration_id="baseline",
                configuration_name="baseline",
                repetition=1,
                status=CellStatus.passed,
                pass_fail="pass",
                evidence_refs=["evidence-1"],
                evaluation_refs=["eval-1"],
                cell_snapshot=CellSnapshot(workspace_path="/tmp/a", timestamp="now"),
                snapshot_gate_result=SnapshotGateResult(status="warn", mismatch_fields=["git_commit"]),
            )
        ],
    )

    decision = build_decision(record)

    assert decision.verdict.value == "not_comparable"
    assert any("snapshot gate warning" in caveat for caveat in decision.caveats)


def _record(gates: dict[str, SnapshotGateResult | None]) -> RunRecord:
    """Two-column completed run; one repetition per column, validator-less core fields only."""
    results = [
        CellResult(
            cell_id=f"cell-{cid}",
            run_id="run-test",
            task_id="task",
            configuration_id=cid,
            configuration_name=cid,
            repetition=1,
            status=CellStatus.passed,
            pass_fail="pass",
            evidence_refs=["evidence-1"],
            evaluation_refs=["eval-1"],
            cell_snapshot=CellSnapshot(workspace_path="/tmp/a", timestamp="now"),
            snapshot_gate_result=gate,
        )
        for cid, gate in gates.items()
    ]
    return RunRecord(
        id="run-test",
        project_name="test",
        status=RunStatus.completed,
        created_at="2026-06-02T00:00:00+00:00",
        output_dir=".micro-eval/runs",
        cells=[r.cell_id for r in results],
        configurations=list(gates),
        configuration_roles={"a": "baseline", "b": "candidate"},
        results=results,
    )


_NOTE = "seatbelt applies OS policy; host-readable files are not confidential"


def test_caveat_only_warn_does_not_force_not_comparable() -> None:
    gate = lambda: SnapshotGateResult(status="warn", caveats=[_NOTE])  # noqa: E731
    decision = build_decision(_record({"a": gate(), "b": gate()}))
    assert decision.verdict.value != "not_comparable"
    assert f"snapshot gate caveat: {_NOTE}" in decision.caveats
    assert not any("snapshot gate warning" in c for c in decision.caveats)
    assert decision.confidence == "low"


def test_caveat_difference_between_columns_is_not_comparable() -> None:
    record = _record({
        "a": SnapshotGateResult(status="warn", caveats=[_NOTE]),
        "b": SnapshotGateResult(status="pass"),
    })
    decision = build_decision(record)
    assert decision.verdict.value == "not_comparable"
    assert "same isolation" in decision.recommended_action
    assert "same-start" not in decision.recommended_action


def test_cleanup_failure_alone_does_not_block() -> None:
    cleanup = "workspace cleanup failed; inspect cleanup_error"
    decision = build_decision(_record({
        "a": SnapshotGateResult(status="warn", caveats=[cleanup]),
        "b": SnapshotGateResult(status="pass"),
    }))
    assert decision.verdict.value != "not_comparable"


def test_mismatch_with_caveats_still_not_comparable() -> None:
    decision = build_decision(_record({
        "a": SnapshotGateResult(status="warn", mismatch_fields=["subject_digest"], caveats=[_NOTE]),
        "b": SnapshotGateResult(status="warn", caveats=[_NOTE]),
    }))
    assert decision.verdict.value == "not_comparable"
    assert "same-start" in decision.recommended_action


def test_missing_snapshot_is_not_comparable() -> None:
    gate = lambda: SnapshotGateResult(  # noqa: E731
        status="warn", mismatch_fields=["same_start_snapshot"], caveats=["missing same-start snapshot"]
    )
    assert build_decision(_record({"a": gate(), "b": gate()})).verdict.value == "not_comparable"


def test_post_run_observation_caveat_on_one_column_does_not_block() -> None:
    decision = build_decision(_record({
        "a": SnapshotGateResult(status="warn", caveats=[_NOTE]),
        "b": SnapshotGateResult(status="warn", caveats=[_NOTE, "diff_truncated"]),
    }))
    assert decision.verdict.value != "not_comparable"
    assert "snapshot gate caveat: diff_truncated" in decision.caveats


def test_isolation_caveat_classifier_matches_engine_texts() -> None:
    from micro_eval.models.environment import OS_POLICY_FALLBACK_PREFIX, is_isolation_caveat

    assert is_isolation_caveat(f"{OS_POLICY_FALLBACK_PREFIX} on Linux; ran at logical")
    for name in ("seatbelt", "bubblewrap"):
        assert is_isolation_caveat(f"{name} applies OS policy to setup, agent and command validation; x")
    for name in ("e2b", "modal"):
        assert is_isolation_caveat(f"{name} executes in a dedicated remote sandbox; x")
    assert not is_isolation_caveat("diff_truncated")
    assert not is_isolation_caveat("workspace cleanup failed; inspect cleanup_error")
