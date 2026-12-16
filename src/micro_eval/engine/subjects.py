"""Subject (experimental variable) resolution, validation, and mounting.

All path and content rules for a declared Subject live here. The module
never starts a subprocess, never builds ``.micro-eval/runs`` paths, and
never touches the run store. Messages carry only ``alias:relative_path``
references — never an absolute host path (spec §3.2, GRO-1060 contract).

Plan-time (:func:`resolve_plan_subjects`) rejects unsafe or unsupported
subjects before any cell runs; mount-time (:func:`mount_subject`) repeats
the same checks against the current host state and copies the bytes into
the cell workspace through :class:`~micro_eval.engine.execution.ExecutionContext`.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import logging
import os
import re
import stat
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import yaml
from pydantic import BaseModel

from micro_eval.engine.adapter import Redactor
from micro_eval.engine.execution import ExecutionContext, WorkspaceEntryExistsError, _owned_io
from micro_eval.engine.providers.git_worktree import WorkspaceProviderError
from micro_eval.harness.catalog import is_derived
from micro_eval.engine.providers.remote_files import (
    CONTROL_NAMES, ENTRY_LIMIT, TRANSFER_LIMIT, open_dir_chain, safe_relative,
)
from micro_eval.models.column_mount import MountSpec
from micro_eval.models.configuration import (
    SUBJECT_ROOT_ALIAS_RE, ConfigurationSpec, SubjectKind, SubjectSpec,
)
from micro_eval.models.environment import SubjectEvidence, SubjectMount

SUBJECT_DIGEST_VERSION = "micro-eval-subject-v1"
MOUNT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
FRONTMATTER_LIMIT = 64 * 1024
SKILL_MD_NAME = "SKILL.md"
# Single-file kinds (GRO-1291): ``prompt`` and ``instructions`` subjects are one
# UTF-8 regular file instead of a skill directory.
FILE_SUBJECT_KINDS = frozenset({SubjectKind.prompt, SubjectKind.instructions})
FILE_DIGEST_VERSION = "micro-eval-subject-file-v1"
# Claude Code reads project instructions from this file (relative to cwd).
INSTRUCTIONS_TARGET = PurePosixPath("CLAUDE.md")
# evidence ``mount_path`` of a staged prompt: it lives in the cell's output
# staging area, not in the workspace, so the label says so explicitly.
PROMPT_MOUNT_LABEL = "staging:.tmp/subject/prompt.md"
# Claude Code reads project skills from this directory (relative to cwd).
MOUNT_BASE = PurePosixPath(".claude/skills")


@dataclass(frozen=True)
class MountRule:
    """Where one harness reads a mounted subject from (spec 3.2.4).

    ``protected_prefix`` is set when ``skill_base`` starts with a protected
    name (``CONTROL_NAMES``): the mount may write below exactly that prefix
    and nowhere else. ``remote`` says whether providers other than the local
    one can host the mount. ``None`` for ``skill_base`` / ``instructions_target``
    and ``prompt=False`` mean the harness has no rule for that kind (a custom
    column declares exactly the rules it wants, GRO-1296).
    """

    skill_base: PurePosixPath | None
    instructions_target: PurePosixPath | None
    protected_prefix: PurePosixPath | None = None
    remote: bool = True
    prompt: bool = True


_CLAUDE_RULE = MountRule(MOUNT_BASE, INSTRUCTIONS_TARGET)
# Explicit ``harness: custom`` without any ``mount``: nothing can be mounted.
_NO_RULE = MountRule(None, None, prompt=False)
# 2026-10-06 probe (GRO-1281): codex loads project skills from .agents/skills.
# The remote transfer skips ``.agents``, so Codex mounts are local only.
CODEX_MOUNT_BASE = PurePosixPath(".agents/skills")
_CODEX_RULE = MountRule(
    CODEX_MOUNT_BASE, PurePosixPath("AGENTS.md"), protected_prefix=CODEX_MOUNT_BASE, remote=False,
    prompt=False,
)


def custom_mount_rule(mount: MountSpec) -> MountRule:
    """Rule built from the ``mount`` a custom column declares.

    The targets already passed the literal path rule at load time and pass
    ``safe_relative`` again on every write. They never get the protected-name
    exemption: that is reserved for the code constant of the Codex rule.
    """
    return MountRule(
        PurePosixPath(mount.skill.target_dir) if mount.skill is not None else None,
        PurePosixPath(mount.instructions.target_file) if mount.instructions is not None else None,
        prompt=mount.prompt is not None,
    )


def mount_rule_for(harness: str | None, mount: MountSpec | None = None) -> MountRule:
    """Mount rule of a column.

    Catalog harnesses carry their own rule. A custom column (``harness:
    custom`` or an argv-style column without ``harness``) uses the rules in
    its ``mount``; an argv-style column without any keeps the implicit
    ``.claude/skills`` rule (the Claude layout, as before ``mount`` existed;
    the plan and cell lifecycle only ever mount a skill through it), and an
    explicit custom column without ``mount`` has no rule at all.
    """
    if harness == "codex-cli":
        return _CODEX_RULE
    if is_derived(harness):
        return _CLAUDE_RULE
    if mount is not None:
        return custom_mount_rule(mount)
    return _CLAUDE_RULE if harness is None else _NO_RULE


# Marks a column that uses the deterministic echo harness fixture; the key
# only suppresses the I9.1 non-claude warning (R24), nothing else.
ECHO_HARNESS_ENV_KEY = "MICRO_EVAL_TEST_HARNESS"
ECHO_HARNESS_ENV_VALUE = "echo-subject"

logger = logging.getLogger(__name__)

# Reserved root alias: always present, refers to the project (or workspace)
# root, and can never be redeclared through --subject-root (R9).
RESERVED_ROOT_ALIAS = "project"
# Default user-level roots (R9): alias -> directory below the operator home.
# Only the ones that exist are registered by default; an explicit
# --subject-root replaces all three.
USER_ROOT_DEFAULTS: tuple[tuple[str, str], ...] = (
    ("claude-user", ".claude/skills"),
    ("agents-user", ".agents/skills"),
    ("codex-user", ".codex/skills"),
)

# Discovery caps (spec §3.2.2 / plan §3.3): a subject directory sits at most
# DISCOVERY_MAX_DEPTH segments below its root; directories with these names
# are never entered during discovery and are not recorded as skipped.
DISCOVERY_MAX_DEPTH = 3
DISCOVERY_SKIP_DIR_NAMES = frozenset({".git", ".micro-eval", "node_modules", ".venv", "__pycache__"})
# Per-root subject cap, global subject cap, skipped cap (R30), and the total
# byte budget the whole listing may read.
LISTING_MAX_PER_ROOT = 200
LISTING_MAX_TOTAL = 500
SKIPPED_LIMIT = 500
LISTING_TOTAL_BYTES = 256 * 1024 * 1024
# Maximum registered roots per registration, excluding the reserved
# ``project`` entry. Mirrors the consumer schema's roots-array cap so a
# registration the CLI accepts can never fail the API listing (review round
# 4, finding 3).
MAX_REGISTERED_ROOTS = 64

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)

NAME_LIMIT = 256
VERSION_LIMIT = 128
# Directory-nesting cap below the skill directory: keeps the recursive scan
# bounded (together with ENTRY_LIMIT / byte_limit) so a pathological tree
# fails as a structured subject error instead of a RecursionError.
SUBJECT_MAX_DEPTH = 64


class SubjectError(Exception):
    """Plan- or mount-time subject failure with a stable reason code."""

    def __init__(self, message: str, *, reason: str) -> None:
        self.reason = reason
        super().__init__(message)


@dataclass(frozen=True)
class SubjectRoot:
    """One registered root a subject may be selected from.

    ``path`` is the resolved absolute host path; it is local-only state and
    never serialized into any evidence (spec §3.2.2). ``identity`` pins the
    registered directory's ``(st_dev, st_ino)`` at registration time (plan
    §3.1): every later open re-checks it, so replacing the directory at the
    same path (rename + recreate) is reported as an unavailable root instead
    of silently serving different content. ``None`` means the directory did
    not exist at registration (or the caller could not stat it) — such roots
    are unavailable until they exist.
    """

    alias: str
    path: Path
    identity: tuple[int, int] | None = None


def _stat_identity(path: Path) -> tuple[int, int] | None:
    """Directory identity of ``path``; None when missing or not a directory."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        return None
    return (info.st_dev, info.st_ino)


def pin_subject_root(root: SubjectRoot) -> SubjectRoot:
    """Record ``identity`` for an already-registered root when absent.

    Registration points that build a root from a bare path (``server.json``
    reads, the reserved ``project`` entry) pin through here so the same
    directory-identity check applies to every root.
    """
    if root.identity is not None:
        return root
    identity = _stat_identity(root.path)
    if identity is None:
        return root
    return SubjectRoot(root.alias, root.path, identity=identity)


