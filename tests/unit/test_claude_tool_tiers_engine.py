"""Engine side of quick compare tool tiers (GRO-1238).

Covers the sandbox hold in the cell lifecycle (a recognised tier column whose
task asked for os_policy must not run unsandboxed), the evidence factory, and
the decision caveats derived from the evidence.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from micro_eval.decision.summary import TOOL_COMPARISON_NOTE, build_decision
from micro_eval.engine.cell_lifecycle import CellLifecycle
from micro_eval.engine.claude_tool_tiers import argv_for_tier
from micro_eval.engine.providers.base import IsolationLevel, WorkspaceHandle
from micro_eval.engine.workspace import WorkspaceError
from micro_eval.models.artifact import EvidenceItem
from micro_eval.models.run import CellResult, CellStatus, RunRecord, RunStatus


def _cell(argv: list[str], isolation: IsolationLevel) -> SimpleNamespace:
    workspace = SimpleNamespace(isolation_level=isolation)
    return SimpleNamespace(
        configuration=SimpleNamespace(agent=SimpleNamespace(command=argv)),
        effective_workspace=lambda: workspace,
    )


def _prepared(level: IsolationLevel, tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(handle=WorkspaceHandle(
        workspace_path=tmp_path, provider_name="seatbelt" if level == IsolationLevel.os_policy else "git_worktree",
        isolation_level=level,
    ))


@pytest.mark.parametrize("tier", ["edit", "web", "shell"])
def test_recognised_tier_column_must_get_the_sandbox_it_requested(tier: str, tmp_path: Path) -> None:
    cell = _cell(argv_for_tier(tier), IsolationLevel.os_policy)
    degraded = _prepared(IsolationLevel.logical, tmp_path)
    with pytest.raises(WorkspaceError, match="os_policy sandbox"):
        CellLifecycle._apply_claude_tool_sandbox(cell, degraded)

    sandboxed = _prepared(IsolationLevel.os_policy, tmp_path)
    CellLifecycle._apply_claude_tool_sandbox(cell, sandboxed)
    assert sandboxed.handle.metadata["sandbox_profile"] == "claude_code_shell"
    assert json.loads(sandboxed.handle.metadata["sandbox_extra_writable_paths"]) == []


def test_logical_task_and_foreign_argv_are_left_alone(tmp_path: Path) -> None:
    logical = _prepared(IsolationLevel.logical, tmp_path)
    CellLifecycle._apply_claude_tool_sandbox(_cell(argv_for_tier("web"), IsolationLevel.logical), logical)
    assert "sandbox_profile" not in logical.handle.metadata
    # An ordinary project's own os_policy cell keeps today's behaviour.
    sandboxed = _prepared(IsolationLevel.os_policy, tmp_path)
    CellLifecycle._apply_claude_tool_sandbox(_cell(["python", "agent.py"], IsolationLevel.os_policy), sandboxed)
    assert "sandbox_profile" not in sandboxed.handle.metadata
    degraded = _prepared(IsolationLevel.logical, tmp_path)
    CellLifecycle._apply_claude_tool_sandbox(_cell(["python", "agent.py"], IsolationLevel.os_policy), degraded)


def _evidence(cell_id: str, tier: str, **extra: object) -> EvidenceItem:
    metadata: dict = {
        "tier": tier, "sandbox_provider": "seatbelt", "extra_writable_paths": "[]",
        "unsandboxed": False, "confirmed_unsandboxed": False,
    }
    metadata.update(extra)
    return EvidenceItem(
        evidence_id=f"{cell_id}::evidence::tool-permissions", kind="tool_permissions",
        summary="x", cell_id=cell_id, metadata=metadata,
    )


def _result(cell_id: str, config_id: str) -> CellResult:
    return CellResult(
        cell_id=cell_id, run_id="r", task_id="t", configuration_id=config_id,
        configuration_name=config_id, repetition=1, status=CellStatus.passed,
    )


def _record(tiers: dict[str, str], **extra: object) -> RunRecord:
    record = RunRecord(
        id="r", project_name="p", status=RunStatus.completed, created_at="t", output_dir="o", config_hash="h",
        configuration_roles={"a": "baseline", "b": "candidate"},
        results=[_result(f"c-{cid}", cid) for cid in tiers],
        evidence=[_evidence(f"c-{cid}", tier, **extra) for cid, tier in tiers.items()],
    )
    return record


def test_edit_only_run_gets_no_tool_caveats() -> None:
    report = build_decision(_record({"a": "edit", "b": "edit"}))
    assert not any(c.startswith("tool_permissions") for c in report.caveats)
    assert not report.recommended_action.startswith(TOOL_COMPARISON_NOTE)


def test_web_and_shell_caveats_and_tier_only_note() -> None:
    report = build_decision(_record({"a": "edit", "b": "shell"}))
    text = " | ".join(report.caveats)
    assert "tool_permissions:web" in text and "internal network addresses" in text
    assert "limits writes only" in text and "extra writable paths beyond the cell workspace: none" in text
    assert report.recommended_action.startswith(TOOL_COMPARISON_NOTE)


def test_different_subjects_do_not_claim_a_tool_only_comparison() -> None:
    record = _record({"a": "web", "b": "shell"})
    mount = {"kind": "skill", "root_alias": "r", "relative_path": "s", "name": "s", "digest": "d1",
             "file_count": 1, "total_bytes": 1, "mount_path": ".claude/skills/s"}
    record.results[1] = CellResult.model_validate(
        {**record.results[1].model_dump(), "subject_mount": mount}
    )
    report = build_decision(record)
    assert not report.recommended_action.startswith(TOOL_COMPARISON_NOTE)
    assert not any("comparison:" in c for c in report.caveats)


def test_unsandboxed_and_bubblewrap_are_stated_honestly() -> None:
    unsandboxed = build_decision(_record({"a": "edit", "b": "shell"}, unsandboxed=True, confirmed_unsandboxed=True))
    assert any("WITHOUT an OS sandbox" in c and "no confirmation" not in c for c in unsandboxed.caveats)
    unconfirmed = build_decision(_record({"a": "edit", "b": "shell"}, unsandboxed=True))
    assert any("no confirmation recorded" in c for c in unconfirmed.caveats)
    linux = build_decision(_record({"a": "edit", "b": "shell"}, sandbox_provider="bubblewrap"))
    assert any("Bubblewrap was not verified" in c for c in linux.caveats)
    extra = build_decision(_record({"a": "edit", "b": "shell"}, extra_writable_paths='["/x/y"]'))
    assert any("paths beyond the cell workspace: /x/y" in c for c in extra.caveats)


def test_blocked_cell_is_not_reported_as_an_unsandboxed_run() -> None:
    report = build_decision(_record({"a": "edit", "b": "shell"}, agent_started=False, unsandboxed=False))
    text = " | ".join(report.caveats)
    assert "tool_permissions:blocked" in text and "agent never ran in it" in text
    assert "WITHOUT an OS sandbox" not in text


def test_evidence_records_whether_the_agent_actually_started(tmp_path: Path) -> None:
    from micro_eval.models.task import NetworkPolicy

    handle = WorkspaceHandle(workspace_path=tmp_path, provider_name="git_worktree", isolation_level=IsolationLevel.logical)
    workspace = SimpleNamespace(isolation_level=IsolationLevel.logical, network_policy=NetworkPolicy.full)
    cell = SimpleNamespace(
        cell_id="c1",
        configuration=SimpleNamespace(agent=SimpleNamespace(command=argv_for_tier("shell"))),
        effective_workspace=lambda: workspace,
    )
    owner = SimpleNamespace(plan=SimpleNamespace(server_context=None))
    prepared = SimpleNamespace(handle=handle)
    ran = CellLifecycle._tool_permissions_evidence(owner, cell, prepared, "p", agent_invoked=True)
    stopped = CellLifecycle._tool_permissions_evidence(owner, cell, prepared, "p", agent_invoked=False)
    assert ran.metadata["agent_started"] is True and ran.metadata["unsandboxed"] is True
    assert stopped.metadata["agent_started"] is False and stopped.metadata["unsandboxed"] is False
    assert stopped.status == "error"
