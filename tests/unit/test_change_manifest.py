"""Unit coverage for the workspace change manifest (GRO-1245)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from micro_eval.engine import change_manifest as cm
from micro_eval.engine.change_manifest import (
    ManifestUnavailable,
    WorkspaceChanges,
    compute_changes,
    scan_workspace,
    task_needs_change_manifest,
)


def _diff(root: Path, mutate, **kwargs) -> WorkspaceChanges:
    before = scan_workspace(root, **kwargs)
    mutate()
    after = scan_workspace(root, **kwargs)
    result = compute_changes(before, after)
    assert isinstance(result, WorkspaceChanges), result
    return result


def _by_path(result: WorkspaceChanges):
    return {change.path: change for change in result.changes}


def test_added_modified_deleted_and_nested(tmp_path: Path) -> None:
    (tmp_path / "keep.txt").write_text("same")
    (tmp_path / "mod.txt").write_text("one")
    (tmp_path / "gone.txt").write_text("bye")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "deep.txt").write_text("x")

    def mutate() -> None:
        (tmp_path / "mod.txt").write_text("two!")
        (tmp_path / "gone.txt").unlink()
        (tmp_path / "sub" / "new.txt").write_text("n")

    changes = _by_path(_diff(tmp_path, mutate))
    assert set(changes) == {"mod.txt", "gone.txt", "sub/new.txt"}
    assert changes["mod.txt"].change == "modified"
    assert (changes["mod.txt"].size_before, changes["mod.txt"].size_after) == (3, 4)
    assert changes["gone.txt"].change == "deleted"
    assert changes["sub/new.txt"].change == "added"


def test_same_size_content_change_is_detected(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("aaaa")
    changes = _by_path(_diff(tmp_path, lambda: (tmp_path / "a.txt").write_text("bbbb")))
    assert changes["a.txt"].change == "modified"


def test_mode_bit_change(tmp_path: Path) -> None:
    target = tmp_path / "run.sh"
    target.write_text("#!/bin/sh")
    target.chmod(0o644)
    changes = _by_path(_diff(tmp_path, lambda: target.chmod(0o755)))
    assert changes["run.sh"].change == "modified"
    assert changes["run.sh"].mode_changed and not changes["run.sh"].type_changed


def test_type_change_file_to_symlink(tmp_path: Path) -> None:
    (tmp_path / "x").write_text("data")

    def mutate() -> None:
        (tmp_path / "x").unlink()
        os.symlink("other", tmp_path / "x")

    change = _by_path(_diff(tmp_path, mutate))["x"]
    assert change.change == "modified" and change.type_changed
    assert (change.kind_before, change.kind_after) == ("file", "symlink")


def test_rename_is_delete_plus_add(tmp_path: Path) -> None:
    (tmp_path / "old.txt").write_text("same content")
    changes = _by_path(_diff(tmp_path, lambda: (tmp_path / "old.txt").rename(tmp_path / "new.txt")))
    assert changes["old.txt"].change == "deleted"
    assert changes["new.txt"].change == "added"


def test_empty_directories_are_not_changes(tmp_path: Path) -> None:
    result = _diff(tmp_path, lambda: (tmp_path / "emptydir").mkdir())
    assert result.changes == ()


def test_git_dir_pycache_and_bytecode_ignored(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / "pkg").mkdir()

    def mutate() -> None:
        (tmp_path / ".git" / "HEAD").write_text("ref")
        (tmp_path / "pkg" / "__pycache__").mkdir()
        (tmp_path / "pkg" / "__pycache__" / "m.cpython-312.pyc").write_bytes(b"\0")
        (tmp_path / "pkg" / "a.pyc").write_bytes(b"\0")
        (tmp_path / "pkg" / "b.pyo").write_bytes(b"\0")
        (tmp_path / "pkg" / "real.py").write_text("x")

    assert set(_by_path(_diff(tmp_path, mutate))) == {"pkg/real.py"}


def test_nested_dot_git_is_not_special(tmp_path: Path) -> None:
    (tmp_path / "sub" / ".git").mkdir(parents=True)
    changes = _diff(tmp_path, lambda: (tmp_path / "sub" / ".git" / "f").write_text("x"))
    assert set(_by_path(changes)) == {"sub/.git/f"}


def test_exclude_subject_mount(tmp_path: Path) -> None:
    mount = tmp_path / ".claude" / "skills" / "s"
    mount.mkdir(parents=True)

    def mutate() -> None:
        (mount / "SKILL.md").write_text("x")
        (tmp_path / ".claude" / "skills" / "other.md").write_text("y")

    changes = _diff(tmp_path, mutate, exclude=[".claude/skills/s"])
    assert set(_by_path(changes)) == {".claude/skills/other.md"}


def test_symlinks_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("s")
    root = tmp_path / "ws"
    root.mkdir()
    os.symlink(outside, root / "dirlink")
    os.symlink(outside / "secret.txt", root / "filelink")
    manifest = scan_workspace(root)
    assert not isinstance(manifest, ManifestUnavailable)
    assert set(manifest.entries) == {"dirlink", "filelink"}
    assert manifest.entries["dirlink"].kind == "symlink"
    assert manifest.entries["dirlink"].link_target == str(outside)
    # Changing the pointed-at content changes nothing in the workspace.
    (outside / "secret.txt").write_text("changed")
    assert compute_changes(manifest, scan_workspace(root)) == WorkspaceChanges((), 2)


def test_sha256_not_in_repr(tmp_path: Path) -> None:
    (tmp_path / "f").write_text("secret")
    manifest = scan_workspace(tmp_path)
    entry = manifest.entries["f"]
    assert entry.sha256 and entry.sha256 not in repr(entry)
    change = _by_path(_diff(tmp_path, lambda: (tmp_path / "f").write_text("secret2")))["f"]
    assert not hasattr(change, "sha256")


def test_non_utf8_filename(tmp_path: Path) -> None:
    raw = os.fsencode(tmp_path) + b"/bad-\xff.txt"
    try:
        with open(raw, "wb") as handle:
            handle.write(b"x")
    except OSError:
        pytest.skip("filesystem rejects non-UTF-8 names")
    manifest = scan_workspace(tmp_path)
    assert not isinstance(manifest, ManifestUnavailable)
    (name,) = manifest.entries
    assert name == "bad-\udcff.txt"


def test_fifo_not_opened(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "pipe")
    manifest = scan_workspace(tmp_path)
    assert manifest.entries["pipe"].kind == "other"


@pytest.mark.parametrize(
    ("link_path", "target", "escapes"),
    [
        ("l", "/etc/passwd", True),
        ("l", "../x", True),
        ("a/l", "../x", False),
        ("a/l", "../../x", True),
        ("l", "a/../../x", True),
        ("l", "a/./b", False),
        ("l", "a/b/..", False),
        ("a/b/l", "../../c", False),
    ],
)
def test_symlink_escape_string_analysis(tmp_path: Path, link_path: str, target: str, escapes: bool) -> None:
    (tmp_path / "a" / "b").mkdir(parents=True)
    before = scan_workspace(tmp_path)

    os.symlink(target, tmp_path / link_path)
    result = compute_changes(before, scan_workspace(tmp_path))
    assert _by_path(result)[link_path].symlink_escape is escapes


def test_symlink_escape_through_existing_escaping_link(tmp_path: Path) -> None:
    os.symlink("/etc", tmp_path / "pre")
    before = scan_workspace(tmp_path)
    os.symlink("pre/passwd", tmp_path / "new")
    changes = _by_path(compute_changes(before, scan_workspace(tmp_path)))
    assert set(changes) == {"new"}
    assert changes["new"].symlink_escape is True


def test_symlink_loop_fails_closed(tmp_path: Path) -> None:
    before = scan_workspace(tmp_path)
    os.symlink("b", tmp_path / "a")
    os.symlink("a", tmp_path / "b")
    changes = _by_path(compute_changes(before, scan_workspace(tmp_path)))
    assert changes["a"].symlink_escape and changes["b"].symlink_escape


def test_deleted_symlink_has_no_escape_flag(tmp_path: Path) -> None:
    os.symlink("/etc", tmp_path / "l")
    change = _by_path(_diff(tmp_path, lambda: (tmp_path / "l").unlink()))["l"]
    assert change.change == "deleted" and not change.symlink_escape


def test_entry_limit_returns_unavailable(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cm, "MAX_MANIFEST_ENTRIES", 3)
    for index in range(4):
        (tmp_path / f"f{index}").write_text("x")
    assert scan_workspace(tmp_path) == ManifestUnavailable("entry_limit_exceeded")


def test_hash_byte_limit_returns_unavailable(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cm, "MAX_HASHED_BYTES", 10)
    (tmp_path / "a").write_bytes(b"x" * 6)
    (tmp_path / "b").write_bytes(b"x" * 6)
    assert scan_workspace(tmp_path) == ManifestUnavailable("hash_byte_limit_exceeded")


def test_directory_limit_returns_unavailable(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cm, "MAX_MANIFEST_DIRECTORIES", 2)
    for index in range(3):
        (tmp_path / f"d{index}").mkdir()
    assert scan_workspace(tmp_path) == ManifestUnavailable("directory_limit_exceeded")


def test_traversal_error_returns_unavailable(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "f").write_text("x")
    locked.chmod(0)
    try:
        if os.access(locked, os.R_OK):
            pytest.skip("running with permissions that ignore chmod 0")
        result = scan_workspace(tmp_path)
    finally:
        locked.chmod(0o700)
    assert isinstance(result, ManifestUnavailable)
    assert result.reason.startswith(("scandir_failed", "open_failed"))


def test_missing_or_non_directory_root(tmp_path: Path) -> None:
    assert isinstance(scan_workspace(tmp_path / "missing"), ManifestUnavailable)
    (tmp_path / "f").write_text("x")
    assert scan_workspace(tmp_path / "f") == ManifestUnavailable("workspace_root_not_directory")
    os.symlink(tmp_path, tmp_path / "rootlink")
    assert scan_workspace(tmp_path / "rootlink") == ManifestUnavailable("workspace_root_not_directory")


def test_compute_changes_propagates_unavailable(tmp_path: Path) -> None:
    ok = scan_workspace(tmp_path)
    bad = ManifestUnavailable("x")
    assert compute_changes(bad, ok) == ManifestUnavailable("start_manifest_unavailable:x")
    assert compute_changes(ok, bad) == ManifestUnavailable("end_manifest_unavailable:x")


def test_task_needs_change_manifest() -> None:
    class E:
        def __init__(self, type: str) -> None:
            self.type = type

    assert not task_needs_change_manifest([E("exit_code"), E("command")])
    assert task_needs_change_manifest([E("exit_code"), E("change_limit")])
    assert task_needs_change_manifest([E("file_scope")])
    assert task_needs_change_manifest([E("file_changed")])


def test_symlink_escape_through_ignored_bytecode_link(tmp_path: Path) -> None:
    os.symlink("/etc", tmp_path / "bridge.pyc")
    (tmp_path / "__pycache__").mkdir()
    os.symlink("/etc", tmp_path / "__pycache__" / "relay")
    before = scan_workspace(tmp_path)
    os.symlink("bridge.pyc/passwd", tmp_path / "v1")
    os.symlink("__pycache__/relay/passwd", tmp_path / "v2")
    changes = _by_path(compute_changes(before, scan_workspace(tmp_path)))
    assert set(changes) == {"v1", "v2"}
    assert changes["v1"].symlink_escape and changes["v2"].symlink_escape


def test_time_limit_returns_unavailable(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cm, "MAX_SCAN_SECONDS", -1.0)
    (tmp_path / "f").write_text("x")
    assert scan_workspace(tmp_path) == ManifestUnavailable("time_limit_exceeded")


def test_time_limit_checked_while_hashing(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "f").write_bytes(b"x" * 10)
    ticks = iter([0.0, 0.0, 1000.0, 1000.0, 1000.0])
    monkeypatch.setattr(cm.time, "monotonic", lambda: next(ticks))
    assert scan_workspace(tmp_path) == ManifestUnavailable("time_limit_exceeded")


def test_depth_limit_returns_unavailable(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cm, "MAX_MANIFEST_DEPTH", 2)
    (tmp_path / "a" / "b" / "c" / "d").mkdir(parents=True)
    assert scan_workspace(tmp_path) == ManifestUnavailable("depth_limit_exceeded")


def test_deep_tree_within_limit(tmp_path: Path) -> None:
    deep = tmp_path.joinpath(*["d"] * 20)
    deep.mkdir(parents=True)
    (deep / "f").write_text("x")
    manifest = scan_workspace(tmp_path)
    assert list(manifest.entries) == ["/".join(["d"] * 20 + ["f"])]


def test_symlink_escape_through_skipped_git_symlink(tmp_path: Path) -> None:
    os.symlink("/etc", tmp_path / ".git")
    before = scan_workspace(tmp_path)
    os.symlink(".git/passwd", tmp_path / "visible")
    changes = _by_path(compute_changes(before, scan_workspace(tmp_path)))
    assert set(changes) == {"visible"} and changes["visible"].symlink_escape


def test_symlink_into_untraversed_git_dir_fails_closed(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    before = scan_workspace(tmp_path)
    os.symlink(".git/config", tmp_path / "visible")
    assert _by_path(compute_changes(before, scan_workspace(tmp_path)))["visible"].symlink_escape


def test_symlink_through_excluded_mount_symlink(tmp_path: Path) -> None:
    (tmp_path / ".claude" / "skills").mkdir(parents=True)
    os.symlink("/etc", tmp_path / ".claude" / "skills" / "s")
    before = scan_workspace(tmp_path, exclude=[".claude/skills/s"])
    os.symlink(".claude/skills/s/passwd", tmp_path / "visible")
    after = scan_workspace(tmp_path, exclude=[".claude/skills/s"])
    assert _by_path(compute_changes(before, after))["visible"].symlink_escape


def test_deadline_after_eof_read(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "f").write_bytes(b"x")
    # check_time (entry), hasher read #1, hasher read at EOF (expired).
    ticks = iter([0.0, 0.0, 0.0, 0.0, 1000.0, 1000.0, 1000.0])
    monkeypatch.setattr(cm.time, "monotonic", lambda: next(ticks))
    assert scan_workspace(tmp_path) == ManifestUnavailable("time_limit_exceeded")


def test_symlink_analysis_budget(tmp_path: Path, monkeypatch) -> None:
    os.symlink("./" * 100 + "loop", tmp_path / "loop")
    before = scan_workspace(tmp_path)
    for index in range(5):
        os.symlink("loop", tmp_path / f"link{index}")
    after = scan_workspace(tmp_path)
    monkeypatch.setattr(cm, "MAX_RESOLVE_PARTS_TOTAL", 50)
    assert compute_changes(before, after) == ManifestUnavailable("symlink_analysis_budget_exceeded")


def test_symlink_per_link_part_cap_fails_closed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cm, "_MAX_RESOLVE_PARTS_PER_LINK", 10)
    before = scan_workspace(tmp_path)
    os.symlink("./" * 50 + "x", tmp_path / "long")
    assert _by_path(compute_changes(before, scan_workspace(tmp_path)))["long"].symlink_escape