def default_user_subject_roots(
    *, home: Path | str | None = None, include_missing: bool = False
) -> list[SubjectRoot]:
    """User-level default roots (R9): ``claude-user``/``agents-user``/``codex-user``.

    Only directories that currently exist are registered; missing ones are
    skipped with a DEBUG log line (no error). A root that is itself a symlink
    is resolved once here and the real path is fixed (R5). With
    ``include_missing`` the missing defaults are kept as-is so callers such as
    the Team Server listing can report them as ``available: false`` once the
    directory appears.

    A default that **exists but was refused** (it resolves to the filesystem
    root, is a file, or is a symlink to one) never re-enters any registration
    path — not even through ``include_missing``: re-adding it would hand the
    serve overlap check (and the server.json fallback) a root at ``/``
    (review round 6, finding 1). Such defaults are skipped with a warning.
    """
    home_path = Path.home() if home is None else Path(home)
    roots: list[SubjectRoot] = []
    for alias, relative in USER_ROOT_DEFAULTS:
        candidate = home_path / relative
        root = _register_root_path(alias, candidate)
        if root is not None:
            roots.append(root)
            continue
        if candidate.exists() or candidate.is_symlink():
            # Exists (possibly through a symlink) yet registration refused
            # it: unusable, not missing. Skip on every path.
            logger.warning(
                "default subject root '%s' exists but is not usable as a root; "
                "it is skipped (%s)", alias, relative,
            )
            continue
        if not include_missing:
            logger.debug("default subject root '%s' is missing (%s)", alias, relative)
            continue
        # Resolve existing (possibly symlinked) ancestors so the default
        # becomes available once created (review round 5).
        roots.append(SubjectRoot(alias, _resolve_deepest_existing(candidate)))
    return roots


def _register_root_path(alias: str, path: Path) -> SubjectRoot | None:
    """Resolve one root path at declaration time (R5); None when unusable.

    A symlinked root is accepted and resolved to its real path, which is then
    the fixed boundary, and the directory identity is recorded (plan §3.1).
    A path that exists but is not a directory — or resolves to the filesystem
    root, whatever symlink chain leads there (review round 3, finding 1) — is
    treated the same as a missing one (skipped by defaults, refused when
    explicit).
    """
    try:
        real = path.resolve(strict=True)
    except OSError:
        return None
    if real == Path(real.anchor):
        logger.debug("subject root '%s' resolves to the filesystem root; refused", alias)
        return None
    identity = _stat_identity(real)
    if identity is None:
        return None
    if real != path:
        logger.debug("subject root '%s' resolves to %s", alias, real)
    return SubjectRoot(alias, real, identity=identity)


def default_subject_roots(
    project_root: Path | str, *, home: Path | str | None = None
) -> list[SubjectRoot]:
    """Default roots: the reserved ``project`` alias plus existing user roots.

    ``project`` always comes first and refers to the project (Team Server:
    per-workspace) root. The three user-level defaults follow in fixed order
    whenever they exist (spec §3.2.2, R9).
    """
    project = Path(project_root)
    try:
        project_real = project.resolve(strict=True)
    except OSError:
        project_real = Path(os.path.abspath(project))
    return [
        pin_subject_root(SubjectRoot(RESERVED_ROOT_ALIAS, project_real)),
        *default_user_subject_roots(home=home),
    ]


def _refuse_filesystem_root(alias: str, path: Path) -> None:
    """Refuse the filesystem root before and after symlink resolution."""
    if path == Path(path.anchor):
        raise ValueError("the filesystem root cannot be a subject root")


def _resolve_deepest_existing(path: Path) -> Path:
    """Fix the real path of the deepest existing ancestor of a missing root.

    A missing explicit root keeps its tail verbatim, but everything that
    exists today is resolved through any symlinked ancestors: registering
    ``/tmp/new-skills`` on macOS (where ``/tmp`` → ``/private/tmp``) stores
    ``/private/tmp/new-skills``, so the root becomes available once the
    directory is created — ``open_dir_chain`` would otherwise refuse the
    symlinked ancestor forever (review round 5). The ancestor chain is fixed
    at registration, so R5's "no symlinks below the root" is not weakened:
    a later repointed ancestor cannot redirect the registration.
    """
    current = path
    tail: list[str] = []
    while current != current.parent:
        if current.exists():
            try:
                real = current.resolve(strict=True)
            except OSError:
                return path
            return real.joinpath(*reversed(tail)) if tail else real
        tail.append(current.name)
        current = current.parent
    # Even the filesystem root is missing/unusable: keep the path as-is.
    return path


def parse_subject_root_flag(raw: str, *, cwd: Path | str) -> SubjectRoot:
    """Parse one ``--subject-root ALIAS=PATH`` flag value.

    ``~`` is expanded and relative paths anchor at ``cwd`` like every other
    CLI path argument. Alias errors name only the alias; the filesystem root
    and non-directory paths are refused. A symlinked root is resolved and
    fixed now (R5); a missing directory is kept (it becomes ``available:
    false`` until created, and persisted by ``serve`` so it can appear
    later) with its existing ancestors resolved to their real paths, so a
    root created later under a symlinked ancestor (macOS ``/tmp``) works.
    """
    if not isinstance(raw, str) or "=" not in raw:
        raise ValueError("--subject-root must be ALIAS=PATH")
    alias, _, raw_path = raw.partition("=")
    if alias == RESERVED_ROOT_ALIAS:
        raise ValueError("'project' is a reserved subject root alias and cannot be redeclared")
    if not SUBJECT_ROOT_ALIAS_RE.fullmatch(alias):
        raise ValueError(
            f"invalid subject root alias '{alias}' (must match "
            "^[a-z][a-z0-9-]{0,31}$)"
        )
    if not raw_path.strip():
        raise ValueError("--subject-root PATH must not be empty")
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = Path(cwd) / path
    path = Path(os.path.abspath(path))
    _refuse_filesystem_root(alias, path)
    if path.exists() and not path.is_dir():
        raise ValueError(f"subject root '{alias}' exists but is not a directory")
    root = _register_root_path(alias, path)
    if root is not None:
        # Re-check after resolution: a symlink to "/" resolves to "/" and a
        # pre-resolution check alone would let it through (review finding 8).
        _refuse_filesystem_root(alias, root.path)
        return root
    # Registration returned None: either genuinely missing (kept below) or
    # refused because the resolved real path is the filesystem root — the
    # latter must stay a parameter error, not a kept "missing" root.
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        resolved = None
    if resolved is not None:
        _refuse_filesystem_root(alias, resolved)
    # Missing explicit root: kept per the contract, WARNING in the local log.
    # Symlinked existing ancestors are resolved now so the root works once
    # the directory is created (review round 5).
    logger.warning(
        "subject root '%s' does not exist yet (it becomes available once created)", alias
    )
    return SubjectRoot(alias, _resolve_deepest_existing(path))


def build_subject_roots(
    project_root: Path | str,
    flags: Sequence[str] | None,
    *,
    home: Path | str | None = None,
) -> list[SubjectRoot]:
    """Effective roots for CLI commands (R9): ``project`` plus either the
    existing user-level defaults (no flags) or exactly the flagged roots.

    Any duplicate alias (including an implicit redeclaration of ``project``)
    is refused; aliases resolving to the same directory or nested directories
    are allowed with a warning — the same skill then has different aliases and
    one digest.
    """
    project = Path(project_root)
    try:
        project_real = project.resolve(strict=True)
    except OSError:
        project_real = Path(os.path.abspath(project))
    roots = [pin_subject_root(SubjectRoot(RESERVED_ROOT_ALIAS, project_real))]
    seen = {RESERVED_ROOT_ALIAS}
    if not flags:
        roots.extend(default_user_subject_roots(home=home))
        return roots
    for raw in flags:
        root = parse_subject_root_flag(raw, cwd=Path.cwd())
        if root.alias in seen:
            raise ValueError(f"duplicate subject root alias '{root.alias}'")
        seen.add(root.alias)
        roots.append(root)
    if len(roots) - 1 > MAX_REGISTERED_ROOTS:
        # ``roots`` still starts with the reserved project entry; the cap
        # counts registered roots only (review round 4, finding 3).
        raise ValueError(
            f"too many subject roots (at most {MAX_REGISTERED_ROOTS} plus 'project')"
        )
    _warn_overlapping_roots(roots)
    return roots


def _warn_overlapping_roots(roots: Sequence[SubjectRoot]) -> None:
    """Warn when two aliases cover the same or nested directories."""
    for index, one in enumerate(roots):
        for other in roots[index + 1:]:
            if one.path == other.path or one.path.is_relative_to(other.path) or other.path.is_relative_to(one.path):
                logger.warning(
                    "subject roots '%s' and '%s' cover overlapping directories",
                    one.alias, other.alias,
                )


def subject_root_available(root: SubjectRoot) -> bool:
    """True when the registered root opens and keeps its registered identity."""
    try:
        fd = _open_root_dir(root)
    except SubjectError:
        return False
    os.close(fd)
    return True


