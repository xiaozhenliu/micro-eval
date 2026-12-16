"""Per-cell isolated ``CODEX_HOME`` and ``HOME`` for codex-cli cells (GRO-1295).

Codex reads user-level skills from ``$CODEX_HOME/skills/`` and
``$HOME/.agents/skills/``. To keep them out of every column, each codex-cli
cell runs with its own ``CODEX_HOME`` (holding only a copy of ``auth.json``)
and its own empty ``HOME``. Both live in the cell's private output staging
area (``<staging>/.tmp``): never collected as artifacts, removed with the
staging directory.

Secrets rules (security-guidelines.md): the login file is read with bounded
reads, without following a symlink at the file, and its content only ever
goes into the isolated copy. Every message here is a fixed string; no path,
exception text or file content is ever echoed. The operator's login file is
never modified: a token refreshed inside a cell is reported, not written back
(maintainer decision 2026-10-07).
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from micro_eval.engine.providers.git_worktree import WorkspaceProviderError
from micro_eval.engine.providers.remote_files import open_dir_chain

AUTH_FILE_NAME = "auth.json"
AUTH_READ_LIMIT = 1024 * 1024
# JSON string values shorter than this ("chatgpt", timestamps) are not secrets.
SECRET_LEAF_MIN_LENGTH = 16
# Fixed internal redaction names: placeholders reveal nothing about the value.
REDACT_NAME_CODEX_HOME = "MICRO_EVAL_ISOLATED_CODEX_HOME"
REDACT_NAME_HOME = "MICRO_EVAL_ISOLATED_HOME"
REDACT_NAME_AUTH = "MICRO_EVAL_ISOLATED_CODEX_AUTH"
CODEX_HOME_DIR = "codex-home"
HOME_DIR = "home"

ISOLATION_CAVEAT = (
    "codex-cli runs with an isolated CODEX_HOME (only a copy of auth.json) and an empty HOME: "
    "user-level skills are not visible to any column, and tools the agent runs cannot read "
    "~/.gitconfig, package-manager caches or other home-directory config"
)
AUTH_MISSING_WARNING = (
    "codex-cli: no Codex login file was found; the cell runs without one "
    "(an API key from the environment can still authenticate)"
)
AUTH_UNREADABLE_WARNING = (
    "codex-cli: the Codex login file could not be read safely; the cell runs without it"
)
AUTH_REFRESH_WARNING = (
    "codex-cli: Codex changed its login file during this cell; the new token was not written "
    "back to your original login file, so you may need to run `codex login` again"
)


@dataclass
class IsolatedCodexHomes:
    """Paths of one cell's isolated homes plus the copied login digest."""

    codex_home: Path
    home: Path
    auth_sha256: str | None
    warnings: list[str] = field(default_factory=list)
    # Token-like string values seen in the isolated login copy (original and
    # any refreshed content). Only ever fed to a redactor, never echoed.
    secret_values: set[str] = field(default_factory=set, repr=False)

    def redaction_values(self) -> list[tuple[str, str]]:
        """(fixed name, value) pairs a redactor must mask for this cell."""
        pairs = [
            (REDACT_NAME_CODEX_HOME, str(self.codex_home)),
            (REDACT_NAME_HOME, str(self.home)),
        ]
        pairs.extend((REDACT_NAME_AUTH, value) for value in sorted(self.secret_values))
        return pairs

    def refresh_redaction_values(self) -> list[tuple[str, str]]:
        """Re-read the CURRENT isolated login copy, then return all values.

        Called right after the agent exits and before any output is redacted
        or persisted, so a token the agent rewrote is masked too. Any read
        problem is ignored: values already known stay registered, nothing
        is raised or echoed.
        """
        try:
            directory_fd = os.open(self.codex_home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            return self.redaction_values()
        try:
            self.secret_values |= auth_secret_values(_read_regular_file(directory_fd, AUTH_FILE_NAME))
        except (OSError, ValueError):
            pass
        finally:
            os.close(directory_fd)
        return self.redaction_values()

    def env(self) -> dict[str, str]:
        return {"CODEX_HOME": str(self.codex_home), "HOME": str(self.home)}

    def refresh_warning(self) -> str | None:
        """Fixed warning when the isolated login copy changed during the cell.

        Compares the copy's current digest with the digest taken when it was
        created. Reads only the isolated copy; the operator's file is never
        opened here. A copy that vanished or became unreadable counts as
        changed.
        """
        if self.auth_sha256 is None:
            return None
        try:
            current = _digest_regular_file(self.codex_home / AUTH_FILE_NAME)
        except OSError:
            return AUTH_REFRESH_WARNING
        return None if current == self.auth_sha256 else AUTH_REFRESH_WARNING


def auth_secret_values(raw: bytes) -> set[str]:
    """Every JSON string leaf long enough to be a secret; empty on invalid JSON."""
    try:
        document = json.loads(raw)
    except (ValueError, RecursionError):
        return set()
    found: set[str] = set()
    stack = [document]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            if len(node) >= SECRET_LEAF_MIN_LENGTH:
                found.add(node)
        elif isinstance(node, dict):
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return found


def prepare_isolated_homes(staging: Path, source_env: Mapping[str, str]) -> IsolatedCodexHomes:
    """Create ``<staging>/.tmp/{codex-home,home}`` (0700) and copy the login (0600)."""
    warnings: list[str] = []
    auth = _read_operator_auth(source_env, warnings)
    try:
        staging_fd = open_dir_chain(staging)
    except WorkspaceProviderError as exc:
        raise WorkspaceProviderError("isolated home staging is unavailable") from exc
    try:
        tmp_fd = _open_child(staging_fd, ".tmp", create=True)
        try:
            codex_fd = _open_child(tmp_fd, CODEX_HOME_DIR, create=True, exclusive=True)
            try:
                digest: str | None = None
                if auth is not None:
                    _write_private_file(codex_fd, AUTH_FILE_NAME, auth)
                    digest = hashlib.sha256(auth).hexdigest()
            finally:
                os.close(codex_fd)
            os.close(_open_child(tmp_fd, HOME_DIR, create=True, exclusive=True))
        finally:
            os.close(tmp_fd)
    except OSError as exc:
        raise WorkspaceProviderError("isolated home staging failed") from exc
    finally:
        os.close(staging_fd)
    base = staging / ".tmp"
    return IsolatedCodexHomes(
        codex_home=base / CODEX_HOME_DIR, home=base / HOME_DIR, auth_sha256=digest, warnings=warnings,
        secret_values=auth_secret_values(auth) if auth is not None else set(),
    )


def _open_child(parent_fd: int, name: str, *, create: bool, exclusive: bool = False) -> int:
    """Open (creating when asked) a real 0700 directory below ``parent_fd``."""
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent_fd)
        except FileExistsError:
            if exclusive:
                raise
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    if exclusive:
        os.fchmod(fd, 0o700)
    return fd


