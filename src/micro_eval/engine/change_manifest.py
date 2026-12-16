"""Before/after workspace change manifest (task-file-scope spec, S2).

The manifest is the evidence base for the ``file_scope`` / ``file_changed`` /
``change_limit`` expectations. It is collected by the engine, never derived
from ``diff_text``, and only when a task declares one of those expectations.

Safety properties (security-development-guidelines):
* No shell and no subprocess: only ``os.scandir`` / ``os.lstat`` / ``os.open``.
* Symlinks are never followed (directory links are not descended, link
  targets are recorded as strings, files are opened with ``O_NOFOLLOW``).
* The traversal root is the cell workspace; ``.git`` at the root is skipped.
* sha256 digests live only in memory on ``ManifestEntry`` (excluded from
  ``repr``) and are never copied into ``WorkspaceChange`` or persisted.
* Any limit breach or traversal error yields ``ManifestUnavailable``; partial
  results are never returned.
"""

from __future__ import annotations

import hashlib
import os
import stat
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

# Expectation types that turn the manifest on.
FILE_SCOPE_EXPECTATION_TYPES = frozenset({"file_scope", "file_changed", "change_limit"})

# Engine constants (spec §4.4 / Q6); intentionally not configurable in v1.
MAX_MANIFEST_ENTRIES = 20_000
MAX_HASHED_BYTES = 512 * 1024 * 1024
# Resource guards beyond the spec's initial values: directory count (deep
# empty trees are not entries) and wall-clock budget per scan.
MAX_MANIFEST_DIRECTORIES = 20_000
MAX_SCAN_SECONDS = 120.0
# Directory fds are held along the current path, so depth is bounded below
# typical fd limits (macOS default 256).
MAX_MANIFEST_DEPTH = 64
_HASH_CHUNK = 1024 * 1024
_MAX_SYMLINK_HOPS = 40
# Symlink-resolution work bounds: per link (exceeding fails closed as an
# escape) and per compute_changes call (exceeding makes the result unavailable).
_MAX_RESOLVE_PARTS_PER_LINK = 4096
MAX_RESOLVE_PARTS_TOTAL = 2_000_000

EntryKind = Literal["file", "symlink", "other"]
ChangeKind = Literal["added", "modified", "deleted"]


@dataclass(frozen=True)
class ManifestEntry:
    """One regular file / symlink / special file at a workspace-relative path."""

    path: str
    kind: EntryKind
    mode: int
    size: int
    # In-memory only: never persisted or logged (low-entropy secrets).
    sha256: str | None = field(default=None, repr=False, compare=True)
    link_target: str | None = None


@dataclass(frozen=True)
class WorkspaceManifest:
    """Complete scan of a workspace (never partial)."""

    entries: dict[str, ManifestEntry]
    # Ignored symlinks (relay metadata for escape analysis only; never entries).
    relay_links: dict[str, str] = field(default_factory=dict, repr=False)
    # Skipped, untraversed paths (root .git, subject mount). A symlink that
    # resolves into one cannot be judged by string analysis.
    opaque_paths: frozenset[str] = field(default_factory=frozenset, repr=False)

    @property
    def entries_scanned(self) -> int:
        return len(self.entries)


@dataclass(frozen=True)
class ManifestUnavailable:
    """Manifest could not be produced; consumers must fail closed."""

    reason: str


@dataclass(frozen=True)
class WorkspaceChange:
    """One changed path. Carries no digest and no file content."""

    path: str
    change: ChangeKind
    kind_before: EntryKind | None
    kind_after: EntryKind | None
    size_before: int | None
    size_after: int | None
    mode_changed: bool = False
    type_changed: bool = False
    # True for an added/modified symlink whose target leaves the workspace
    # (string-level analysis only; input for the ``symlink_escape`` rule).
    symlink_escape: bool = False


@dataclass(frozen=True)
class WorkspaceChanges:
    """Change list between the start and end manifests."""

    changes: tuple[WorkspaceChange, ...]
    entries_scanned: int


# Either a usable change list or the reason it is unavailable.
WorkspaceChangesResult = WorkspaceChanges | ManifestUnavailable