def build_subject_redactor(
    configurations: Iterable[ConfigurationSpec] | None = None,
) -> Redactor:
    """Redactor over every secret source subject output can touch.

    Secrets reach subject metadata two ways: ``MICRO_EVAL_SECRET_*`` values
    in the process environment (the classic source) and values declared
    inline in a configuration's ``agent.env`` — the adapter redacts the
    latter for stdout/stderr, and subject evidence must apply the same rule
    (review round 5, finding 1). When the same secret name carries different
    values in the two sources (or across configurations), *every* value is
    registered under internal ``#N`` keys so none escapes redaction (review
    round 6, finding 1); all of them render as ``[REDACTED:<name>]``.
    """
    redactor = Redactor.from_env()
    for configuration in configurations or ():
        for key, value in configuration.agent.env.items():
            if key.startswith(Redactor.SECRET_ENV_PREFIX):
                redactor.register(key, value)
    return redactor


@dataclass(frozen=True)
class _ScannedSubject:
    """Raw scan output shared by plan-time and mount-time paths."""

    kind: SubjectKind
    root_alias: str
    relative_path: str
    name: str
    version: str | None
    digest: str
    file_count: int
    total_bytes: int
    mount_name: str
    warnings: tuple[str, ...]
    host_path: Path = field(repr=False)
    files: dict[str, bytes] = field(default_factory=dict, repr=False)
    executable: frozenset[str] = field(default_factory=frozenset, repr=False)
    # Body of a single-file subject (prompt / instructions); empty for skills.
    content: bytes = field(default=b"", repr=False)


@dataclass(frozen=True)
class ResolvedSubject:
    """Validated subject with its content digest (plan-time view).

    ``host_path`` is local-only and must never be serialized; ``evidence()``
    copies fields explicitly so it cannot leak into evidence by accident.
    """

    kind: SubjectKind
    root_alias: str
    relative_path: str
    name: str
    version: str | None
    digest: str
    file_count: int
    total_bytes: int
    mount_name: str
    warnings: tuple[str, ...] = ()
    host_path: Path = field(repr=False, default=Path())

    def evidence(self) -> SubjectEvidence:
        """Explicit field copy; ``host_path`` is deliberately omitted."""
        return SubjectEvidence(
            kind=self.kind.value,
            root_alias=self.root_alias,
            relative_path=self.relative_path,
            name=self.name[:NAME_LIMIT],
            version=None if self.version is None else self.version[:VERSION_LIMIT],
            digest=self.digest,
            file_count=self.file_count,
            total_bytes=self.total_bytes,
        )


def _fail(message: str, reason: str) -> SubjectError:
    return SubjectError(message, reason=reason)


def _find_root(spec: SubjectSpec, roots: Sequence[SubjectRoot]) -> SubjectRoot:
    for root in roots:
        if root.alias == spec.root:
            return root
    aliases = ", ".join(sorted(root.alias for root in roots)) or "none registered"
    raise _fail(
        f"subject root '{spec.root}' is not declared (declared: {aliases})",
        "subject_root_unknown",
    )


def _open_root_dir(root: SubjectRoot) -> int:
    """Open the registered root through an ``O_NOFOLLOW`` openat chain.

    The registered root is the resolved real path (R5): registration fixes
    the boundary. The chain (shared with the host write path via
    :func:`remote_files.open_dir_chain`) requires the final component *and
    every ancestor directory* to be real directories at open time — an
    ancestor swapped for a symlink during the scan (and restored afterwards)
    cannot redirect the fd the scan reads from.

    On top of the chain, the opened directory's ``(st_dev, st_ino)`` is
    compared with the identity recorded at registration (plan §3.1): a root
    directory that was renamed away and replaced by another plain directory
    at the same path is reported as unavailable instead of serving the new
    content under the old registration.
    """
    try:
        fd = open_dir_chain(root.path)
    except WorkspaceProviderError as exc:
        raise _fail(
            f"subject root '{root.alias}' cannot be opened (the "
            "registered path and every component above it must be "
            "real directories, not symlinks)",
            "subject_root_unavailable",
        ) from exc
    try:
        info = os.fstat(fd)
    except OSError as exc:
        os.close(fd)
        raise _fail(
            f"subject root '{root.alias}' is not available",
            "subject_root_unavailable",
        ) from exc
    if root.identity is not None and (info.st_dev, info.st_ino) != root.identity:
        os.close(fd)
        raise _fail(
            f"subject root '{root.alias}' is not available "
            "(the registered directory was replaced)",
            "subject_root_unavailable",
        )
    return fd


def _open_dir_below(fd: int, part: str, reference: str) -> int:
    try:
        return os.open(part, _DIR_FLAGS, dir_fd=fd)
    except FileNotFoundError as exc:
        raise _fail(f"subject {reference} not found", "subject_not_found") from exc
    except OSError as exc:
        if exc.errno == errno.ENOTDIR:
            # ENOTDIR covers both a plain-file component and (on some
            # platforms, e.g. macOS with O_DIRECTORY) a symlink component;
            # distinguish with an lstat anchored at the parent fd.
            try:
                info = os.stat(part, dir_fd=fd, follow_symlinks=False)
            except OSError:
                raise _fail(
                    f"subject {reference} not found", "subject_not_found",
                ) from exc
            if stat.S_ISLNK(info.st_mode):
                raise _fail(
                    f"subject {reference} must not pass through a symlink",
                    "subject_symlink",
                ) from exc
            # A path component that exists but is a plain file: the subject
            # directory does not exist on this path (plan §3.2.3: not-a-
            # directory is subject_not_found, not a symlink rejection).
            raise _fail(
                f"subject {reference} not found (a path component is not a directory)",
                "subject_not_found",
            ) from exc
        # ELOOP and friends: some component below the root is a symlink.
        raise _fail(
            f"subject {reference} must not pass through a symlink",
            "subject_symlink",
        ) from exc


def _scan_subject(spec: SubjectSpec, roots: Sequence[SubjectRoot], byte_limit: int) -> _ScannedSubject:
    """Shared validation + bounded read for plan and mount time.

    Raises :class:`SubjectError` for every rejection with a stable reason;
    messages reference only ``alias:relative_path``.
    """
    if spec.kind in FILE_SUBJECT_KINDS:
        return _scan_file_subject(spec, roots, byte_limit)
    root = _find_root(spec, roots)
    reference = spec.display()
    mount_name = PurePosixPath(spec.path).name
    if not MOUNT_NAME_RE.fullmatch(mount_name):
        raise _fail(
            f"subject {reference}: directory name must match {MOUNT_NAME_RE.pattern}",
            "subject_name_invalid",
        )

    root_fd = _open_root_dir(root)
    try:
        fd = root_fd
        opened: list[int] = []
        try:
            for part in PurePosixPath(spec.path).parts:
                nxt = _open_dir_below(fd, part, reference)
                opened.append(nxt)
                fd = nxt
            skill_fd = fd
            files, executable, total_bytes = _collect_files(skill_fd, byte_limit, reference, mount_name)
            _verify_inside_root(root, spec)
        finally:
            for opened_fd in reversed(opened):
                os.close(opened_fd)
    finally:
        os.close(root_fd)

    digest = _content_digest(files)
    frontmatter = _frontmatter_metadata(files.get(SKILL_MD_NAME))
    name, version, warnings = _apply_frontmatter(
        mount_name, spec.version, frontmatter
    )

    return _ScannedSubject(
        kind=spec.kind,
        root_alias=root.alias,
        relative_path=spec.path,
        name=name,
        version=version,
        digest=digest,
        file_count=len(files),
        total_bytes=total_bytes,
        mount_name=mount_name,
        warnings=warnings,
        host_path=root.path / spec.path,
        files=files,
        executable=executable,
    )


