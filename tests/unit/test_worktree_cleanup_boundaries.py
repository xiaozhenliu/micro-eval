"""Worktree cleanup failure paths against real temporary git repositories (GRO-294).

Failure is injected with a wrapper ``git`` on PATH (fails ``worktree remove``)
or by making directories read-only; no network or credentials are involved.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from micro_eval.engine.providers.git_worktree import GitWorktreeProvider, WorkspaceProviderError
from micro_eval.engine.providers.base import IsolationLevel, WorkspaceHandle
from micro_eval.engine.workspace import WorkspaceManager
from micro_eval.models.task import WorkspaceSpec, WorkspaceType

SECRET = "ghp_cleanup_secret_value_4242"


def _make_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "file.txt").write_text("content")
    subprocess.run(["git", "init", "-b", "main"], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "add", "file.txt"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t.com", "-c", "user.name=T", "commit", "-m", "init"],
        cwd=path, check=True, capture_output=True,
    )
    return path


def _install_failing_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, stderr: str = "fatal: injected failure") -> None:
    """Put a git wrapper first on PATH that fails only ``worktree remove``."""
    real_git = shutil.which("git")
    assert real_git
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    script = bin_dir / "git"
    script.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "worktree" ] && [ "$2" = "remove" ]; then\n'
        f"  echo '{stderr}' >&2\n"
        "  exit 1\n"
        "fi\n"
        f'exec "{real_git}" "$@"\n'
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


def _worktree_paths(repo: Path) -> list[str]:
    out = subprocess.run(
        ["git", "worktree", "list", "--porcelain"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout
    return [line.split(" ", 1)[1] for line in out.splitlines() if line.startswith("worktree ")]


def _create_pair(repo: Path) -> tuple[GitWorktreeProvider, WorkspaceHandle, WorkspaceHandle]:
    provider = GitWorktreeProvider(repo)
    spec = WorkspaceSpec(type=WorkspaceType.git_repo, path=str(repo))
    target = provider.create(spec, cell_id="target", run_id="run")
    sibling = provider.create(spec, cell_id="sibling", run_id="run")
    return provider, target, sibling


def test_remove_failure_falls_back_to_rmtree_without_touching_neighbours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path / "project")
    provider, target, sibling = _create_pair(repo)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    # A symlink inside the worktree must be unlinked, never followed.
    (target.workspace_path / "link").symlink_to(outside)
    (target.workspace_path / "untracked.txt").write_text("x")
    canary = repo / ".micro-eval" / "workspaces" / "canary.txt"
    canary.write_text("canary")

    _install_failing_git(tmp_path, monkeypatch)
    provider.cleanup(target)

    assert not target.workspace_path.exists()
    assert (outside / "keep.txt").read_text() == "keep"
    assert (repo / "file.txt").read_text() == "content"
    assert canary.read_text() == "canary"
    assert (sibling.workspace_path / "file.txt").exists()
    # The fallback must not leave a stale registration in the source repo.
    listed = _worktree_paths(repo)
    assert str(target.workspace_path.resolve()) not in [str(Path(p).resolve()) for p in listed]
    assert str(sibling.workspace_path.resolve()) in [str(Path(p).resolve()) for p in listed]
    monkeypatch.undo()
    provider.cleanup(sibling)


def test_missing_git_executable_falls_back_to_rmtree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_repo(tmp_path / "project")
    provider = GitWorktreeProvider(repo)
    handle = provider.create(WorkspaceSpec(type=WorkspaceType.git_repo, path=str(repo)), cell_id="c", run_id="r")
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))

    provider.cleanup(handle)

    assert not handle.workspace_path.exists()
    assert (repo / "file.txt").exists()


def test_cleanup_refuses_to_delete_outside_workspaces_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_repo(tmp_path / "project")
    provider = GitWorktreeProvider(repo)
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "data.txt").write_text("precious")
    _install_failing_git(tmp_path, monkeypatch)

    for bad in (victim, repo, repo / ".micro-eval" / "workspaces"):
        bad.mkdir(parents=True, exist_ok=True)
        handle = WorkspaceHandle(
            workspace_path=bad, provider_name="git_worktree",
            isolation_level=IsolationLevel.logical, source_repo=repo,
        )
        with pytest.raises(WorkspaceProviderError):
            provider.cleanup(handle)

    assert (victim / "data.txt").read_text() == "precious"
    assert (repo / "file.txt").exists()


def test_cleanup_refuses_symlinked_workspace_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_repo(tmp_path / "project")
    provider = GitWorktreeProvider(repo)
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "data.txt").write_text("precious")
    root = repo / ".micro-eval" / "workspaces" / "run"
    root.mkdir(parents=True)
    link = root / "cell"
    link.symlink_to(victim)
    _install_failing_git(tmp_path, monkeypatch)

    handle = WorkspaceHandle(
        workspace_path=link, provider_name="git_worktree",
        isolation_level=IsolationLevel.logical, source_repo=repo,
    )
    with pytest.raises(WorkspaceProviderError):
        provider.cleanup(handle)

    assert (victim / "data.txt").read_text() == "precious"


@pytest.mark.parametrize("swap", [".micro-eval", "workspaces", "run"])
def test_cleanup_refuses_replaced_ancestor_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swap: str
) -> None:
    """If an ancestor of the worktree is swapped for a symlink to an outside
    directory holding a same-named path, the fallback must not delete there."""
    repo = _make_repo(tmp_path / "project")
    provider = GitWorktreeProvider(repo)
    handle = provider.create(WorkspaceSpec(type=WorkspaceType.git_repo, path=str(repo)), cell_id="cell", run_id="run")
    workspaces = repo / ".micro-eval" / "workspaces"
    outside = tmp_path / "outside"
    (outside / "run" / "cell").mkdir(parents=True)
    (outside / "run" / "cell" / "data.txt").write_text("precious")
    if swap == ".micro-eval":
        base = repo / ".micro-eval"
        base.rename(tmp_path / "moved")
        outside_base = tmp_path / "outside-base"
        (outside_base / "workspaces" / "run" / "cell").mkdir(parents=True)
        (outside_base / "workspaces" / "run" / "cell" / "data.txt").write_text("precious")
        base.symlink_to(outside_base)
        outside = outside_base / "workspaces"
    elif swap == "workspaces":
        workspaces.rename(tmp_path / "moved")
        workspaces.symlink_to(outside)
    else:
        (workspaces / "run").rename(tmp_path / "moved")
        (workspaces / "run").symlink_to(outside / "run")
    _install_failing_git(tmp_path, monkeypatch)

    with pytest.raises(WorkspaceProviderError):
        provider.cleanup(handle)

    assert (outside / "run" / "cell" / "data.txt").read_text() == "precious"


def test_cleanup_refuses_dotdot_hiding_a_symlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_repo(tmp_path / "project")
    provider = GitWorktreeProvider(repo)
    outside = tmp_path / "outside"
    (outside / "child").mkdir(parents=True)
    (outside / "victim").mkdir()
    (outside / "victim" / "data.txt").write_text("precious")
    run_dir = repo / ".micro-eval" / "workspaces" / "run"
    run_dir.mkdir(parents=True)
    (run_dir / "link").symlink_to(outside / "child")
    _install_failing_git(tmp_path, monkeypatch)
    handle = WorkspaceHandle(
        workspace_path=run_dir / "link" / ".." / "victim", provider_name="git_worktree",
        isolation_level=IsolationLevel.logical, source_repo=repo,
    )

    with pytest.raises(WorkspaceProviderError):
        provider.cleanup(handle)

    assert (outside / "victim" / "data.txt").read_text() == "precious"


def test_cleanup_refuses_when_project_root_was_replaced_by_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path / "project")
    provider = GitWorktreeProvider(repo)
    handle = provider.create(WorkspaceSpec(type=WorkspaceType.git_repo, path=str(repo)), cell_id="cell", run_id="run")
    outside = tmp_path / "outside-project"
    victim = outside / ".micro-eval" / "workspaces" / "run" / "cell"
    victim.mkdir(parents=True)
    (victim / "data.txt").write_text("precious")
    repo.rename(tmp_path / "moved-project")
    repo.symlink_to(outside)
    _install_failing_git(tmp_path, monkeypatch)

    with pytest.raises(WorkspaceProviderError):
        provider.cleanup(handle)

    assert (victim / "data.txt").read_text() == "precious"


@pytest.mark.skipif(os.geteuid() == 0, reason="read-only directories are not enforced for root")
def test_manager_records_cleanup_failed_when_rmtree_cannot_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_TOKEN", SECRET)
    repo = _make_repo(tmp_path / "project")
    mgr = WorkspaceManager(repo, run_id="ro-run")
    prepared = mgr.prepare(cell_id="ro-cell", workspace=WorkspaceSpec(type=WorkspaceType.git_repo, path=str(repo)))
    _install_failing_git(tmp_path, monkeypatch)
    parent = prepared.path.parent
    parent.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        snapshot = mgr.cleanup_workspace(prepared)
    finally:
        parent.chmod(stat.S_IRWXU)

    assert snapshot.cleanup_status == "cleanup_failed"
    assert snapshot.cleanup_error
    assert SECRET not in snapshot.cleanup_error
    assert (repo / "file.txt").exists()
    # A later retry succeeds once the obstruction is gone.
    prepared.snapshot.cleanup_status = None
    assert mgr.cleanup_workspace(prepared).cleanup_status == "cleaned"
    assert not prepared.path.exists()


def test_legacy_git_cleanup_failure_is_recorded_and_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a provider handle there is no rmtree fallback: the failure is
    recorded as cleanup_failed, the worktree stays, and git's stderr is redacted."""
    monkeypatch.setenv("MICRO_EVAL_SECRET_TOKEN", SECRET)
    repo = _make_repo(tmp_path / "project")
    mgr = WorkspaceManager(repo, run_id="legacy")
    prepared = mgr.prepare(cell_id="legacy-cell", workspace=WorkspaceSpec(type=WorkspaceType.git_repo, path=str(repo)))
    prepared.handle = None
    prepared.execution_context = None
    prepared.cleanup_kind = "git_worktree"
    prepared.source_repo = repo
    _install_failing_git(tmp_path, monkeypatch, stderr=f"fatal: cannot remove, token {SECRET}")

    snapshot = mgr.cleanup_workspace(prepared)

    assert snapshot.cleanup_status == "cleanup_failed"
    assert SECRET not in (snapshot.cleanup_error or "")
    assert "[REDACTED:MICRO_EVAL_SECRET_TOKEN]" in (snapshot.cleanup_error or "")
    assert prepared.path.exists(), "no fallback deletion outside the provider path"
    assert (repo / "file.txt").exists()
