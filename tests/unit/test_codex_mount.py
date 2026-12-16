"""Codex CLI subject mounting and isolated homes (GRO-1295).

Regression and contract protection for the per-harness mount rule, the single
protected-prefix exemption in ``CONTROL_NAMES`` handling, and
``engine/codex_home.py``.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import stat
from pathlib import Path, PurePosixPath

import pytest

from micro_eval.engine.codex_home import (
    AUTH_MISSING_WARNING, AUTH_READ_LIMIT, AUTH_REFRESH_WARNING, AUTH_UNREADABLE_WARNING,
    prepare_isolated_homes,
)
from micro_eval.engine.execution import ExecutionContext
from micro_eval.engine.providers.base import IsolationLevel, WorkspaceHandle
from micro_eval.engine.providers.git_worktree import GitWorktreeProvider, WorkspaceProviderError
from micro_eval.engine.providers.remote_files import safe_relative
from micro_eval.engine.subjects import SubjectError, SubjectRoot, mount_subject
from micro_eval.models.configuration import SubjectKind, SubjectSpec
from micro_eval.models.task import WorkspaceType

PREFIX = PurePosixPath(".agents/skills")


def _context(tmp_path: Path, *, remote: bool = False) -> ExecutionContext:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    handle = WorkspaceHandle(
        workspace, "git_worktree", IsolationLevel.logical, workspace_type=WorkspaceType.blank,
        is_remote=remote,
    )
    return ExecutionContext(GitWorktreeProvider(tmp_path), handle)


def _project(tmp_path: Path) -> list[SubjectRoot]:
    project = tmp_path / "project"
    skill = project / "skills" / "demo"
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text("---\nname: demo\n---\nbody\n", encoding="utf-8")
    (skill / "extra.txt").write_text("x", encoding="utf-8")
    (project / "subjects").mkdir(exist_ok=True)
    (project / "subjects" / "a.md").write_text("subject agents\n", encoding="utf-8")
    return [SubjectRoot(alias="project", path=project.resolve())]


def _mount(tmp_path: Path, kind: str, path: str, context: ExecutionContext, harness: str | None):
    return asyncio.run(mount_subject(
        SubjectSpec(kind=SubjectKind(kind), path=path), _project(tmp_path), context,
        byte_limit=1024, harness=harness,
    ))


# ---------------------------------------------------------------------------
# The protected-prefix exemption covers only the one mount target prefix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", [
    ".agents/skills/demo/SKILL.md",
    ".agents/skills/demo/nested/file.txt",
])
def test_prefix_exemption_allows_paths_below_the_prefix(value: str) -> None:
    assert safe_relative(value, allow_prefix=PREFIX) == Path(value)


@pytest.mark.parametrize("value", [
    ".agents/skills/demo/SKILL.md",     # no exemption requested
    ".agents/other/demo/SKILL.md",      # a protected dir outside the prefix
    ".agents/skills",                   # the prefix itself, nothing below it
    ".agents",
    ".codex/skills/demo/SKILL.md",      # another protected name
    ".git/hooks/pre-commit",
    ".micro-eval/run.json",
    ".agents/skills/demo/.git/config",  # protected name below the prefix
    ".agents/skills/demo/.agents/x",
    "pkg/.agents/skills/demo/x",        # the prefix must lead the path
    ".agents/skills/../../.git/x",
])
def test_everything_else_stays_rejected(value: str) -> None:
    prefix = PREFIX if value != ".agents/skills/demo/SKILL.md" else None
    with pytest.raises(WorkspaceProviderError):
        safe_relative(value, allow_prefix=prefix)


def test_engine_writes_outside_the_prefix_are_still_rejected(tmp_path: Path) -> None:
    context = _context(tmp_path)
    workspace = tmp_path / "workspace"
    asyncio.run(context.write_workspace_file(
        ".agents/skills/demo/SKILL.md", b"ok", allow_prefix=PREFIX,
    ))
    assert (workspace / ".agents/skills/demo/SKILL.md").read_bytes() == b"ok"
    for bad in (".agents/other/x.txt", ".codex/skills/x.txt", ".git/config", ".agents/skills/demo/.git/x"):
        with pytest.raises(WorkspaceProviderError):
            asyncio.run(context.write_workspace_file(bad, b"no", allow_prefix=PREFIX))
        assert not (workspace / bad).exists()
    # Without the exemption the same mount path is rejected.
    with pytest.raises(WorkspaceProviderError):
        asyncio.run(context.write_workspace_file(".agents/skills/demo/other.md", b"no"))
    # Directory creation obeys the same rule.
    for bad in (".agents/x", ".git/x", ".codex/skills/x"):
        with pytest.raises(WorkspaceProviderError):
            asyncio.run(context.create_workspace_directory(bad, allow_prefix=PREFIX))
        assert not (workspace / bad).exists()
    asyncio.run(context.create_workspace_directory(".agents/skills/more", allow_prefix=PREFIX))
    assert (workspace / ".agents/skills/more").is_dir()


def test_the_exemption_is_refused_for_remote_contexts(tmp_path: Path) -> None:
    context = _context(tmp_path, remote=True)
    with pytest.raises(WorkspaceProviderError):
        asyncio.run(context.write_workspace_file(
            ".agents/skills/demo/SKILL.md", b"x", allow_prefix=PREFIX,
        ))


# ---------------------------------------------------------------------------
# Mount rules per harness
# ---------------------------------------------------------------------------


def test_codex_skill_lands_in_agents_skills_and_claude_stays_put(tmp_path: Path) -> None:
    codex = _context(tmp_path / "c")
    mounted = _mount(tmp_path / "c", "skill", "skills/demo", codex, "codex-cli")
    base = tmp_path / "c" / "workspace"
    assert mounted.mount_path == ".agents/skills/demo"
    assert (base / ".agents/skills/demo/SKILL.md").is_file() and not (base / ".claude").exists()
    assert codex.handle.metadata["subject_mount_path"] == ".agents/skills/demo"

    claude = _context(tmp_path / "k")
    mounted = _mount(tmp_path / "k", "skill", "skills/demo", claude, "claude-code")
    assert mounted.mount_path == ".claude/skills/demo"
    assert not (tmp_path / "k" / "workspace" / ".agents").exists()


def test_codex_skill_refuses_an_existing_target_and_a_symlinked_agents_dir(tmp_path: Path) -> None:
    context = _context(tmp_path)
    (tmp_path / "workspace" / ".agents/skills/demo").mkdir(parents=True)
    with pytest.raises(SubjectError) as excinfo:
        _mount(tmp_path, "skill", "skills/demo", context, "codex-cli")
    assert excinfo.value.reason == "subject_mount_target_exists"

    other = tmp_path / "o"
    other.mkdir()
    outside = other / "outside"
    outside.mkdir()
    ctx = _context(other)
    (other / "workspace" / ".agents").symlink_to(outside, target_is_directory=True)
    with pytest.raises(SubjectError) as excinfo:
        _mount(tmp_path, "skill", "skills/demo", ctx, "codex-cli")
    assert excinfo.value.reason == "subject_mount_target_unsafe"
    assert list(outside.iterdir()) == []


def test_codex_instructions_replace_agents_md_and_set_the_baseline(tmp_path: Path) -> None:
    context = _context(tmp_path)
    (tmp_path / "workspace" / "AGENTS.md").write_text("old\n", encoding="utf-8")
    mounted = _mount(tmp_path, "instructions", "subjects/a.md", context, "codex-cli")
    assert (tmp_path / "workspace" / "AGENTS.md").read_text(encoding="utf-8") == "subject agents\n"
    assert mounted.mount_path == "AGENTS.md" and mounted.replaced is True
    assert mounted.replaced_sha256 == hashlib.sha256(b"old\n").hexdigest()
    assert context.handle.subject_baseline == ("AGENTS.md", b"subject agents\n")
    assert not (tmp_path / "workspace" / "CLAUDE.md").exists()


def test_codex_instructions_never_follow_a_symlink(tmp_path: Path) -> None:
    context = _context(tmp_path)
    target = tmp_path / "outside.md"
    target.write_text("OUT", encoding="utf-8")
    (tmp_path / "workspace" / "AGENTS.md").symlink_to(target)
    with pytest.raises(SubjectError) as excinfo:
        _mount(tmp_path, "instructions", "subjects/a.md", context, "codex-cli")
    assert excinfo.value.reason == "subject_mount_target_unsafe"
    assert target.read_text(encoding="utf-8") == "OUT"


def test_codex_prompt_and_remote_mounts_are_fixed_errors(tmp_path: Path) -> None:
    with pytest.raises(SubjectError) as excinfo:
        _mount(tmp_path, "prompt", "subjects/a.md", _context(tmp_path), "codex-cli")
    assert excinfo.value.reason == "subject_kind_unsupported"
    remote = tmp_path / "r"
    remote.mkdir()
    for kind, path in (("skill", "skills/demo"), ("instructions", "subjects/a.md")):
        with pytest.raises(SubjectError) as excinfo:
            _mount(tmp_path, kind, path, _context(remote, remote=True), "codex-cli")
        assert excinfo.value.reason == "subject_kind_unsupported"
        assert "remote providers" in str(excinfo.value)
    assert not any((remote / "workspace").iterdir())


# ---------------------------------------------------------------------------
# Isolated homes
# ---------------------------------------------------------------------------


def _staging(tmp_path: Path) -> Path:
    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)
    (staging / ".tmp").mkdir()
    return staging


def _operator_login(tmp_path: Path, text: str = '{"tokens": {"access_token": "T0K"}}') -> dict[str, str]:
    home = tmp_path / "op-codex"
    home.mkdir()
    (home / "auth.json").write_text(text, encoding="utf-8")
    return {"CODEX_HOME": str(home)}


def test_homes_are_private_and_hold_only_the_login_copy(tmp_path: Path) -> None:
    env = _operator_login(tmp_path)
    homes = prepare_isolated_homes(_staging(tmp_path), env)
    assert homes.warnings == []
    assert stat.S_IMODE(homes.codex_home.stat().st_mode) == 0o700
    assert stat.S_IMODE(homes.home.stat().st_mode) == 0o700
    assert sorted(path.name for path in homes.codex_home.iterdir()) == ["auth.json"]
    assert stat.S_IMODE((homes.codex_home / "auth.json").stat().st_mode) == 0o600
    assert list(homes.home.iterdir()) == []
    assert homes.auth_sha256 == hashlib.sha256((homes.codex_home / "auth.json").read_bytes()).hexdigest()
    assert homes.refresh_warning() is None
    assert homes.env() == {"CODEX_HOME": str(homes.codex_home), "HOME": str(homes.home)}
    assert (Path(env["CODEX_HOME"]) / "auth.json").read_text(encoding="utf-8").count("T0K") == 1


def test_refresh_is_detected_from_the_copy_only(tmp_path: Path) -> None:
    env = _operator_login(tmp_path)
    original = Path(env["CODEX_HOME"]) / "auth.json"
    before = original.read_bytes()
    homes = prepare_isolated_homes(_staging(tmp_path), env)
    (homes.codex_home / "auth.json").write_text("refreshed", encoding="utf-8")
    assert homes.refresh_warning() == AUTH_REFRESH_WARNING
    assert original.read_bytes() == before
    (homes.codex_home / "auth.json").unlink()
    assert homes.refresh_warning() == AUTH_REFRESH_WARNING


def test_default_location_is_home_dot_codex(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "h"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "auth.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    homes = prepare_isolated_homes(_staging(tmp_path), {})
    assert homes.auth_sha256 is not None and homes.warnings == []


@pytest.mark.parametrize("case", ["missing", "no_dir", "symlink", "directory", "oversized", "relative"])
def test_unusable_logins_yield_one_fixed_warning_and_no_copy(tmp_path: Path, case: str) -> None:
    home = tmp_path / "op-codex"
    env = {"CODEX_HOME": str(home)}
    if case != "no_dir":
        home.mkdir()
    if case == "symlink":
        real = tmp_path / "real.json"
        real.write_text("SECRET-CONTENT", encoding="utf-8")
        (home / "auth.json").symlink_to(real)
    elif case == "directory":
        (home / "auth.json").mkdir()
    elif case == "oversized":
        (home / "auth.json").write_bytes(b"x" * (AUTH_READ_LIMIT + 1))
    elif case == "relative":
        env = {"CODEX_HOME": "relative/dir"}
    homes = prepare_isolated_homes(_staging(tmp_path), env)
    expected = AUTH_MISSING_WARNING if case in {"missing", "no_dir"} else AUTH_UNREADABLE_WARNING
    assert homes.warnings == [expected]
    assert homes.auth_sha256 is None and not (homes.codex_home / "auth.json").exists()
    assert homes.refresh_warning() is None
    for warning in homes.warnings:
        assert str(tmp_path) not in warning and "SECRET" not in warning


def test_a_second_preparation_in_the_same_staging_fails(tmp_path: Path) -> None:
    staging = _staging(tmp_path)
    prepare_isolated_homes(staging, _operator_login(tmp_path))
    with pytest.raises(WorkspaceProviderError):
        prepare_isolated_homes(staging, {})


def test_staging_through_a_symlink_is_refused(tmp_path: Path) -> None:
    real = _staging(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(WorkspaceProviderError):
        prepare_isolated_homes(link, {})
    assert not (real / ".tmp" / "codex-home").exists()
    assert os.path.islink(link)


# ---------------------------------------------------------------------------
# os_policy: the codex profile adds read-only preference IPC and no host path
# ---------------------------------------------------------------------------


def test_codex_seatbelt_profile_adds_no_write_or_file_read_rule(tmp_path: Path) -> None:
    from micro_eval.engine.providers.os_policy import (
        _PROFILE_EXTRA_WRITE_PATHS, _PROFILE_SEATBELT_RULES, SHELL_PROFILE_CODEX_CLI,
        _build_seatbelt_profile,
    )

    assert _PROFILE_EXTRA_WRITE_PATHS[SHELL_PROFILE_CODEX_CLI] == ()
    staging = tmp_path / "io"
    base = _build_seatbelt_profile(tmp_path / "ws", "full", staging)
    extra = _PROFILE_SEATBELT_RULES[SHELL_PROFILE_CODEX_CLI]
    profile = _build_seatbelt_profile(tmp_path / "ws", "full", staging, extra_rules=extra)
    added = [line.strip() for line in profile.splitlines() if line.strip() not in base]
    added = [line for line in added if line]
    assert added and all(line.startswith("(allow ipc-posix-shm-read-data") for line in added)
    # Writes stay limited to the workspace and the staging area (which holds the homes).
    writes = [line for line in profile.splitlines() if "file-write*" in line]
    assert len(writes) == 2 and str(staging) in writes[1]


def test_auth_secret_values_keep_only_long_string_leaves() -> None:
    from micro_eval.engine.codex_home import auth_secret_values

    raw = b'{"auth_mode": "chatgpt", "last": "2026-10-07", "n": 1234567890123456789, "tokens": {"a": "x" , "list": ["long-token-value-123456", 7]}}'
    assert auth_secret_values(raw) == {"long-token-value-123456"}
    assert auth_secret_values(b"not json {") == set()


def test_refresh_redaction_values_reads_the_current_copy(tmp_path: Path) -> None:
    operator = tmp_path / "op"
    operator.mkdir()
    (operator / "auth.json").write_text('{"t": "original-token-0123456789"}', encoding="utf-8")
    (tmp_path / "staging").mkdir()
    homes = prepare_isolated_homes(tmp_path / "staging", {"CODEX_HOME": str(operator)})
    assert ("MICRO_EVAL_ISOLATED_CODEX_AUTH", "original-token-0123456789") in homes.redaction_values()
    (homes.codex_home / "auth.json").write_text('{"t": "refreshed-token-9876543210"}', encoding="utf-8")
    values = [value for _, value in homes.refresh_redaction_values()]
    assert "refreshed-token-9876543210" in values and "original-token-0123456789" in values
    (homes.codex_home / "auth.json").chmod(0)
    assert "refreshed-token-9876543210" in [value for _, value in homes.refresh_redaction_values()]