def _write_private_file(directory_fd: int, name: str, data: bytes) -> None:
    target = os.open(
        name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd,
    )
    with os.fdopen(target, "wb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(data)


def _operator_auth_path(source_env: Mapping[str, str]) -> tuple[Path, str] | None:
    configured = source_env.get("CODEX_HOME")
    if configured:
        base = Path(configured)
        if not base.is_absolute():
            return None
        return base, AUTH_FILE_NAME
    return Path.home() / ".codex", AUTH_FILE_NAME


def _read_operator_auth(source_env: Mapping[str, str], warnings: list[str]) -> bytes | None:
    """Bounded, symlink-refusing read of the operator's login file, or ``None``.

    Records exactly one fixed warning when nothing is copied. The error value
    is never inspected beyond its class, so no path or content can leak.
    """
    location = _operator_auth_path(source_env)
    if location is None:
        warnings.append(AUTH_UNREADABLE_WARNING)
        return None
    base, name = location
    try:
        directory_fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
    except (FileNotFoundError, NotADirectoryError):
        warnings.append(AUTH_MISSING_WARNING)
        return None
    except OSError:
        warnings.append(AUTH_UNREADABLE_WARNING)
        return None
    try:
        try:
            return _read_regular_file(directory_fd, name)
        except FileNotFoundError:
            warnings.append(AUTH_MISSING_WARNING)
        except (OSError, ValueError):
            warnings.append(AUTH_UNREADABLE_WARNING)
        return None
    finally:
        os.close(directory_fd)


def _read_regular_file(directory_fd: int, name: str) -> bytes:
    """Read one regular file below ``directory_fd``; a final symlink is refused."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > AUTH_READ_LIMIT:
            raise ValueError("unsafe login file")
        data = stream.read(AUTH_READ_LIMIT + 1)
    if len(data) > AUTH_READ_LIMIT:
        raise ValueError("unsafe login file")
    return data


def _digest_regular_file(path: Path) -> str:
    directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            return hashlib.sha256(_read_regular_file(directory_fd, path.name)).hexdigest()
        except ValueError as exc:
            raise OSError("unsafe login copy") from exc
    finally:
        os.close(directory_fd)
