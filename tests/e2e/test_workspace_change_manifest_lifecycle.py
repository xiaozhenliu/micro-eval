"""Lifecycle wiring of the workspace change manifest (GRO-1245)."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from micro_eval.config.planner import build_run_plan
from micro_eval.engine import cell_lifecycle
from micro_eval.engine.change_manifest import ManifestUnavailable, WorkspaceChanges
from micro_eval.engine.kernel import ExecutionKernel
from micro_eval.models.configuration import AgentSpec, ConfigurationSpec, Guardrails, ProjectConfigV2
from micro_eval.models.task import TaskSpec, WorkspaceSpec, WorkspaceType

AGENT = (
    "from pathlib import Path; import os; "
    "Path('mod.txt').write_text('after'); Path('new.txt').write_text('n'); "
    "Path('gone.txt').unlink(); Path('run.sh').chmod(0o755); "
    "os.symlink('/etc/passwd', 'link')"
)
VALIDATOR_SENTINEL = (
    "from pathlib import Path; Path('validator-sentinel.txt').write_text('v')"
)


def _config(command: list[str]) -> ProjectConfigV2:
    config = ProjectConfigV2(
        project_name="manifest-test",
        configurations=[ConfigurationSpec(id="agent", name="agent", agent=AgentSpec(name="agent", command=command))],
        guardrails=Guardrails(max_concurrency=1),
    )
    config.config_hash = "manifest-config"
    return config


def _capture(monkeypatch) -> list:
    captured: list = []
    original = cell_lifecycle.CellLifecycle._finalize_live

    async def wrapper(self, *args, **kwargs):
        finalized = await original(self, *args, **kwargs)
        captured.append(finalized)
        return finalized

    monkeypatch.setattr(cell_lifecycle.CellLifecycle, "_finalize_live", wrapper)
    return captured


def _run(tmp_path: Path, task: TaskSpec):
    plan = build_run_plan(_config([sys.executable, "-c", AGENT]), [task], project_root=tmp_path)
    return asyncio.run(ExecutionKernel(tmp_path).run(plan))


def _repo(path: Path) -> Path:
    path.mkdir()
    for name in ("mod.txt", "gone.txt", "run.sh"):
        (path / name).write_text("before")
    run = lambda *a: subprocess.run(a, cwd=path, check=True, capture_output=True, text=True)  # noqa: E731
    run("git", "init")
    run("git", "add", ".")
    run("git", "-c", "user.email=t@e.com", "-c", "user.name=T", "commit", "-m", "i")
    return path


def _task(kind: WorkspaceType, tmp_path: Path, expectations: list[dict]) -> TaskSpec:
    if kind == WorkspaceType.git_repo:
        workspace = WorkspaceSpec(type=kind, path=str(_repo(tmp_path / "repo")))
    elif kind == WorkspaceType.files:
        fixture = tmp_path / "fx"
        fixture.mkdir()
        # files workspaces copy the source dir under its own name; the agent
        # below writes at the root, so seed the root with setup instead.
        workspace = WorkspaceSpec(
            type=kind, files=["fx"],
            setup=[[sys.executable, "-c",
                    "from pathlib import Path\n"
                    "for n in ('mod.txt','gone.txt','run.sh'): Path(n).write_text('before')"]],
        )
        (fixture / "x.txt").write_text("x")
    else:
        workspace = WorkspaceSpec(
            type=kind,
            setup=[[sys.executable, "-c",
                    "from pathlib import Path\n"
                    "for n in ('mod.txt','gone.txt','run.sh'): Path(n).write_text('before')"]],
        )
    return TaskSpec(id="t", name="t", input_payload="", expectations=expectations, workspace=workspace)


@pytest.mark.parametrize("kind", [WorkspaceType.git_repo, WorkspaceType.files, WorkspaceType.blank])
def test_change_list_for_each_workspace_type(tmp_path: Path, monkeypatch, kind: WorkspaceType) -> None:
    captured = _capture(monkeypatch)
    task = _task(kind, tmp_path, [
        {"type": "change_limit", "max_files": 10},
        {"type": "command", "command": [sys.executable, "-c", VALIDATOR_SENTINEL]},
    ])
    _run(tmp_path, task)
    changes = captured[0].workspace_changes
    assert isinstance(changes, WorkspaceChanges), changes
    by_path = {c.path: c for c in changes.changes}
    assert by_path["mod.txt"].change == "modified"
    assert by_path["new.txt"].change == "added"
    assert by_path["gone.txt"].change == "deleted"
    assert by_path["run.sh"].mode_changed
    assert by_path["link"].symlink_escape
    # Collected before the validator command ran.
    assert "validator-sentinel.txt" not in by_path


def test_no_new_expectations_means_no_traversal_and_no_new_artifacts(tmp_path: Path, monkeypatch) -> None:
    captured = _capture(monkeypatch)

    def boom(*args, **kwargs):
        raise AssertionError("scan_workspace must not run")

    monkeypatch.setattr(cell_lifecycle, "scan_workspace", boom)
    task = _task(WorkspaceType.blank, tmp_path, [{"type": "exit_code", "value": 0}])
    record = _run(tmp_path, task)
    assert captured[0].workspace_changes is None
    assert not any("change" in a.kind for a in record.artifacts)


def test_remote_provider_is_unavailable(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(cell_lifecycle, "scan_workspace", lambda *a, **k: pytest.fail("scanned"))
    lifecycle = cell_lifecycle.CellLifecycle.__new__(cell_lifecycle.CellLifecycle)
    cell = SimpleNamespace(task=SimpleNamespace(expectations=[SimpleNamespace(type="file_scope")]))
    prepared = SimpleNamespace(
        path=tmp_path, cleanup_kind="worktree", handle=SimpleNamespace(metadata={}),
        execution_context=SimpleNamespace(is_remote=True),
    )
    result = asyncio.run(lifecycle._capture_manifest(cell, prepared))
    assert result == ManifestUnavailable("remote_provider_unsupported")
    # Not-ready workspace (error fallback pointing at the project root).
    prepared.cleanup_kind = "none"
    assert asyncio.run(lifecycle._capture_manifest(cell, prepared)) == ManifestUnavailable("workspace_not_ready")


def test_limit_breach_is_unavailable_not_partial(tmp_path: Path, monkeypatch) -> None:
    from micro_eval.engine import change_manifest

    monkeypatch.setattr(change_manifest, "MAX_MANIFEST_ENTRIES", 1)
    captured = _capture(monkeypatch)
    task = _task(WorkspaceType.blank, tmp_path, [{"type": "change_limit", "max_files": 1}])
    _run(tmp_path, task)
    result = captured[0].workspace_changes
    assert isinstance(result, ManifestUnavailable)
    assert "entry_limit_exceeded" in result.reason
