"""Unit tests for file-scope judgment (GRO-1246)."""

from __future__ import annotations

import json

import pytest

from micro_eval.engine.adapter import Redactor
from micro_eval.engine.change_manifest import ManifestUnavailable, WorkspaceChange, WorkspaceChanges
from micro_eval.evaluation.file_scope_checks import MAX_VIOLATIONS, evaluate_file_scope_expectation
from micro_eval.models.task import ExpectationSpec


def _change(path, change="modified", escape=False):
    return WorkspaceChange(path=path, change=change, kind_before="file", kind_after="file",
                           size_before=1, size_after=2, symlink_escape=escape)


def _result(*changes):
    return WorkspaceChanges(changes=tuple(changes), entries_scanned=10)


def _eval(spec: dict, result, redactor=None):
    return evaluate_file_scope_expectation(ExpectationSpec(**spec), result, redactor or Redactor({}))


def test_deny_wins_over_allow() -> None:
    ok, summary, meta = _eval(
        {"type": "file_scope", "allowed_files": ["tests/**"], "readonly_files": ["tests/**"]},
        _result(_change("tests/a.py")))
    assert not ok and "(modified, readonly)" in summary
    assert json.loads(meta["violations"])[0]["rule"] == "readonly"


def test_rename_checks_both_ends() -> None:
    ok, _, meta = _eval(
        {"type": "file_scope", "readonly_files": ["tests/**"]},
        _result(_change("tests/a.py", "deleted"), _change("src/a.py", "added")))
    assert not ok and meta["violation_count"] == 1


def test_symlink_escape_violates_even_if_allowed() -> None:
    ok, summary, meta = _eval(
        {"type": "file_scope", "allowed_files": ["**/*"]},
        _result(_change("lnk", "added", escape=True)))
    assert not ok and "symlink_escape" in summary


def test_violations_truncated_at_50() -> None:
    changes = [_change(f"f{i}.py", "added") for i in range(60)]
    ok, summary, meta = _eval({"type": "file_scope", "allowed_files": ["x"]}, _result(*changes))
    assert not ok and meta["violation_count"] == 60
    assert len(json.loads(meta["violations"])) == MAX_VIOLATIONS
    assert meta["violations_truncated"] is True


def test_file_changed_kinds() -> None:
    result = _result(_change("a.py", "added"))
    assert _eval({"type": "file_changed", "path": "a.py", "change": "added"}, result)[0]
    assert not _eval({"type": "file_changed", "path": "a.py", "change": "modified"}, result)[0]
    assert _eval({"type": "file_changed", "path": "*.py"}, result)[0]
    assert not _eval({"type": "file_changed", "path": "b.py"}, _result())[0]


def test_change_limit_boundaries() -> None:
    result = _result(_change("a"), _change("b"))
    assert _eval({"type": "change_limit", "max_files": 2}, result)[0]
    assert not _eval({"type": "change_limit", "max_files": 1}, result)[0]
    assert _eval({"type": "change_limit", "max_files": 0}, _result())[0]


@pytest.mark.parametrize("spec", [
    {"type": "file_scope", "readonly_files": ["a"]},
    {"type": "file_changed", "path": "a"},
    {"type": "change_limit", "max_files": 5},
])
def test_unavailable_and_missing_fail_closed(spec) -> None:
    ok, summary, meta = _eval(spec, ManifestUnavailable("entry_limit_exceeded"))
    assert not ok and "unavailable: entry_limit_exceeded" in summary and meta["unavailable"] is True
    ok, summary, _ = _eval(spec, None)
    assert not ok and "unavailable" in summary


def test_secret_path_redacted_in_summary_and_violations() -> None:
    secret = "sk-ant-abcdef123456"
    _, summary, meta = _eval(
        {"type": "file_scope", "allowed_files": ["x"]}, _result(_change(secret, "added")),
        Redactor({"K": secret}))
    assert secret not in summary and secret not in meta["violations"]


def test_non_utf8_name_is_serializable() -> None:
    name = "bad\udcff.py"
    _, summary, meta = _eval({"type": "file_scope", "allowed_files": ["x"]}, _result(_change(name, "added")))
    summary.encode("utf-8")
    json.dumps(meta).encode("utf-8")


def test_changes_artifact_respects_cap_and_redacts(tmp_path) -> None:
    from micro_eval.store.artifact_store import ArtifactStore

    secret = "sk-ant-abcdef123456"
    changes = _result(_change(secret, "added"), *[_change(f"f{i}") for i in range(50)])
    store = ArtifactStore(tmp_path / "run")
    artifact = store.persist_workspace_changes("c1", changes, Redactor({"K": secret}))
    text = (tmp_path / "run" / artifact.path).read_text()
    assert secret not in text and artifact.kind == "file_changes" and artifact.warning is None
    small = ArtifactStore(tmp_path / "run2", artifact_cap_bytes=100)
    artifact = small.persist_workspace_changes("c1", changes, Redactor({}))
    payload = json.loads((tmp_path / "run2" / artifact.path).read_text())
    assert payload["truncated"] is True and payload["changes"] == []
    assert artifact.warning == "skipped_oversized"


def test_non_utf8_secret_in_path_is_redacted() -> None:
    import os

    secret = os.fsdecode(b"sk-secret-\xff")
    _, summary, meta = _eval(
        {"type": "file_scope", "allowed_files": ["x"]}, _result(_change(secret, "added")),
        Redactor({"K": secret}))
    assert "sk-secret" not in summary and "sk-secret" not in meta["violations"]


def test_change_limit_failure_lists_paths() -> None:
    ok, summary, _ = _eval({"type": "change_limit", "max_files": 1},
                           _result(_change("a.py"), _change("b.py", "added")))
    assert not ok and "a.py (modified)" in summary and "b.py (added)" in summary


def test_changes_artifact_never_overwrites_agent_file_and_tiny_cap(tmp_path) -> None:
    from micro_eval.store.artifact_store import ArtifactStore

    store = ArtifactStore(tmp_path / "run")
    existing = store.cell_dir("c1") / "workspace-changes.json"
    existing.write_text("agent data")
    artifact = store.persist_workspace_changes("c1", _result(_change("a")), Redactor({}))
    assert existing.read_text() == "agent data"
    assert artifact.path != "cells/c1/workspace-changes.json" and "workspace-changes." in artifact.path
    tiny = ArtifactStore(tmp_path / "run3", artifact_cap_bytes=1)
    artifact = tiny.persist_workspace_changes("c1", _result(_change("a")), Redactor({}))
    assert (tmp_path / "run3" / artifact.path).stat().st_size <= 1
