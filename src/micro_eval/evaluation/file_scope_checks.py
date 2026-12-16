"""Judgment of file_scope / file_changed / change_limit expectations.

Pure functions over the engine-collected change list (task-file-scope spec
S3). They never touch the filesystem and never see file content or digests;
only paths, change kinds and sizes reach the summary and evidence metadata.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from micro_eval.engine.adapter import Redactor
from micro_eval.engine.change_manifest import (
    ManifestUnavailable,
    WorkspaceChange,
    WorkspaceChangesResult,
)
from micro_eval.models.file_scope import (
    InvalidPathError,
    compile_glob,
    compile_globs,
    matches_any,
)
from micro_eval.models.task import ExpectationSpec

MAX_VIOLATIONS = 50
SUMMARY_LIMIT = 500


@dataclass(frozen=True)
class Violation:
    path: str
    change: str
    rule: str  # readonly | not_allowed | symlink_escape


def safe_path_text(path: str, redactor: Redactor) -> str:
    """Redact a workspace path and make it safe to serialize.

    Non-UTF-8 file names arrive as surrogate escapes; they are rendered with
    backslash escapes so JSON / SQLite writers never see lone surrogates.
    """
    # Redact first: a declared secret may itself contain non-UTF-8 bytes
    # (surrogate escapes) and would no longer match after escaping.
    text = redactor.redact(path).encode("utf-8", "backslashreplace").decode("utf-8")
    return redactor.redact(text)


def evaluate_file_scope_expectation(
    expectation: ExpectationSpec,
    changes_result: WorkspaceChangesResult | None,
    redactor: Redactor,
) -> tuple[bool, str, dict[str, str | int | float | bool | None]]:
    """Return ``(ok, summary, metadata)``; unavailable input fails closed."""
    kind = expectation.type
    if changes_result is None:
        return False, f"{kind}: unavailable: change manifest was not collected", {
            "unavailable": True,
            "unavailable_reason": "manifest_not_collected",
        }
    if isinstance(changes_result, ManifestUnavailable):
        reason = redactor.redact(changes_result.reason)
        return False, f"{kind}: unavailable: {reason}", {
            "unavailable": True,
            "unavailable_reason": reason[:200],
        }
    changes = changes_result.changes
    if kind == "file_scope":
        return _file_scope(expectation, changes, redactor)
    if kind == "file_changed":
        return _file_changed(expectation, changes, redactor)
    return _change_limit(expectation, changes, redactor)


def _file_scope(
    expectation: ExpectationSpec,
    changes: tuple[WorkspaceChange, ...],
    redactor: Redactor,
) -> tuple[bool, str, dict[str, str | int | float | bool | None]]:
    extra = expectation.model_extra or {}
    allowed = compile_globs(extra.get("allowed_files") or [])
    readonly = compile_globs(extra.get("readonly_files") or [])
    violations: list[Violation] = []
    for change in changes:
        try:
            is_readonly = matches_any(readonly, change.path)
            is_allowed = (not allowed) or matches_any(allowed, change.path)
        except InvalidPathError:
            # An unmatchable engine path cannot be proven in scope.
            violations.append(Violation(change.path, change.change, "not_allowed"))
            continue
        # readonly (deny) wins over allowed_files.
        if is_readonly:
            violations.append(Violation(change.path, change.change, "readonly"))
        elif not is_allowed:
            violations.append(Violation(change.path, change.change, "not_allowed"))
        if change.symlink_escape:
            violations.append(Violation(change.path, change.change, "symlink_escape"))
    if not violations:
        return True, f"file_scope: {len(changes)} changed path(s), all within scope", {
            "violation_count": 0,
            "violations_truncated": False,
        }
    labels = {
        "readonly": "readonly",
        "not_allowed": "not in allowed_files",
        "symlink_escape": "symlink_escape",
    }
    shown = violations[:MAX_VIOLATIONS]
    listing = ", ".join(
        f"{safe_path_text(v.path, redactor)} ({v.change}, {labels[v.rule]})" for v in shown
    )
    summary = f"file_scope: {len(violations)} violation(s): {listing}"
    metadata: dict[str, str | int | float | bool | None] = {
        "violation_count": len(violations),
        "violations": json.dumps(
            [
                {"path": safe_path_text(v.path, redactor), "change": v.change, "rule": v.rule}
                for v in shown
            ],
            ensure_ascii=True,
        ),
        "violations_truncated": len(violations) > MAX_VIOLATIONS,
    }
    return False, summary, metadata


def _file_changed(
    expectation: ExpectationSpec,
    changes: tuple[WorkspaceChange, ...],
    redactor: Redactor,
) -> tuple[bool, str, dict[str, str | int | float | bool | None]]:
    pattern = str(expectation.value)
    wanted = str((expectation.model_extra or {}).get("change", "any"))
    glob = compile_glob(pattern)
    matched = 0
    for change in changes:
        if wanted != "any" and change.change != wanted:
            continue
        try:
            if glob.matches(change.path):
                matched += 1
        except InvalidPathError:
            continue
    shown_pattern = redactor.redact(pattern)
    ok = matched > 0
    summary = (
        f"file_changed {shown_pattern} ({wanted}): {matched} matching change(s)"
        if ok
        else f"file_changed {shown_pattern} ({wanted}): no matching change"
    )
    return ok, summary, {"matched_count": matched, "change": wanted}


def _change_limit(
    expectation: ExpectationSpec,
    changes: tuple[WorkspaceChange, ...],
    redactor: Redactor,
) -> tuple[bool, str, dict[str, str | int | float | bool | None]]:
    max_files = int((expectation.model_extra or {})["max_files"])
    count = len(changes)
    ok = count <= max_files
    if ok:
        summary = f"change_limit: {count} changed path(s) within limit {max_files}"
    else:
        listing = ", ".join(
            f"{safe_path_text(c.path, redactor)} ({c.change})" for c in changes[:MAX_VIOLATIONS]
        )
        summary = f"change_limit: {count} changed path(s) exceeds limit {max_files}: {listing}"
    return ok, summary, {"changed_count": count, "max_files": max_files}