def task_needs_change_manifest(expectations: Iterable[object]) -> bool:
    """True when any expectation is one of the file-scope types."""
    return any(
        getattr(expectation, "type", None) in FILE_SCOPE_EXPECTATION_TYPES
        for expectation in expectations
    )


class _Unavailable(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _is_ignored_file(name: str) -> bool:
    return name.endswith((".pyc", ".pyo"))


def _normalize_excludes(root: Path, excludes: Iterable[str]) -> frozenset[str]:
    normalized: set[str] = set()
    for raw in excludes:
        if not raw:
            continue
        candidate = PurePosixPath(raw)
        if candidate.is_absolute():
            try:
                candidate = candidate.relative_to(PurePosixPath(root.as_posix()))
            except ValueError:
                continue
        parts = [part for part in candidate.parts if part not in {"", "."}]
        if parts:
            normalized.add("/".join(parts))
    return frozenset(normalized)


def _hash_regular_file(
    name: str, dir_fd: int, expected_dev_ino: tuple[int, int], budget: list[int], deadline: float
) -> tuple[str, int]:
    """Stream-hash one file opened relative to its parent fd, never following links."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except OSError as exc:
        raise _Unavailable(f"open_failed:{exc.__class__.__name__}") from exc
    try:
        info = os.fstat(fd)
        # The entry may have been swapped between lstat and open.
        if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != expected_dev_ino:
            raise _Unavailable("entry_changed_during_scan")
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, _HASH_CHUNK)
            # Deadline is checked after every read, including the EOF read.
            if time.monotonic() > deadline:
                raise _Unavailable("time_limit_exceeded")
            if not chunk:
                break
            total += len(chunk)
            budget[0] += len(chunk)
            if budget[0] > MAX_HASHED_BYTES:
                raise _Unavailable("hash_byte_limit_exceeded")
            digest.update(chunk)
        return digest.hexdigest(), total
    except OSError as exc:
        raise _Unavailable(f"read_failed:{exc.__class__.__name__}") from exc
    finally:
        os.close(fd)


def scan_workspace(root: Path, *, exclude: Iterable[str] = ()) -> WorkspaceManifest | ManifestUnavailable:
    """Walk ``root`` without following symlinks and return a full manifest.

    ``exclude`` holds workspace-relative paths (e.g. the subject mount) that
    are engine input rather than agent output. Names are decoded with the
    filesystem encoding (``surrogateescape``), so non-UTF-8 names are kept.
    Every directory is opened relative to its parent fd with
    ``O_NOFOLLOW | O_DIRECTORY``, so a concurrent swap of a directory for a
    symlink cannot redirect the walk outside the workspace.
    """
    if os.scandir not in os.supports_fd or os.open not in os.supports_dir_fd:
        return ManifestUnavailable("platform_unsupported")
    try:
        return _scan(root, _normalize_excludes(root, exclude))
    except _Unavailable as exc:
        return ManifestUnavailable(exc.reason)
    except OSError as exc:
        return ManifestUnavailable(f"scan_failed:{exc.__class__.__name__}")
    except RecursionError:
        return ManifestUnavailable("depth_limit_exceeded")


class _ScanState:
    def __init__(self, excluded: frozenset[str]) -> None:
        self.excluded = excluded
        self.deadline = time.monotonic() + MAX_SCAN_SECONDS
        self.budget = [0]
        self.entries: dict[str, ManifestEntry] = {}
        # Symlinks the manifest ignores (bytecode names, __pycache__ contents)
        # are still kept as relays for the escape analysis only.
        self.relays: dict[str, str] = {}
        self.opaque: set[str] = set()
        self.directories = 1

    def check_time(self) -> None:
        if time.monotonic() > self.deadline:
            raise _Unavailable("time_limit_exceeded")

    def add_relay(self, rel: str, target: str) -> None:
        if len(self.relays) >= MAX_MANIFEST_ENTRIES:
            raise _Unavailable("entry_limit_exceeded")
        self.relays[rel] = target


def _scan(root: Path, excluded: frozenset[str]) -> WorkspaceManifest:
    root_str = os.fspath(root)
    try:
        root_info = os.lstat(root_str)
    except OSError as exc:
        raise _Unavailable(f"workspace_root_unreadable:{exc.__class__.__name__}") from exc
    if not stat.S_ISDIR(root_info.st_mode):
        raise _Unavailable("workspace_root_not_directory")
    try:
        root_fd = os.open(root_str, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        raise _Unavailable(f"workspace_root_unreadable:{exc.__class__.__name__}") from exc
    try:
        info = os.fstat(root_fd)
        if (info.st_dev, info.st_ino) != (root_info.st_dev, root_info.st_ino):
            raise _Unavailable("entry_changed_during_scan")
        state = _ScanState(excluded)
        _scan_dir(state, root_fd, "", 0, relay_only=False)
        state.check_time()
    finally:
        os.close(root_fd)
    return WorkspaceManifest(state.entries, state.relays, frozenset(state.opaque))


def _scan_dir(state: _ScanState, dir_fd: int, rel_dir: str, depth: int, *, relay_only: bool) -> None:
    if depth > MAX_MANIFEST_DEPTH:
        raise _Unavailable("depth_limit_exceeded")
    subdirs: list[tuple[str, str, tuple[int, int], bool]] = []
    try:
        iterator = os.scandir(dir_fd)
    except OSError as exc:
        raise _Unavailable(f"scandir_failed:{exc.__class__.__name__}") from exc
    # Streamed: limits are checked per child, never after materializing a
    # whole (possibly huge) directory listing.
    with iterator:
        for child in iterator:
            state.check_time()
            name = child.name
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if (rel_dir == "" and name == ".git") or rel in state.excluded:
                # Not traversed or recorded; a symlink here is kept as a relay
                # (no descent) and the path is marked opaque for escape checks.
                state.opaque.add(rel)
                try:
                    if stat.S_ISLNK(child.stat(follow_symlinks=False).st_mode):
                        state.add_relay(rel, os.readlink(name, dir_fd=dir_fd))
                except OSError as exc:
                    raise _Unavailable(f"lstat_failed:{exc.__class__.__name__}") from exc
                continue
            try:
                info = child.stat(follow_symlinks=False)
            except OSError as exc:
                raise _Unavailable(f"lstat_failed:{exc.__class__.__name__}") from exc
            mode_type = info.st_mode
            if stat.S_ISDIR(mode_type):
                state.directories += 1
                if state.directories > MAX_MANIFEST_DIRECTORIES:
                    raise _Unavailable("directory_limit_exceeded")
                subdirs.append((name, rel, (info.st_dev, info.st_ino), relay_only or name == "__pycache__"))
                continue
            ignored = relay_only or _is_ignored_file(name)
            if stat.S_ISLNK(mode_type):
                try:
                    target = os.readlink(name, dir_fd=dir_fd)
                except OSError as exc:
                    raise _Unavailable(f"readlink_failed:{exc.__class__.__name__}") from exc
                if ignored:
                    state.add_relay(rel, target)
                    continue
                if len(state.entries) >= MAX_MANIFEST_ENTRIES:
                    raise _Unavailable("entry_limit_exceeded")
                state.entries[rel] = ManifestEntry(
                    rel, "symlink", stat.S_IMODE(mode_type),
                    len(target.encode("utf-8", "surrogateescape")), link_target=target,
                )
                continue
            if ignored:
                continue
            if len(state.entries) >= MAX_MANIFEST_ENTRIES:
                raise _Unavailable("entry_limit_exceeded")
            perm = stat.S_IMODE(mode_type)
            if stat.S_ISREG(mode_type):
                digest, size = _hash_regular_file(
                    name, dir_fd, (info.st_dev, info.st_ino), state.budget, state.deadline
                )
                state.entries[rel] = ManifestEntry(rel, "file", perm, size, sha256=digest)
            else:
                # FIFO / socket / device: never opened (could block); the
                # mode and type are still compared.
                state.entries[rel] = ManifestEntry(rel, "other", perm, 0)
    for name, rel, dev_ino, child_relay_only in subdirs:
        try:
            child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dir_fd)
        except OSError as exc:
            raise _Unavailable(f"open_failed:{exc.__class__.__name__}") from exc
        try:
            info = os.fstat(child_fd)
            if (info.st_dev, info.st_ino) != dev_ino:
                raise _Unavailable("entry_changed_during_scan")
            _scan_dir(state, child_fd, rel, depth + 1, relay_only=child_relay_only)
        finally:
            os.close(child_fd)


def _symlink_escapes(path: str, target: str, links: dict[str, str], opaque: frozenset[str] = frozenset(), work: list[int] | None = None) -> bool:
    """String-level check: does the link target leave the workspace root?

    Never touches the filesystem. Intermediate symlinks known from the end
    manifest are expanded so a link routed through another link is judged by
    its real destination; hop overflow fails closed.
    """
    if target.startswith("/"):
        return True
    stack = [part for part in path.split("/")[:-1]]
    pending: deque[str] = deque(target.split("/"))
    hops = 0
    steps = 0
    while pending:
        part = pending.popleft()
        steps += 1
        if work is not None:
            work[0] += 1
            if work[0] > MAX_RESOLVE_PARTS_TOTAL:
                raise _Unavailable("symlink_analysis_budget_exceeded")
        if steps > _MAX_RESOLVE_PARTS_PER_LINK:
            return True
        if part in {"", "."}:
            continue
        if part == "..":
            if not stack:
                return True
            stack.pop()
            continue
        stack.append(part)
        candidate = "/".join(stack)
        nested = links.get(candidate)
        if nested is not None:
            hops += 1
            if hops > _MAX_SYMLINK_HOPS or nested.startswith("/"):
                return True
            stack.pop()
            pending.extendleft(reversed(nested.split("/")))
        elif candidate in opaque:
            # Resolves into an untraversed subtree: cannot be proven inside.
            return True
    return False


def _modified(before: ManifestEntry, after: ManifestEntry) -> tuple[bool, bool, bool]:
    """Return (modified, mode_changed, type_changed)."""
    type_changed = before.kind != after.kind
    mode_changed = before.mode != after.mode
    content_changed = (
        before.size != after.size
        or before.sha256 != after.sha256
        or before.link_target != after.link_target
    )
    return type_changed or mode_changed or content_changed, mode_changed, type_changed


def compute_changes(
    before: WorkspaceManifest | ManifestUnavailable,
    after: WorkspaceManifest | ManifestUnavailable,
) -> WorkspaceChangesResult:
    """Pure difference of two manifests; a rename is a delete plus an add."""
    if isinstance(before, ManifestUnavailable):
        return ManifestUnavailable(f"start_manifest_unavailable:{before.reason}")
    if isinstance(after, ManifestUnavailable):
        return ManifestUnavailable(f"end_manifest_unavailable:{after.reason}")
    links = dict(after.relay_links)
    links.update(
        (path, entry.link_target)
        for path, entry in after.entries.items()
        if entry.kind == "symlink" and entry.link_target is not None
    )
    changes: list[WorkspaceChange] = []
    work = [0]
    try:
        for path in sorted(set(before.entries) | set(after.entries), key=lambda p: p.encode("utf-8", "surrogateescape")):
            old = before.entries.get(path)
            new = after.entries.get(path)
            if old is None and new is not None:
                changes.append(WorkspaceChange(
                    path, "added", None, new.kind, None, new.size,
                    symlink_escape=_escape(new, links, after.opaque_paths, work),
                ))
            elif new is None and old is not None:
                changes.append(WorkspaceChange(path, "deleted", old.kind, None, old.size, None))
            elif old is not None and new is not None:
                modified, mode_changed, type_changed = _modified(old, new)
                if modified:
                    changes.append(WorkspaceChange(
                        path, "modified", old.kind, new.kind, old.size, new.size,
                        mode_changed=mode_changed, type_changed=type_changed,
                        symlink_escape=_escape(new, links, after.opaque_paths, work),
                    ))
    except _Unavailable as exc:
        return ManifestUnavailable(exc.reason)
    return WorkspaceChanges(tuple(changes), entries_scanned=after.entries_scanned)


def _escape(entry: ManifestEntry, links: dict[str, str], opaque: frozenset[str], work: list[int]) -> bool:
    return (
        entry.kind == "symlink"
        and entry.link_target is not None
        and _symlink_escapes(entry.path, entry.link_target, links, opaque, work)
    )
