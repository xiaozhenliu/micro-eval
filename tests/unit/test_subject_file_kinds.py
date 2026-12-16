"""Single-file subjects: ``prompt`` and ``instructions`` (GRO-1291).

Resolution and validation, argv placement, mount-time checks, and the
``replaced`` evidence. Regression and contract protection for the engine's
file-kind paths in ``engine/subjects.py`` and ``engine/execution.py``.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path

import pytest

from micro_eval.engine.execution import ExecutionContext
from micro_eval.engine.providers.base import IsolationLevel, WorkspaceHandle
from micro_eval.engine.providers.git_worktree import GitWorktreeProvider
from micro_eval.engine.subjects import (
    SubjectError, SubjectRoot, mount_subject, resolve_subject,
)
from micro_eval.harness.catalog import derive_agent
from micro_eval.models.configuration import SubjectKind, SubjectSpec
from micro_eval.models.task import WorkspaceType


def roots(path: Path) -> list[SubjectRoot]:
    return [SubjectRoot(alias="project", path=path.resolve())]


def spec(kind: str, path: str, **extra: object) -> SubjectSpec:
    return SubjectSpec(kind=SubjectKind(kind), path=path, **extra)


@pytest.fixture
def files(tmp_path: Path) -> Path:
    (tmp_path / "subjects").mkdir()
    (tmp_path / "subjects" / "tone.md").write_text("be terse\n", encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("kind", ["prompt", "instructions"])
def test_regular_utf8_file_resolves_with_kind_scoped_digest(files: Path, kind: str) -> None:
    resolved = resolve_subject(spec(kind, "subjects/tone.md", version="2"), roots(files))
    assert (resolved.name, resolved.version, resolved.file_count, resolved.total_bytes) == (
        "tone", "2", 1, len(b"be terse\n"))
    evidence = resolved.evidence()
    assert evidence.kind == kind and str(files) not in evidence.model_dump_json()
    other = "instructions" if kind == "prompt" else "prompt"
    assert resolve_subject(spec(other, "subjects/tone.md"), roots(files)).digest != resolved.digest


def test_rejections_use_fixed_messages_without_content(files: Path) -> None:
    sub = files / "subjects"
    (sub / "bad.md").write_bytes(b"secret-\xff")
    (sub / "dir.md").mkdir()
    (sub / "link.md").symlink_to(sub / "tone.md")
    os.link(sub / "tone.md", sub / "hard.md")
    (sub / "real").mkdir()
    (sub / "real" / "x.md").write_text("x", encoding="utf-8")
    (sub / "dirlink").symlink_to(sub / "real", target_is_directory=True)
    cases = {
        "bad.md": "subject_not_utf8", "dir.md": "subject_not_regular_file",
        "link.md": "subject_symlink", "hard.md": "subject_not_regular_file",
        "missing.md": "subject_not_found", "dirlink/x.md": "subject_symlink",
    }
    for name, reason in cases.items():
        with pytest.raises(SubjectError) as excinfo:
            resolve_subject(spec("prompt", f"subjects/{name}"), roots(files))
        assert excinfo.value.reason == reason, name
        assert "secret-" not in str(excinfo.value) and str(files) not in str(excinfo.value)


def test_oversized_file_is_rejected(files: Path) -> None:
    (files / "subjects" / "big.md").write_text("x" * 100, encoding="utf-8")
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(spec("instructions", "subjects/big.md"), roots(files), byte_limit=99)
    assert excinfo.value.reason == "subject_too_large"
    resolve_subject(spec("instructions", "subjects/big.md"), roots(files), byte_limit=100)


def test_traversal_is_rejected_by_the_declaration() -> None:
    with pytest.raises(ValueError):
        spec("prompt", "../outside.md")


def test_prompt_flag_is_two_elements_before_allowed_tools() -> None:
    argv = derive_agent(
        "claude-code", None, {"allowed_tools": ["Bash"]}, "prompt").argv
    index = argv.index("--append-system-prompt-file")
    assert argv[index + 1] == "{subject_file}"
    assert index + 2 == argv.index("--allowedTools")
    for kind in (None, "skill", "instructions"):
        assert "--append-system-prompt-file" not in derive_agent("claude-code", None, {}, kind).argv


def make_context(workspace: Path) -> ExecutionContext:
    handle = WorkspaceHandle(
        workspace, "git_worktree", IsolationLevel.logical, workspace_type=WorkspaceType.blank)
    return ExecutionContext(GitWorktreeProvider(workspace), handle)


def mount(files: Path, context: ExecutionContext, kind: str, **kwargs: object):
    return asyncio.run(mount_subject(
        spec(kind, "subjects/tone.md"), roots(files), context, byte_limit=1024, **kwargs))


def test_instructions_replace_records_digest_not_content(files: Path, tmp_path_factory) -> None:
    workspace = tmp_path_factory.mktemp("ws")
    (workspace / "CLAUDE.md").write_text("old rules\n", encoding="utf-8")
    context = make_context(workspace)
    mounted = mount(files, context, "instructions")
    assert (workspace / "CLAUDE.md").read_text(encoding="utf-8") == "be terse\n"
    assert mounted.replaced is True
    assert mounted.replaced_sha256 == hashlib.sha256(b"old rules\n").hexdigest()
    assert "old rules" not in mounted.model_dump_json()
    assert context.handle.subject_baseline == ("CLAUDE.md", b"be terse\n")


def test_instructions_refuse_symlink_and_special_targets(files: Path, tmp_path_factory) -> None:
    workspace = tmp_path_factory.mktemp("ws")
    outside = tmp_path_factory.mktemp("out") / "o.md"
    outside.write_text("OUT", encoding="utf-8")
    (workspace / "CLAUDE.md").symlink_to(outside)
    with pytest.raises(SubjectError) as excinfo:
        mount(files, make_context(workspace), "instructions")
    assert excinfo.value.reason == "subject_mount_target_unsafe"
    assert outside.read_text(encoding="utf-8") == "OUT" and (workspace / "CLAUDE.md").is_symlink()
    (workspace / "CLAUDE.md").unlink()
    (workspace / "CLAUDE.md").mkdir()
    with pytest.raises(SubjectError):
        mount(files, make_context(workspace), "instructions")


def test_prompt_is_staged_outside_the_workspace(files: Path, tmp_path_factory) -> None:
    workspace = tmp_path_factory.mktemp("ws") / "cell"
    workspace.mkdir()
    context = make_context(workspace)
    asyncio.run(context.prepare_output(files / "out"))
    mounted = mount(files, context, "prompt")
    staged = Path(context.handle.metadata["subject_file"])
    assert staged.read_bytes() == b"be terse\n"
    assert not staged.is_relative_to(workspace) and ".tmp" in staged.parts
    assert oct(staged.stat().st_mode & 0o777) == "0o600"
    assert mounted.mount_path == "staging:.tmp/subject/prompt.md" and mounted.replaced is None
    context.cleanup_staging()
    assert not staged.exists()


def test_mount_time_toctou_changes_are_rechecked(files: Path, tmp_path_factory) -> None:
    workspace = tmp_path_factory.mktemp("ws")
    target = files / "subjects" / "tone.md"
    target.unlink()
    target.symlink_to(files / "subjects")
    with pytest.raises(SubjectError) as excinfo:
        mount(files, make_context(workspace), "instructions")
    assert excinfo.value.reason == "subject_symlink"
    target.unlink()
    target.write_bytes(b"\xff")
    with pytest.raises(SubjectError) as excinfo:
        mount(files, make_context(workspace), "instructions")
    assert excinfo.value.reason == "subject_not_utf8"
    assert not (workspace / "CLAUDE.md").exists()


# --- instructions diff baseline (GRO-1291 review round 1) -------------------

from micro_eval.engine.providers import git_worktree as gw  # noqa: E402


def _baseline_patch(root: Path, base: bytes, *, remaining: int = 1 << 20) -> tuple[bytes | None, bool, list[str]]:
    warnings: list[str] = []
    patch, truncated = gw._baseline_diff(
        root.resolve(), ("CLAUDE.md", base), remaining=remaining,
        read_limit=len(base) + remaining, warnings=warnings,
    )
    return patch, truncated, warnings


def _mounted(tmp_path: Path, data: bytes) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    target = root / "CLAUDE.md"
    target.write_bytes(data)
    target.chmod(0o600)  # what the mount writes
    return root


def _applies(tmp_path: Path, base: bytes, patch: bytes) -> bool:
    repo = tmp_path / "apply"
    repo.mkdir()
    (repo / "CLAUDE.md").write_bytes(base)
    import subprocess
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    return subprocess.run(
        ["git", "apply", "--check", "-"], cwd=repo, input=patch, capture_output=True,
    ).returncode == 0


def test_baseline_diff_is_empty_for_the_untouched_mount(tmp_path: Path) -> None:
    root = _mounted(tmp_path, b"rules\n")
    assert _baseline_patch(root, b"rules\n") == (None, False, [])


def test_baseline_diff_reports_a_mode_change(tmp_path: Path) -> None:
    root = _mounted(tmp_path, b"rules\n")
    (root / "CLAUDE.md").chmod(0o700)
    patch, truncated, _ = _baseline_patch(root, b"rules\n")
    assert not truncated and patch is not None
    assert b"old mode 100644\nnew mode 100755" in patch


def test_baseline_diff_reports_deleting_an_empty_mount(tmp_path: Path) -> None:
    root = _mounted(tmp_path, b"")
    (root / "CLAUDE.md").unlink()
    patch, _, _ = _baseline_patch(root, b"")
    assert patch is not None and b"deleted file mode 100644" in patch


def test_baseline_diff_without_final_newline_is_a_valid_patch(tmp_path: Path) -> None:
    root = _mounted(tmp_path, b"original")
    (root / "CLAUDE.md").write_bytes(b"changed")
    patch, _, _ = _baseline_patch(root, b"original")
    assert patch is not None
    assert b"\\ No newline at end of file" in patch
    assert b"-original\n" in patch and b"+changed\n" in patch
    assert _applies(tmp_path, b"original", patch)


def test_baseline_diff_never_follows_a_symlink_left_by_the_agent(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("OUTSIDE_BOUNDARY_MARKER\n", encoding="utf-8")
    root = _mounted(tmp_path, b"mounted\n")
    (root / "CLAUDE.md").unlink()
    (root / "CLAUDE.md").symlink_to(outside)
    patch, _, warnings = _baseline_patch(root, b"mounted\n")
    assert patch is None
    assert "tracked_special_file_skipped" in warnings


def test_baseline_diff_never_follows_a_symlink_swapped_in_after_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("OUTSIDE_BOUNDARY_MARKER\n", encoding="utf-8")
    root = _mounted(tmp_path, b"mounted\n")
    real_stat = os.stat

    def stat_then_swap(path, *args, **kwargs):
        info = real_stat(path, *args, **kwargs)
        if path == "CLAUDE.md":
            # Race: the regular file passed the check, then becomes a link.
            (root / "CLAUDE.md").unlink()
            (root / "CLAUDE.md").symlink_to(outside)
        return info

    monkeypatch.setattr(gw.os, "stat", stat_then_swap)
    patch, _, warnings = _baseline_patch(root, b"mounted\n")
    assert patch is None
    assert "tracked_special_file_skipped" in warnings


def test_baseline_diff_over_the_cap_is_truncated_not_cut(tmp_path: Path) -> None:
    root = _mounted(tmp_path, b"a\n")
    (root / "CLAUDE.md").write_bytes(b"a\n" + b"x" * 400 + b"\n")
    patch, truncated, _ = _baseline_patch(root, b"a\n", remaining=100)
    assert patch is None and truncated


def test_baseline_diff_skips_binary_content_past_gits_detection_window(tmp_path: Path) -> None:
    base = b"x" * 9000 + b"\n"
    root = _mounted(tmp_path, base)
    (root / "CLAUDE.md").write_bytes(b"x" * 9000 + b"\0BINARY_BODY\n")
    patch, truncated, warnings = _baseline_patch(root, base)
    assert patch is None and not truncated
    assert "tracked_binary_skipped" in warnings
