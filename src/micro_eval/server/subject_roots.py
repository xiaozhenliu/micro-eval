"""Server-side subject root registration (``server.json`` is the source).

Team Server roots are server-side directories: ``serve`` persists them at
every start (R9) and enqueue, the worker, the Team Server preview validation,
and ``subjects list --data-root`` all read them back from here. The file is
server-internal state and may carry absolute host paths; anything crossing
the evidence/UI boundary carries aliases and relative paths only (spec
§3.2.2).
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from pathlib import Path

from micro_eval.engine.subjects import (
    MAX_REGISTERED_ROOTS, RESERVED_ROOT_ALIAS, SubjectRoot,
    default_user_subject_roots, parse_subject_root_flag, pin_subject_root,
)
from micro_eval.models.configuration import SUBJECT_ROOT_ALIAS_RE
from micro_eval.server.models import SubjectRootSetting, SubjectRootsSetting

logger = logging.getLogger(__name__)

SERVER_CONFIG_NAME = "server.json"


class ServerSubjectRootsError(Exception):
    """Raised when the persisted subject roots are structurally invalid.

    Roots are a security boundary: unlike ``_max_queue_size`` there is no
    tolerant fallback to defaults when the field is malformed (plan §3.6).
    """


def subject_roots_setting_from_flags(
    flags: list[str] | None, *, home: Path | str | None = None
) -> SubjectRootsSetting:
    """Build the persisted setting from the serve flags (R9).

    Without flags the mode is ``default`` and only the existing user-level
    directories are stored; with any flag the mode is ``explicit`` and every
    flagged root is kept, missing ones included, so a directory created later
    becomes available without another restart.
    """
    if not flags:
        roots = default_user_subject_roots(home=home)
        return SubjectRootsSetting(
            mode="default",
            roots=[
                SubjectRootSetting(
                    alias=root.alias, path=str(root.path), identity=root.identity
                )
                for root in roots
            ],
        )
    parsed: list[SubjectRoot] = []
    seen: set[str] = set()
    for raw in flags:
        root = parse_subject_root_flag(raw, cwd=Path.cwd())
        if root.alias in seen:
            raise ValueError(f"duplicate subject root alias '{root.alias}'")
        seen.add(root.alias)
        parsed.append(root)
    if len(parsed) > MAX_REGISTERED_ROOTS:
        # Aligned with the API listing schema's roots-array cap (review
        # round 4, finding 3): a registration serve accepts must be listable.
        raise ValueError(
            f"too many subject roots (at most {MAX_REGISTERED_ROOTS})"
        )
    return SubjectRootsSetting(
        mode="explicit",
        roots=[
            SubjectRootSetting(
                alias=root.alias, path=str(root.path), identity=root.identity
            )
            for root in parsed
        ],
    )


def write_subject_roots_setting(
    config_path: Path, setting: SubjectRootsSetting
) -> None:
    """Atomically replace only the ``subject_roots`` key of server.json."""
    write_server_json_key(config_path, "subject_roots", setting.model_dump(mode="json"))


def write_server_json_key(config_path: Path, key: str, value: object) -> None:
    """Atomically replace one top-level key of server.json.

    A full ``model_dump`` round-trip would turn the implicit
    ``allowed_hosts`` default into an explicit list and change admin
    semantics, so the raw JSON dict is edited in place and swapped with
    ``os.replace`` (0o600, like the initial file).
    """
    if config_path.exists():
        raw: dict = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ServerSubjectRootsError("server.json must contain a JSON object")
    else:
        raw = {}
    raw[key] = value
    temporary = config_path.with_name(f"{config_path.name}.tmp-{uuid.uuid4().hex}")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        # fdopen takes ownership of fd; the context manager closes it even on
        # a failed write, and the finally below removes the temporary file.
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(raw, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, config_path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def read_server_subject_roots(data_root: Path | str) -> list[SubjectRoot]:
    """Roots registered in ``server.json``, without the per-workspace project.

    A missing file or a ``None`` field falls back to the default user-level
    roots of the running process user. In **both** modes the persisted paths
    are authoritative (R5): they are the real paths resolved and fixed at
    ``serve`` launch, so a default root whose symlink is later repointed (or
    whose directory is replaced) does not redirect the listing, the enqueue
    validation, or the worker — the same identity rules as every other
    registered root apply, and the data-root overlap check performed at
    launch cannot be bypassed after the fact (review finding 1). A missing
    default directory therefore only appears after the next ``serve`` start,
    exactly like ``--host``/``--port``. A structurally invalid field raises
    instead of falling back (roots are a security boundary, plan §3.6).
    """
    config_path = Path(data_root) / SERVER_CONFIG_NAME
    if not config_path.exists():
        return default_user_subject_roots(include_missing=True)
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ServerSubjectRootsError("server subject roots are invalid") from exc
    if not isinstance(raw, dict) or "subject_roots" not in raw:
        # Old server.json written before subject roots existed.
        return default_user_subject_roots(include_missing=True)
    setting = _parse_setting(raw["subject_roots"])
    roots: list[SubjectRoot] = []
    for item in setting.roots:
        identity = tuple(item.identity) if item.identity is not None else None
        root = SubjectRoot(item.alias, Path(item.path), identity=identity)
        # Launch-era registrations (or the fallback above) carry no identity;
        # pin at read so the same check still applies within this operation.
        roots.append(pin_subject_root(root))
    return roots


def _parse_setting(value: object) -> SubjectRootsSetting:
    try:
        setting = SubjectRootsSetting.model_validate(value)
    except ValueError as exc:
        raise ServerSubjectRootsError("server subject roots are invalid") from exc
    seen: set[str] = set()
    for item in setting.roots:
        if (
            not SUBJECT_ROOT_ALIAS_RE.fullmatch(item.alias)
            or item.alias == RESERVED_ROOT_ALIAS
            or not item.path.startswith("/")
            or item.path.strip() != item.path
        ):
            raise ServerSubjectRootsError("server subject roots are invalid")
        if item.alias in seen:
            # A duplicated alias would make plan resolution and by-id lookup
            # disagree about which directory the alias names (review
            # finding 6); an invalid registration fails closed.
            raise ServerSubjectRootsError("server subject roots are invalid")
        seen.add(item.alias)
    return setting


def server_subject_roots(
    data_root: Path | str, project_root: Path | str
) -> list[SubjectRoot]:
    """Effective Team Server roots for one workspace: ``project`` first (R9).

    The project alias refers to the workspace's own directory, so callers
    pass it per workspace; the stored roots never contain ``project``. The
    project entry is identity-pinned like every other root.
    """
    project = Path(project_root)
    try:
        project_real = project.resolve(strict=True)
    except OSError:
        project_real = Path(os.path.abspath(project))
    return [
        pin_subject_root(SubjectRoot(RESERVED_ROOT_ALIAS, project_real)),
        *read_server_subject_roots(data_root),
    ]


def ensure_roots_away_from_data_root(
    roots: list[SubjectRoot], data_root: Path
) -> None:
    """Refuse roots overlapping the data root in either direction (plan §3.6).

    Keeps queue.db, server.json, and other workspaces' run output out of
    mountable subject content. Raises ``ValueError`` naming aliases only.
    """
    data_real = data_root.resolve(strict=False)
    for root in roots:
        if root.path == data_real or root.path.is_relative_to(data_real) or data_real.is_relative_to(root.path):
            raise ValueError(
                f"subject root '{root.alias}' overlaps the server data root"
            )


__all__ = [
    "SERVER_CONFIG_NAME",
    "ServerSubjectRootsError",
    "ensure_roots_away_from_data_root",
    "read_server_subject_roots",
    "server_subject_roots",
    "subject_roots_setting_from_flags",
    "write_server_json_key",
    "write_subject_roots_setting",
]