def _scan_file_subject(
    spec: SubjectSpec, roots: Sequence[SubjectRoot], byte_limit: int
) -> _ScannedSubject:
    """Validation + bounded read of a ``prompt`` / ``instructions`` subject.

    Reuses the skill resolver's root, path and symlink rules (same
    ``O_NOFOLLOW`` openat chain from the registered root); only the last
    component differs: it must be a regular, single-link, UTF-8 file no larger
    than ``byte_limit``. Messages carry ``alias:relative_path`` only and never
    file content.
    """
    root = _find_root(spec, roots)
    reference = spec.display()
    parts = PurePosixPath(spec.path).parts
    file_name = parts[-1]
    root_fd = _open_root_dir(root)
    try:
        fd = root_fd
        opened: list[int] = []
        try:
            for part in parts[:-1]:
                nxt = _open_dir_below(fd, part, reference)
                opened.append(nxt)
                fd = nxt
            try:
                info = os.stat(file_name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError as exc:
                raise _fail(f"subject {reference} not found", "subject_not_found") from exc
            except OSError as exc:
                raise _fail(
                    f"subject {reference} cannot be inspected", "subject_unsafe_entry",
                ) from exc
            if stat.S_ISLNK(info.st_mode):
                raise _fail(
                    f"subject {reference} must not pass through a symlink", "subject_symlink",
                )
            if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise _fail(
                    f"subject {reference} must be a single regular file "
                    f"(kind '{spec.kind.value}')",
                    "subject_not_regular_file",
                )
            if info.st_size > byte_limit:
                raise _fail(f"subject {reference} exceeds the byte limit", "subject_too_large")
            data = _read_file_beneath(fd, file_name, byte_limit)
            if len(data) > byte_limit:
                raise _fail(f"subject {reference} exceeds the byte limit", "subject_too_large")
            _verify_inside_root(root, spec)
        finally:
            for opened_fd in reversed(opened):
                os.close(opened_fd)
    finally:
        os.close(root_fd)
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _fail(f"subject {reference} is not valid UTF-8 text", "subject_not_utf8") from exc

    # Name is the file stem; there is no frontmatter, so the version is the
    # declared one (when it has a safe shape) or None. Unsafe values fall
    # back with a generic warning, never echoed.
    warnings: list[str] = []
    stem = PurePosixPath(file_name).stem or file_name
    name = stem if _safe_metadata_value(stem, limit=NAME_LIMIT) else spec.kind.value
    version = spec.version
    if version is not None and not _safe_metadata_value(version, limit=VERSION_LIMIT):
        version = None
        warnings.append("declared subject version is not a safe metadata value; it is ignored")
    return _ScannedSubject(
        kind=spec.kind,
        root_alias=root.alias,
        relative_path=spec.path,
        name=name,
        version=version,
        digest=_file_digest(spec.kind, data),
        file_count=1,
        total_bytes=len(data),
        mount_name=name,
        warnings=tuple(warnings),
        host_path=root.path / spec.path,
        content=data,
    )


def _file_digest(kind: SubjectKind, data: bytes) -> str:
    """Content digest of a single-file subject (spec §5.1 / GRO-1291).

    The kind is part of the input: identical bytes mounted as a prompt and as
    instructions are different experimental variables and must not digest
    equal. File name, root alias and host path are excluded, as for skills.
    """
    hasher = hashlib.sha256(FILE_DIGEST_VERSION.encode("utf-8") + b"\0")
    hasher.update(kind.value.encode("ascii"))
    hasher.update(b"\0")
    hasher.update(str(len(data)).encode("ascii"))
    hasher.update(b"\0")
    hasher.update(data)
    return hasher.hexdigest()


def _verify_inside_root(root: SubjectRoot, spec: SubjectSpec) -> None:
    """Belt-and-braces post-walk comparison on the fully resolved path.

    The comparison anchor is the registered root path itself, never a
    re-resolved one: a root swapped for an outside symlink after registration
    must surface as an escape, not normalize itself into the boundary.
    """
    try:
        resolved = (root.path / spec.path).resolve(strict=True)
    except OSError as exc:
        raise _fail(f"subject {spec.display()} not found", "subject_not_found") from exc
    if not resolved.is_relative_to(root.path):
        raise _fail(
            f"subject {spec.display()} resolves outside the '{root.alias}' root",
            "subject_outside_root",
        )


def _collect_files(
    skill_fd: int, byte_limit: int, reference: str, mount_name: str
) -> tuple[dict[str, bytes], frozenset[str], int]:
    """Enumerate and read every file below the skill directory.

    Enumeration and reads share one entry/byte budget. Symlinks, hard-linked
    or special entries anywhere below the subject, and names the remote
    transfer would silently skip (``CONTROL_NAMES``), are rejected so the
    digest covers exactly the files that will be mounted (R8). Each file's
    mount destination is checked against the destination transfer rules
    (``safe_relative``) here, at plan time, so no scanned file can pass the
    plan and fail only at mount time.
    """
    files: dict[str, bytes] = {}
    executable: set[str] = set()
    total = 0
    entry_count = 0

    def walk(fd: int, prefix: str, depth: int) -> None:
        nonlocal entry_count, total
        if depth > SUBJECT_MAX_DEPTH:
            raise _fail(
                f"subject {reference} exceeds the maximum directory depth "
                f"({SUBJECT_MAX_DEPTH})",
                "subject_too_deep",
            )
        # Bound the collection before sorting: the entry-limit check runs
        # while streaming scandir, so a huge directory is rejected after
        # ENTRY_LIMIT names instead of being fully materialised and sorted.
        with os.scandir(fd) as entries:
            listed: list[tuple[str, os.stat_result]] = []
            for entry in entries:
                entry_count += 1
                if entry_count > ENTRY_LIMIT:
                    raise _fail(
                        f"subject {reference} exceeds the remote entry limit",
                        "subject_too_large",
                    )
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    raise _fail(
                        f"subject {reference}: an entry cannot be inspected",
                        "subject_unsafe_entry",
                    ) from exc
                listed.append((entry.name, info))
        for name, info in sorted(listed, key=lambda item: item[0]):
            relative = f"{prefix}{name}"
            if name in CONTROL_NAMES:
                raise _fail(
                    f"subject {reference} contains a protected entry '{name}' "
                    "(it would be skipped by remote transfer)",
                    "subject_control_entry",
                )
            # The mount destination must satisfy the same transfer rules the
            # write path enforces; names that only fail later (backslash,
            # over-long destination path, non-UTF-8 bytes) are rejected here
            # at plan time. The offending name is never echoed: it may hold
            # a secret.
            try:
                safe_relative(str(MOUNT_BASE / mount_name / relative))
            except (WorkspaceProviderError, UnicodeError) as exc:
                raise _fail(
                    f"subject {reference} contains an entry whose mount "
                    "destination is not transferable (unsafe name or path too long)",
                    "subject_unsafe_entry",
                ) from exc
            if stat.S_ISLNK(info.st_mode):
                raise _fail(
                    f"subject {reference} contains a symlink entry",
                    "subject_symlink",
                )
            if stat.S_ISDIR(info.st_mode):
                child = _open_dir_below(fd, name, "entry")
                try:
                    walk(child, f"{relative}/", depth + 1)
                finally:
                    os.close(child)
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise _fail(
                    f"subject {reference} contains a hard-linked or special entry",
                    "subject_unsafe_entry",
                )
            if info.st_size > byte_limit - total:
                raise _fail(
                    f"subject {reference} exceeds the byte limit", "subject_too_large",
                )
            data = _read_file_beneath(fd, name, byte_limit - total)
            if len(data) > byte_limit - total:
                raise _fail(
                    f"subject {reference} exceeds the byte limit", "subject_too_large",
                )
            files[relative] = data
            total += len(data)
            if info.st_mode & stat.S_IXUSR:
                executable.add(relative)

    try:
        walk(skill_fd, "", 0)
    except SubjectError as exc:
        # The bytes read before the failure still count for cumulative
        # listing budgets (review round 3, finding 3): a string of almost-
        # oversized candidates must not be able to read past the cap.
        exc.bytes_read = total  # type: ignore[attr-defined]
        raise
    if SKILL_MD_NAME not in files:
        failure = _fail(
            f"subject {reference} is missing a regular '{SKILL_MD_NAME}' at its top level",
            "subject_skill_md_missing",
        )
        failure.bytes_read = total  # type: ignore[attr-defined]
        raise failure
    return files, frozenset(executable), total


def _read_file_beneath(dir_fd: int, name: str, remaining: int) -> bytes:
    """Bounded read anchored at the parent directory fd, O_NOFOLLOW."""
    # The file name is never echoed in errors: it may equal a declared
    # secret value (review round 3, finding 2).
    try:
        fd = os.open(name, _FILE_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        raise _fail(
            "subject file entry must be a plain file", "subject_unsafe_entry",
        ) from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise _fail(
                "subject file entry must be a plain file", "subject_unsafe_entry",
            )
        if info.st_size > remaining:
            raise _fail("subject exceeds the byte limit", "subject_too_large")
        # The digest uses what was actually read, never the enumerated size.
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(remaining + 1)
    finally:
        os.close(fd)
    return data


def _content_digest(files: dict[str, bytes]) -> str:
    """Content digest over relative POSIX paths and file bytes (spec §5.1).

    Deliberately excludes modes, mtimes, the root alias, and any host path:
    the same subject referenced from different roots digests identically.
    """
    hasher = hashlib.sha256(SUBJECT_DIGEST_VERSION.encode("utf-8") + b"\0")
    for relative in sorted(files, key=lambda path: path.encode("utf-8")):
        data = files[relative]
        hasher.update(relative.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(str(len(data)).encode("ascii"))
        hasher.update(b"\0")
        hasher.update(data)
    return hasher.hexdigest()


def _frontmatter_metadata(skill_md: bytes | None) -> dict[str, Any] | None:
    """Parse the SKILL.md frontmatter block, or return None when unreadable.

    Only ``yaml.BaseLoader`` is used: every scalar stays a string (``1.10``
    is "1.10", not 1.1) and no Python object tags can be constructed.
    """
    if skill_md is None:
        return None
    content = skill_md
    if content.startswith(b"\xef\xbb\xbf"):
        content = content[3:]
    if not (content.startswith(b"---\n") or content.startswith(b"---\r\n")):
        return None
    window = content[:FRONTMATTER_LIMIT]
    lines = window.split(b"\n")
    block: list[bytes] = []
    for line in lines[1:]:
        if line.rstrip(b"\r") == b"---":
            try:
                loaded = yaml.load(b"\n".join(block).decode("utf-8"), Loader=yaml.BaseLoader)
            except (yaml.YAMLError, UnicodeDecodeError):
                return None
            return loaded if isinstance(loaded, dict) else None
        block.append(line)
    return None


def _safe_metadata_value(value: str, *, limit: int) -> bool:
    """Shape check for evidence-bound frontmatter metadata (name/version).

    No subject evidence may carry an absolute host path or any path-like,
    control-character, or oversized value (spec §6/§3.2.3). Metadata that
    fails this shape falls back with a warning rather than rejecting the
    skill (G14); the offending value is never echoed.
    """
    if not value or not value.strip():
        return False
    if len(value) > limit:
        return False
    if value.startswith(("/", "~")) or "/" in value or "\\" in value:
        return False
    return not any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)


def _apply_frontmatter(
    mount_name: str, declared_version: str | None, frontmatter: dict[str, Any] | None
) -> tuple[str, str | None, tuple[str, ...]]:
    """Derive name/version with fallbacks; metadata issues are warnings.

    Unsafe metadata shapes (e.g. a frontmatter ``name`` holding an absolute
    host path) fall back to the directory name / declared version with a
    generic warning, so evidence stays free of host paths (review round 3,
    finding 5). The declared version is shape-checked with the same rule:
    an unsafe declared value falls back to ``None`` (review round 4,
    finding 1). Offending values are never echoed.
    """
    warnings: list[str] = []
    version = declared_version
    if declared_version is not None and not _safe_metadata_value(
        declared_version, limit=VERSION_LIMIT
    ):
        version = None
        warnings.append(
            "declared subject version is not a safe metadata value; it is ignored"
        )
    if frontmatter is None:
        warnings.append(f"{SKILL_MD_NAME} has no readable frontmatter")
        return mount_name, version, tuple(warnings)
    raw_name = frontmatter.get("name")
    name = mount_name
    if isinstance(raw_name, str) and raw_name:
        if _safe_metadata_value(raw_name, limit=NAME_LIMIT):
            name = raw_name
            if name != mount_name:
                warnings.append(
                    f"{SKILL_MD_NAME} name differs from the directory name; "
                    f"the mount directory name '{mount_name}' is used"
                )
        else:
            warnings.append(
                f"{SKILL_MD_NAME} name is not a safe metadata value; "
                "the mount directory name is used"
            )
    raw_version = frontmatter.get("version")
    if isinstance(raw_version, str) and raw_version:
        if _safe_metadata_value(raw_version, limit=VERSION_LIMIT):
            version = raw_version
            if declared_version is not None and declared_version != raw_version:
                warnings.append(
                    f"declared version differs from the {SKILL_MD_NAME} version; {SKILL_MD_NAME} wins"
                )
        else:
            # Keep the pre-computed fallback (declared value, or None when
            # the declared value itself failed the shape check above).
            warnings.append(
                f"{SKILL_MD_NAME} version is not a safe metadata value; "
                "the declared version is used when it is safe"
            )
    return name, version, tuple(warnings)


def resolve_subject(
    spec: SubjectSpec,
    roots: Sequence[SubjectRoot],
    *,
    byte_limit: int = TRANSFER_LIMIT,
    redactor: Redactor | None = None,
) -> ResolvedSubject:
    """Validate a declared subject and compute its content digest.

    ``redactor`` should cover both secret sources (see
    :func:`build_subject_redactor`); the default covers the process
    environment only, which is correct for callers without configurations.
    """
    redactor = redactor or build_subject_redactor()
    scanned = _scan_subject(spec, roots, byte_limit)
    name, version, warnings = _redact_metadata(scanned, redactor)
    return ResolvedSubject(
        kind=scanned.kind,
        root_alias=scanned.root_alias,
        # Evidence-bound copy: a declared secret used as (part of) the
        # declared path must not survive into snapshot evidence; the raw
        # declaration stays available for rejection at the plan boundary.
        relative_path=redactor.redact(scanned.relative_path),
        name=name,
        version=version,
        digest=scanned.digest,
        file_count=scanned.file_count,
        total_bytes=scanned.total_bytes,
        mount_name=scanned.mount_name,
        warnings=warnings,
        host_path=scanned.host_path,
    )


def _redact_metadata(
    scanned: _ScannedSubject, redactor: Redactor
) -> tuple[str, str | None, tuple[str, ...]]:
    """Pass name/version and warnings through the shared Redactor.

    SKILL.md content never enters evidence; a secret pasted into the
    frontmatter must not come back through the evidence fields. The
    redactor must cover both secret sources (environment and agent.env).
    """
    name = redactor.redact(scanned.name)
    version = None if scanned.version is None else redactor.redact(scanned.version)
    warnings = tuple(redactor.redact(warning) for warning in scanned.warnings)
    return name, version, warnings


def harness_mount_warning(
    configuration: ConfigurationSpec, *, redactor: Redactor | None = None
) -> str | None:
    """I9.1 transitional warning for a subject column whose agent is not claude.

    Purely string-based (R3/R24): basename of ``agent.command[0]`` plus the
    echo-harness env marker. The *full* command is redacted before the
    basename is taken (a secret equal to the whole path would otherwise
    survive as its last segment, review round 5 finding 2), the basename is
    echoed only when it matches the safe-id shape used for mount names (an
    already-redacted placeholder is kept as-is), and the finished warning is
    redacted once more — a declared secret used as the command (whatever its
    shape) surfaces as its placeholder, never the raw value.
    """
    spec = configuration.subject
    if spec is None:
        return None
    if is_derived(configuration.harness):
        # A catalog harness declares the kinds it supports (checked at plan
        # time); the mount rule is the harness's own, so no guess is needed.
        return None
    # The warning describes the Claude Code layout: it applies only to a skill
    # mounted at ``.claude/skills`` (the implicit rule or its explicit form).
    # Another declared target is the user's own statement.
    rule = mount_rule_for(configuration.harness, configuration.mount)
    if spec.kind != SubjectKind.skill or rule.skill_base != MOUNT_BASE:
        return None
    if redactor is None:
        redactor = build_subject_redactor([configuration])
    command = configuration.agent.command
    redacted_first = redactor.redact(command[0]) if command else ""
    basename = PurePosixPath(redacted_first).name
    if basename == "claude":
        return None
    if configuration.agent.env.get(ECHO_HARNESS_ENV_KEY) == ECHO_HARNESS_ENV_VALUE:
        return None
    mount_name = PurePosixPath(spec.path).name
    if "[REDACTED" in basename or (
        basename and MOUNT_NAME_RE.fullmatch(basename) and len(basename) <= 128
    ):
        shown = basename
    else:
        shown = "<command>"
    return redactor.redact(
        f"[configuration={configuration.id}] subject is mounted at "
        f".claude/skills/{mount_name}/ (Claude Code rule); agent.command[0] "
        f"'{shown}' is not claude, so the agent may not read it"
    )


def _check_custom_mount_rule(configuration: ConfigurationSpec) -> None:
    """A custom column must declare a mount rule for its subject kind.

    An argv-style column (no ``harness``, no ``mount``) keeps the implicit
    ``.claude/skills`` skill rule and nothing else. Fixed messages, no echo.
    """
    spec = configuration.subject
    if spec is None or is_derived(configuration.harness):
        return
    kind = spec.kind.value
    if configuration.mount is None and configuration.harness is None:
        if spec.kind != SubjectKind.skill:
            raise SubjectError(
                f"configuration {configuration.id}: subject kind '{kind}' is not supported "
                "on a custom column; only 'skill' is supported there",
                reason="subject_kind_unsupported",
            )
        return
    if configuration.mount is None or not configuration.mount.has_rule(kind):
        raise SubjectError(
            f"configuration {configuration.id}: subject kind '{kind}' needs a mount rule; "
            f"declare mount.{kind} on this custom column",
            reason="subject_kind_unsupported",
        )


def resolve_plan_subjects(
    configurations: Sequence[ConfigurationSpec],
    roots: Sequence[SubjectRoot],
    *,
    byte_limit: int = TRANSFER_LIMIT,
) -> tuple[dict[str, SubjectEvidence | None], list[str]]:
    """Per-configuration subject evidence plus ``[configuration=<id>]`` warnings.

    Raises :class:`SubjectError` on the first invalid subject so the plan
    fails before any cell runs.
    """
    subjects: dict[str, SubjectEvidence | None] = {}
    warnings: list[str] = []
    # One redactor over every configuration: agent.env secrets from any
    # column are secret values for all subject output (review round 5).
    redactor = build_subject_redactor(configurations)
    for configuration in configurations:
        if configuration.subject is None:
            subjects[configuration.id] = None
            continue
        _check_custom_mount_rule(configuration)
        try:
            resolved = resolve_subject(
                configuration.subject, roots, byte_limit=byte_limit, redactor=redactor
            )
        except SubjectError as exc:
            # Unified shape (spec §3.2.3): configuration <id>: subject
            # <alias>:<relative_path>: <reason> — alias and relative path only.
            raise SubjectError(
                f"configuration {configuration.id}: {exc}", reason=exc.reason
            ) from exc
        subjects[configuration.id] = resolved.evidence()
        warnings.extend(f"[configuration={configuration.id}] {warning}" for warning in resolved.warnings)
        harness_warning = harness_mount_warning(configuration, redactor=redactor)
        if harness_warning is not None:
            warnings.append(harness_warning)
    return subjects, warnings


def _refuse_protected_target(rule: MountRule, scanned: _ScannedSubject, reference: str) -> None:
    """Write-time guard: a custom target never passes through an engine-owned name.

    Config validation already rejects these, in any letter case. This repeats
    the check on the rule itself (defence in depth, e.g. a plan built in
    code) because a case-insensitive file system maps ``.GIT`` onto the real
    ``.git``. The Codex rule is exempt: its protected prefix is a code constant.
    """
    if rule.protected_prefix is not None:
        return
    target = {
        SubjectKind.skill: rule.skill_base,
        SubjectKind.instructions: rule.instructions_target,
    }.get(scanned.kind)
    if target is not None and any(part.lower() in CONTROL_NAMES for part in target.parts):
        raise _fail(
            f"subject {reference}: mount target uses a protected directory name",
            "subject_mount_target_unsafe",
        )


async def mount_subject(
    spec: SubjectSpec,
    roots: Sequence[SubjectRoot],
    context: ExecutionContext,
    *,
    byte_limit: int = TRANSFER_LIMIT,
    redactor: Redactor | None = None,
    harness: str | None = None,
    mount: MountSpec | None = None,
) -> SubjectMount:
    """Copy a subject into the cell workspace before the agent starts.

    Repeats the plan-time validation against the current host state, then
    writes the already-read bytes through the bounded context file API so
    local and provider cells share one path. The mount never overwrites an
    existing entry; any failure leaves the agent unstarted.
    """
    scanned = await _owned_io(_scan_subject, spec, roots, byte_limit)
    reference = f"{scanned.root_alias}:{scanned.relative_path}"
    redactor = redactor or build_subject_redactor()
    rule = mount_rule_for(harness, mount)
    if context.is_remote and not rule.remote:
        raise _fail(
            f"subject {reference}: the harness of this column cannot mount subjects "
            "on remote providers",
            "subject_kind_unsupported",
        )
    has_rule = {
        SubjectKind.skill: rule.skill_base is not None,
        SubjectKind.instructions: rule.instructions_target is not None,
        SubjectKind.prompt: rule.prompt,
    }[scanned.kind]
    if not has_rule:
        # Defence in depth behind the plan-time check.
        raise _fail(
            f"subject {reference}: "
            + (
                f"this column declares no mount rule for kind '{scanned.kind.value}'"
                if not is_derived(harness)
                else f"kind '{scanned.kind.value}' is not supported by this column's harness"
            ),
            "subject_kind_unsupported",
        )
    _refuse_protected_target(rule, scanned, reference)
    if scanned.kind in FILE_SUBJECT_KINDS:
        if context.is_remote:
            raise _fail(
                f"subject {reference}: kind '{scanned.kind.value}' is not supported "
                "on remote providers",
                "subject_kind_unsupported",
            )
        if scanned.kind == SubjectKind.prompt:
            return await _mount_prompt(scanned, reference, context, redactor)
        return await _mount_instructions(scanned, reference, context, redactor, byte_limit, rule)
    assert rule.skill_base is not None
    mount_path = rule.skill_base / scanned.mount_name
    # Only a harness with a protected target prefix passes the exemption on.
    prefix_kwargs = (
        {} if rule.protected_prefix is None else {"allow_prefix": rule.protected_prefix}
    )
    try:
        if await context.workspace_entry_exists(mount_path):
            raise _existing_target(reference, mount_path)
        await context.create_workspace_directory(
            mount_path, exclusive=True, **prefix_kwargs,
        )
        # Mark the mount path before the first file write: a mid-mount failure
        # must never leak the partially written skill into the agent diff.
        # Only set it once the directory is ours — a pre-existing entry is
        # not engine input and stays visible in the diff.
        context.handle.metadata["subject_mount_path"] = str(mount_path)
        for relative in sorted(scanned.files, key=lambda path: path.encode("utf-8")):
            mode = 0o700 if relative in scanned.executable else 0o600
            await context.write_workspace_file(
                mount_path / relative, scanned.files[relative], mode=mode, **prefix_kwargs,
            )
    except WorkspaceEntryExistsError as exc:
        raise _existing_target(reference, mount_path) from exc
    except WorkspaceProviderError as exc:
        raise _fail(
            f"subject {reference}: mount target {str(mount_path)!r} is unsafe "
            "(a parent entry is not a real directory)",
            "subject_mount_target_unsafe",
        ) from exc
    return _mount_record(scanned, redactor, str(mount_path))


def _mount_record(
    scanned: _ScannedSubject, redactor: Redactor, mount_path: str,
    *, replaced: bool | None = None, replaced_sha256: str | None = None,
) -> SubjectMount:
    """Evidence copy of a finished mount; strings pass through the redactor."""
    name, version, _ = _redact_metadata(scanned, redactor)
    return SubjectMount(
        kind=scanned.kind.value,
        root_alias=scanned.root_alias,
        relative_path=redactor.redact(scanned.relative_path),
        name=name[:NAME_LIMIT],
        version=None if version is None else version[:VERSION_LIMIT],
        digest=scanned.digest,
        file_count=scanned.file_count,
        total_bytes=scanned.total_bytes,
        # Evidence copy only; the operational mount path is untouched.
        mount_path=redactor.redact(mount_path),
        replaced=replaced,
        replaced_sha256=replaced_sha256,
    )


async def _mount_prompt(
    scanned: _ScannedSubject, reference: str, context: ExecutionContext, redactor: Redactor
) -> SubjectMount:
    """Stage a ``prompt`` subject in the cell's private output staging area.

    The body never enters the workspace (so not the agent diff); the staged
    path reaches the harness as the ``{subject_file}`` argv placeholder. The
    caller must have prepared the output staging before mounting.
    """
    try:
        await context.stage_subject_file(scanned.content)
    except WorkspaceProviderError as exc:
        raise _fail(
            f"subject {reference}: the prompt file cannot be staged",
            "subject_mount_target_unsafe",
        ) from exc
    return _mount_record(scanned, redactor, PROMPT_MOUNT_LABEL)


async def _mount_instructions(
    scanned: _ScannedSubject, reference: str, context: ExecutionContext,
    redactor: Redactor, byte_limit: int, rule: MountRule = _CLAUDE_RULE,
) -> SubjectMount:
    """Write an ``instructions`` subject to the harness's instruction file.

    ``CLAUDE.md`` for Claude Code, ``AGENTS.md`` for Codex CLI.

    Replacing an existing regular file is the one exception to "target exists
    -> cell error": the column measures the file in place of the repository's
    own. A symlink or special target, or a parent that is not a real
    directory, is refused and never followed. Only the digest of the replaced
    content is recorded.
    """
    target = rule.instructions_target
    assert target is not None
    try:
        replaced, replaced_sha256 = await context.replace_workspace_file(
            target, scanned.content, byte_limit=byte_limit,
        )
    except WorkspaceProviderError as exc:
        raise _fail(
            f"subject {reference}: mount target {str(target)!r} is unsafe "
            "(a symlink, a non-regular, linked or oversized file, or a parent entry "
            "that is not a real directory)",
            "subject_mount_target_unsafe",
        ) from exc
    # The mounted content is the diff baseline: the replacement is engine
    # input, later agent edits are changes (spec §3.2.4).
    context.handle.subject_baseline = (str(target), scanned.content)
    return _mount_record(
        scanned, redactor, str(target),
        replaced=replaced, replaced_sha256=replaced_sha256,
    )


def _existing_target(reference: str, mount_path: PurePosixPath) -> SubjectError:
    return SubjectError(
        f"subject {reference}: the cell workspace already contains "
        f"{str(mount_path)!r}; it is not overwritten (a tracked skill with the "
        "same name would otherwise be visible to every column)",
        reason="subject_mount_target_exists",
    )


# ---------------------------------------------------------------------------
# Discovery, listing, and by-id lookup (GRO-1063, spec §3.2.2)
# ---------------------------------------------------------------------------


class SubjectEntry(BaseModel):
    """One selectable subject in a listing (R10): exactly six fields."""

    model_config = {"extra": "forbid"}

    id: str
    alias: str
    relative_path: str
    name: str
    version: str | None
    digest: str


class SubjectRootStatus(BaseModel):
    """Per-root listing status; a missing root is listed but not selectable."""

    model_config = {"extra": "forbid"}

    alias: str
    available: bool
    subject_count: int
    truncated: bool


class SubjectSkip(BaseModel):
    """A root-relative entry that is visible but not selectable (R30).

    ``relative_path`` is the entry's own location inside the root — never a
    symlink target, a root path, or any other absolute path. Names that the
    response schema cannot carry (backslash, control characters, non-UTF-8
    bytes) are replaced by a fixed placeholder so one hostile directory name
    cannot invalidate the whole listing, and names matched by a declared
    secret are redacted with reason ``redacted`` (review round 3).
    """

    model_config = {"extra": "forbid"}

    alias: str
    relative_path: str
    reason: Literal[
        "symlink", "reserved_name", "too_large", "too_many_entries",
        "invalid_skill_md", "unreadable", "redacted",
    ]


class SubjectListing(BaseModel):
    """Full listing response (R30): subjects, skips, and per-root status."""

    model_config = {"extra": "forbid"}

    schema_version: str = "1.0"
    roots: list[SubjectRootStatus]
    subjects: list[SubjectEntry]
    skipped: list[SubjectSkip]
    skipped_truncated: bool
    truncated: bool


class SubjectLookupError(Exception):
    """By-id lookup failure with a stable reason (R23)."""

    def __init__(self, message: str, *, reason: str) -> None:
        self.reason = reason
        super().__init__(message)


# SubjectError reasons mapped onto the SubjectSkip reason vocabulary so the
# listing and the by-id lookup report identical causes for identical trees.
_SKIP_REASON_BY_SUBJECT_REASON: dict[str, str] = {
    "subject_symlink": "symlink",
    "subject_control_entry": "reserved_name",
    "subject_too_large": "too_large",
    "subject_too_deep": "too_large",
    "subject_unsafe_entry": "unreadable",
    "subject_skill_md_missing": "invalid_skill_md",
    "subject_name_invalid": "invalid_skill_md",
}


# Placeholder for skip paths whose raw name cannot be represented in the
# response schema (backslash, control characters, non-UTF-8 bytes, ...). One
# hostile directory name must not invalidate the whole listing (review round
# 3, finding 4); the reason field still explains why the entry is skipped.
UNSAFE_SKIP_PATH_PLACEHOLDER = "<invalid-name>"


def _response_safe_path(path: str) -> bool:
    """Mirror of the consumer schema's relative-path shape rule."""
    if not path or len(path) > 1024 or path.startswith("/"):
        return False
    if "\\" in path or "\0" in path or any(ord(char) < 0x20 or ord(char) == 0x7F for char in path):
        return False
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        # POSIX surrogate-escape names cannot round-trip JSON.
        return False
    return all(part not in ("", ".", "..") for part in path.split("/"))


def _make_skip(
    alias: str, raw_path: str, reason: str, redactor: Redactor
) -> SubjectSkip:
    """Build a skip record with redaction and response-shape normalization.

    A path or alias changed by the redactor means the entry can never be
    addressed again through a response id, so the reason becomes
    ``redacted`` regardless of the underlying cause (review round 3,
    finding 2); names the schema cannot carry are replaced by the fixed
    placeholder (finding 4).
    """
    safe_alias = redactor.redact(alias)
    safe_path = redactor.redact(raw_path)
    if safe_path != raw_path or safe_alias != alias:
        reason = "redacted"
    if not _response_safe_path(safe_path):
        safe_path = UNSAFE_SKIP_PATH_PLACEHOLDER
    return SubjectSkip(alias=safe_alias, relative_path=safe_path, reason=reason)


def _evaluate_candidate(
    root: SubjectRoot,
    relative_parts: tuple[str, ...],
    *,
    byte_limit: int,
    redactor: Redactor | None = None,
) -> tuple[SubjectEntry | SubjectSkip | None, int]:
    """Shared candidate filter for discovery and by-id lookup (R23).

    Runs the exact ``resolve_subject`` path (kind=skill) so anything listed is
    accepted by validation and vice versa. The reported ``relative_path`` is
    always the candidate directory itself; inner entry names never surface.
    Returns the outcome plus the bytes actually read (also on failure, so the
    cumulative listing budget covers failed scans — review round 3, finding
    3); ``None`` means "no such candidate here" (lookup maps it to
    ``not_found``, the discovery walk cannot see it at all).

    A candidate whose path or id would change under redaction is NOT
    selectable: the id built from the redacted form could never be looked up
    again, breaking the listing/lookup equivalence contract, so it is
    returned as a ``redacted`` skip instead (review round 3, finding 2). A
    directory name that cannot form a valid subject path at all (control
    characters, Windows drive prefix, …) is a skip, never an exception that
    would abort the whole listing.
    """
    redactor = redactor or build_subject_redactor()
    safe_alias = redactor.redact(root.alias)
    relative_path = "/".join(relative_parts)
    safe_path = redactor.redact(relative_path)
    try:
        spec = SubjectSpec(kind=SubjectKind.skill, root=root.alias, path=relative_path)
    except ValueError:
        return _make_skip(root.alias, relative_path, "invalid_skill_md", redactor), 0
    try:
        resolved = resolve_subject(spec, [root], byte_limit=byte_limit)
    except SubjectError as exc:
        if exc.reason == "subject_not_found":
            return None, 0
        reason = _SKIP_REASON_BY_SUBJECT_REASON.get(exc.reason, "unreadable")
        return (
            _make_skip(root.alias, relative_path, reason, redactor),
            getattr(exc, "bytes_read", 0),
        )
    if safe_path != relative_path:
        return (
            _make_skip(root.alias, relative_path, "redacted", redactor),
            resolved.total_bytes,
        )
    if not _response_safe_path(safe_path):
        # A valid skill under an unrepresentable ancestor name (non-UTF-8
        # POSIX bytes): the id could not be serialized or addressed, so it is
        # a placeholder skip — same rule as skip paths — instead of an entry
        # that would crash the listing's JSON serialization (review round 4,
        # finding 1).
        return (
            _make_skip(root.alias, relative_path, "invalid_skill_md", redactor),
            resolved.total_bytes,
        )
    return SubjectEntry(
        id=f"{safe_alias}:{safe_path}",
        alias=safe_alias,
        relative_path=safe_path,
        name=resolved.name[:NAME_LIMIT],
        version=None if resolved.version is None else resolved.version[:VERSION_LIMIT],
        digest=resolved.digest,
    ), resolved.total_bytes


class _ListingBudget:
    """Cumulative caps shared by every root of one listing."""

    def __init__(self, *, byte_budget: int, max_subjects: int, max_skipped: int) -> None:
        self.byte_budget = byte_budget
        self.max_subjects = max_subjects
        self.max_skipped = max_skipped
        self.subjects = 0
        self.skipped = 0
        self.skipped_truncated = False

    def record_subject(self, total_bytes: int) -> bool:
        """Reserve one subject slot plus its bytes; False when a cap is hit.

        Callers must check this BEFORE appending the entry: returning False
        means the entry must not be emitted, so a listing can never carry more
        than ``max_subjects`` entries (the consumer schema hard-caps at 500;
        review finding 4).
        """
        if self.subjects >= self.max_subjects:
            return False
        self.subjects += 1
        self.byte_budget -= total_bytes
        return self.byte_budget >= 0

    def charge_bytes(self, count: int) -> bool:
        """Charge bytes read by a candidate that ended up skipped.

        Failed scans still read real bytes; without this charge a string of
        almost-oversized candidates could read far past the cumulative cap
        (review round 3, finding 3). False means the budget is exhausted.
        """
        if count <= 0:
            return self.byte_budget >= 0
        self.byte_budget -= count
        return self.byte_budget >= 0

    def record_skip(self) -> bool:
        """Account one skipped entry; False when the skipped cap is exceeded."""
        if self.skipped >= self.max_skipped:
            self.skipped_truncated = True
            return False
        self.skipped += 1
        return True


def _entry_has_skill_md(dir_fd: int) -> bool:
    """True when the directory directly contains a ``SKILL.md`` entry.

    Any entry type counts: a plain-file SKILL.md makes the directory a
    candidate, a broken one (symlink, directory) is a candidate whose
    resolution fails with ``invalid_skill_md`` — matching how
    ``lookup_subject`` treats the same tree.
    """
    try:
        os.stat(SKILL_MD_NAME, dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        return False
    return True


def _walk_root(
    root: SubjectRoot,
    *,
    byte_limit: int,
    budget: _ListingBudget,
    max_per_root: int,
    skipped: list[SubjectSkip],
    redactor: Redactor,
) -> tuple[list[SubjectEntry], bool]:
    """One bounded root traversal; returns (entries, truncated).

    Every traversed entry is symlink-checked (R5); candidates go through
    :func:`_evaluate_candidate` so the listing can never drift from
    validation. No path outside the root is ever opened. Skip records pass
    through ``redactor`` like every other response string.
    """
    entries: list[SubjectEntry] = []
    root_truncated = False
    scanned = 0

    def record_skip(relative_parts: tuple[str, ...], reason: str) -> None:
        if budget.record_skip():
            skipped.append(_make_skip(root.alias, "/".join(relative_parts), reason, redactor))

    def walk(fd: int, parts: tuple[str, ...]) -> None:
        nonlocal scanned, root_truncated
        if root_truncated:
            return
        with os.scandir(fd) as entries_iter:
            listed: list[tuple[str, os.stat_result]] = []
            for entry in entries_iter:
                scanned += 1
                if scanned > ENTRY_LIMIT:
                    root_truncated = True
                    return
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    listed.append((entry.name, None))  # type: ignore[arg-type]
                    continue
                listed.append((entry.name, info))
        for name, info in sorted(listed, key=lambda item: item[0].encode("utf-8", "surrogateescape")):
            relative_parts = (*parts, name)
            if info is None or stat.S_ISLNK(info.st_mode):
                # Every symlink is skipped without following it, whatever it
                # points at (R5); only its own location is recorded.
                record_skip(relative_parts, "symlink")
                continue
            if not stat.S_ISDIR(info.st_mode):
                if not stat.S_ISREG(info.st_mode):
                    record_skip(relative_parts, "unreadable")
                # Plain files are not candidates and are not recorded.
                continue
            if name in DISCOVERY_SKIP_DIR_NAMES:
                continue
            try:
                child = os.open(name, _DIR_FLAGS, dir_fd=fd)
            except OSError:
                record_skip(relative_parts, "symlink")
                continue
            try:
                if _entry_has_skill_md(child):
                    if len(entries) >= max_per_root:
                        root_truncated = True
                        return
                    # Cap the read at the remaining cumulative budget so one
                    # listing cannot read past LISTING_TOTAL_BYTES; a subject
                    # that no longer fits truncates the listing instead of
                    # being misreported as an oversized skill.
                    effective_limit = byte_limit if budget.byte_budget > byte_limit else max(budget.byte_budget, 0)
                    outcome, total_bytes = _evaluate_candidate(
                        root, relative_parts, byte_limit=effective_limit, redactor=redactor,
                    )
                    if outcome is None:
                        # Vanished between the scandir and the evaluation.
                        continue
                    if isinstance(outcome, SubjectSkip):
                        if (
                            outcome.reason in {"too_large", "too_many_entries"}
                            and effective_limit < byte_limit
                        ):
                            # It may simply not fit the remaining budget.
                            root_truncated = True
                            return
                        # The failed scan still read real bytes: charge them
                        # before recording the skip, and truncate once the
                        # cumulative budget is exhausted (review round 3,
                        # finding 3).
                        if not budget.charge_bytes(total_bytes):
                            root_truncated = True
                            return
                        if budget.record_skip():
                            skipped.append(outcome)
                        continue
                    # Reserve the global slot and bytes BEFORE appending so a
                    # cap boundary can never emit the (max+1)-th entry (the
                    # consumer schema hard-caps subjects at 500).
                    if not budget.record_subject(total_bytes):
                        root_truncated = True
                        return
                    entries.append(outcome)
                elif len(relative_parts) < DISCOVERY_MAX_DEPTH:
                    walk(child, relative_parts)
            finally:
                os.close(child)

    try:
        root_fd = _open_root_dir(root)
    except SubjectError:
        # Unavailable between the caller's pre-check and this open (swapped
        # directory, replaced ancestor): an empty, non-truncated answer.
        return [], False
    try:
        walk(root_fd, ())
    finally:
        os.close(root_fd)
    entries.sort(key=lambda entry: entry.relative_path)
    return entries, root_truncated


def list_subjects(
    roots: Sequence[SubjectRoot],
    *,
    byte_limit: int = TRANSFER_LIMIT,
    total_byte_budget: int | None = None,
) -> SubjectListing:
    """One bounded pass over every root: entries, per-root status, skips.

    Missing or unavailable roots are reported as ``available: false`` with an
    empty list instead of failing the whole listing (R30).
    """
    if total_byte_budget is None:
        # Read at call time so tests can tighten the module constant.
        total_byte_budget = LISTING_TOTAL_BYTES
    budget = _ListingBudget(
        byte_budget=total_byte_budget, max_subjects=LISTING_MAX_TOTAL, max_skipped=SKIPPED_LIMIT,
    )
    # One redactor over every response string of this listing: a directory or
    # symlink named after a declared secret must not leak through the path
    # fields any more than through name/version (review finding 3).
    redactor = build_subject_redactor()
    statuses: list[SubjectRootStatus] = []
    subjects: list[SubjectEntry] = []
    skipped: list[SubjectSkip] = []
    truncated = False
    for root in roots:
        if redactor.redact(root.alias) != root.alias:
            # The alias itself matched a declared secret: no response-safe
            # form of this root exists (a placeholder alias fails the alias
            # shape and every id under it would be un-addressable), so the
            # whole root is omitted from the listing (review round 3,
            # finding 2). lookup_subject refuses the alias symmetrically.
            logger.warning(
                "a subject root alias matched a declared secret; the root is "
                "omitted from the listing"
            )
            continue
        if not subject_root_available(root):
            statuses.append(SubjectRootStatus(
                alias=redactor.redact(root.alias), available=False, subject_count=0, truncated=False,
            ))
            continue
        entries, root_truncated = _walk_root(
            root, byte_limit=byte_limit, budget=budget,
            max_per_root=LISTING_MAX_PER_ROOT, skipped=skipped, redactor=redactor,
        )
        statuses.append(SubjectRootStatus(
            alias=redactor.redact(root.alias), available=True, subject_count=len(entries),
            truncated=root_truncated,
        ))
        truncated = truncated or root_truncated
        subjects.extend(entries)
    return SubjectListing(
        roots=statuses,
        subjects=subjects,
        skipped=skipped,
        skipped_truncated=budget.skipped_truncated,
        truncated=truncated,
    )


def discover_subjects(roots: Sequence[SubjectRoot]) -> list[SubjectEntry]:
    """Selectable subjects across every root (same pass as the listing)."""
    return list_subjects(roots).subjects


def lookup_subject(
    subject_id: str,
    roots: Sequence[SubjectRoot],
    *,
    byte_limit: int = TRANSFER_LIMIT,
) -> SubjectEntry:
    """Resolve one ``<alias>:<relative_path>`` id (R23).

    Shares :func:`_evaluate_candidate` with the discovery walk, so an
    untruncated listing and this lookup always agree. Cross-candidate caps
    (per-root/total counts, cumulative byte budget) do not apply here; the
    single-subject budget does. Messages carry only alias, relative path, and
    reason.
    """
    alias, separator, relative_path = subject_id.partition(":")
    redactor = build_subject_redactor()
    if redactor.redact(alias) != alias:
        # The alias matched a declared secret: the root is omitted from every
        # listing, so it is not addressable here either (review round 3).
        raise SubjectLookupError(
            f"subject root '{redactor.redact(alias)}' is not declared",
            reason="root_not_declared",
        )
    declared = {root.alias: root for root in roots}
    if not separator or not alias:
        raise SubjectLookupError(
            "subject id must be '<alias>:<relative_path>'", reason="not_found"
        )
    root = declared.get(alias)
    if root is None:
        raise SubjectLookupError(
            f"subject root '{redactor.redact(alias)}' is not declared",
            reason="root_not_declared",
        )
    if not subject_root_available(root):
        raise SubjectLookupError(
            f"subject root '{redactor.redact(alias)}' is not available",
            reason="root_not_declared",
        )
    try:
        parts = tuple(validate_lookup_path(relative_path))
    except ValueError as exc:
        raise SubjectLookupError(
            f"subject '{redactor.redact(alias)}': {exc}", reason="not_found"
        ) from exc
    if _ancestor_declares_skill(root, parts):
        # A directory nested inside a skill directory is never listed (the
        # walk stops at the outer skill); the lookup must agree.
        raise SubjectLookupError(
            f"subject '{redactor.redact(subject_id)}' is nested inside another skill",
            reason="not_found",
        )
    outcome, _ = _evaluate_candidate(
        root, parts, byte_limit=byte_limit, redactor=redactor,
    )
    if outcome is None:
        raise SubjectLookupError(
            f"subject '{redactor.redact(subject_id)}' was not found", reason="not_found"
        )
    if isinstance(outcome, SubjectSkip):
        raise SubjectLookupError(
            f"subject '{redactor.redact(alias)}:{outcome.relative_path}' is not "
            f"selectable ({outcome.reason})",
            reason=outcome.reason,
        )
    return outcome


def _ancestor_declares_skill(root: SubjectRoot, parts: tuple[str, ...]) -> bool:
    """True when any proper ancestor directory of the path holds SKILL.md.

    Uses fd-anchored ``O_NOFOLLOW`` opens only; any failure to open means the
    candidate evaluation (not this check) reports the cause.
    """
    try:
        root_fd = _open_root_dir(root)
    except SubjectError:
        return False
    opened: list[int] = [root_fd]
    try:
        for part in parts[:-1]:
            try:
                child = os.open(part, _DIR_FLAGS, dir_fd=opened[-1])
            except OSError:
                return False
            opened.append(child)
            if _entry_has_skill_md(child):
                return True
        return False
    finally:
        for fd in reversed(opened):
            os.close(fd)


def validate_lookup_path(relative_path: str) -> list[str]:
    """Lexical + discovery-level checks shared with the traversal rules.

    Raises ``ValueError`` (message safe for UI output) for absolute paths,
    traversal, reserved traversal names, discovery-skip names, or a depth
    beyond ``DISCOVERY_MAX_DEPTH``.
    """
    from micro_eval.models.configuration import validate_subject_path

    validate_subject_path(relative_path)
    parts = relative_path.split("/")
    if any(part in DISCOVERY_SKIP_DIR_NAMES for part in parts):
        raise ValueError("subject path must not pass through a skipped directory")
    if len(parts) > DISCOVERY_MAX_DEPTH:
        raise ValueError("subject path is deeper than the discovery limit")
    return parts
