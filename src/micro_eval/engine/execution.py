"""One cell's provider execution and filesystem boundary."""

from __future__ import annotations

import asyncio
import os
import shutil
import stat
import sys
import tempfile
from dataclasses import replace
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from micro_eval.engine.codex_home import IsolatedCodexHomes, prepare_isolated_homes
from micro_eval.engine.providers.base import (
    CommandResult, ExecutionRequest, IsolationLevel, WorkspaceHandle, WorkspaceProvider,
)
from micro_eval.engine.providers.git_worktree import WorkspaceEntryExistsError, WorkspaceProviderError
from micro_eval.engine.providers.remote_files import (
    open_dir_chain, safe_relative, write_host_file_chained,
)

__all__ = [
    "ExecutionContext",
    "WorkspaceEntryExistsError",
    "copy_bounded_outputs",
]


def _safe_workspace_relative(relative: PurePosixPath | str) -> PurePosixPath:
    """Validate a workspace-relative path for the bounded mount API."""
    candidate = PurePosixPath(relative)
    if not candidate.parts or candidate.is_absolute() or any(
        part in ("", ".", "..") for part in candidate.parts
    ):
        raise WorkspaceProviderError("invalid workspace-relative path")
    return candidate


class ExecutionContext:
    """Bind execution, I/O and cleanup to the provider that created the cell.

    Remote paths are opaque: only the provider may interpret them. Local
    policy output lives outside the observed worktree and outside run metadata.
    """

    def __init__(self, provider: WorkspaceProvider, handle: WorkspaceHandle) -> None:
        self.provider = provider
        self.handle = handle
        self.output_path: Path | None = None
        self._host_output: Path | None = None
        self._local_staging: Path | None = None
        self.output_warnings: list[str] = []
        # Environment the adapter must set for the agent process and a guard
        # for the isolated homes behind it (codex-cli, GRO-1295). Both stay
        # empty for other harnesses and for remote cells.
        self.agent_env: dict[str, str] = {}
        self.isolated_homes: IsolatedCodexHomes | None = None

    @property
    def workspace_path(self) -> Path:
        return self.handle.workspace_path

    @property
    def is_remote(self) -> bool:
        return self.handle.is_remote

    @property
    def python_executable(self) -> str:
        return "python3" if self.is_remote else sys.executable

    async def prepare_output(self, host_output_dir: Path) -> Path:
        if self.output_path is not None:
            if self._host_output != host_output_dir:
                raise WorkspaceProviderError("execution output directory cannot change")
            return self.output_path
        host_output_dir.mkdir(parents=True, exist_ok=True)
        self._host_output = host_output_dir
        if self.is_remote:
            self.output_path = Path(await _owned_io(
                self.provider.prepare_output, self.handle, host_output_dir,
            ))
        else:
            self._local_staging = Path(tempfile.mkdtemp(
                prefix=".micro-eval-io-", dir=self.workspace_path.parent,
            )).resolve()
            self.output_path = self._local_staging
            (self.output_path / ".tmp").mkdir()
        self.handle.metadata["output_path"] = str(self.output_path)
        return self.output_path

    async def execute(self, request: ExecutionRequest) -> CommandResult:
        cwd = request.cwd or self.workspace_path
        if not self._within_execution_roots(cwd):
            raise WorkspaceProviderError("execution cwd escapes the cell workspace/output")
        env = request.env
        if self.handle.isolation_level == IsolationLevel.os_policy and self.output_path:
            env = dict(env or {})
            env.update({key: str(self.output_path / ".tmp") for key in ("TMPDIR", "TEMP", "TMP")})
        return await self.provider.execute(self.handle, replace(request, cwd=cwd, env=env))

    def create_conversation_bridge(self, *, agent, env: dict[str, str], turn_timeout_s: float):
        if self.handle.isolation_level != IsolationLevel.logical:
            raise WorkspaceProviderError("provider does not support conversational sessions")
        factory = getattr(self.provider, "create_conversation_bridge", None)
        if factory is None:
            raise WorkspaceProviderError("provider does not support conversational sessions")
        return factory(self.handle, agent=agent, env=env, turn_timeout_s=turn_timeout_s)

    async def write_file(self, path: Path, data: bytes) -> None:
        if not self._within_execution_roots(path):
            raise WorkspaceProviderError("execution file path escapes the cell")
        if self.is_remote:
            await _owned_io(self.provider.write_file, self.handle, path, data)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, "wb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise WorkspaceProviderError("execution input is not a private regular file")
            stream.truncate(0)
            stream.write(data)

    async def path_exists(self, path: Path) -> bool:
        if not self._within_execution_roots(path):
            return False
        if self.is_remote:
            return await _owned_io(self.provider.path_exists, self.handle, path)
        return path.exists()

    async def workspace_entry_exists(self, relative: PurePosixPath | str) -> bool:
        """Check a workspace-relative entry without following a final symlink.

        Early-hint API only: callers must still create entries exclusively;
        this check never replaces exclusive creation.
        """
        entry = _safe_workspace_relative(relative)
        if self.is_remote:
            return await _owned_io(
                self.provider.path_exists, self.handle, self.workspace_path / entry,
            )
        return await _owned_io(
            lambda: os.path.lexists(self.workspace_path / Path(*entry.parts)),
        )

    def _checked_prefix(self, allow_prefix: PurePosixPath | None) -> PurePosixPath | None:
        """The protected-name exemption is local-only (remote transfer skips them)."""
        if allow_prefix is not None and self.is_remote:
            raise WorkspaceProviderError("protected mount prefixes are not supported remotely")
        return allow_prefix

    async def create_workspace_directory(
        self, relative: PurePosixPath | str, *, exclusive: bool = True,
        allow_prefix: PurePosixPath | None = None,
    ) -> None:
        """Create a workspace-relative directory, parents included.

        Every component below the workspace is opened with ``O_NOFOLLOW``;
        the final component uses an exclusive ``mkdir`` so a pre-existing
        entry (including a dangling symlink) can never be overwritten.
        """
        entry = _safe_workspace_relative(relative)
        # Engine directory creation obeys the protected-name rule too; only
        # the one mount target prefix may pass (GRO-1295).
        safe_relative(str(entry), allow_prefix=self._checked_prefix(allow_prefix))
        if self.is_remote:
            create = getattr(self.provider, "create_workspace_directory", None)
            if create is None:
                raise WorkspaceProviderError("provider does not support directory creation")
            await _owned_io(create, self.handle, self.workspace_path / entry, exclusive=exclusive)
            return
        await _owned_io(_create_host_directory, self.workspace_path, entry, exclusive)

    async def write_workspace_file(
        self, relative: PurePosixPath | str, data: bytes, *, mode: int = 0o600,
        allow_prefix: PurePosixPath | None = None,
    ) -> None:
        """Write one workspace-relative file through the bounded transfer rules.

        Local writes reuse the bounded host transfer rules
        (:func:`remote_files.write_host_file_chained`, per-component
        ``O_NOFOLLOW`` directories, exclusive temp file, atomic replace);
        remote writes go through the provider's chunked ``write_file``.
        ``allow_prefix`` exempts only that mount target prefix from the
        protected-name check (see :func:`safe_relative`).
        """
        entry = _safe_workspace_relative(relative)
        prefix = self._checked_prefix(allow_prefix)
        safe_relative(str(entry), allow_prefix=prefix)
        if self.is_remote:
            write = getattr(self.provider, "write_file", None)
            if write is None:
                raise WorkspaceProviderError("provider does not support file writes")
            await _owned_io(write, self.handle, self.workspace_path / entry, data, mode=mode)
            return
        # Mount writes anchor the workspace root through an O_NOFOLLOW
        # openat chain: a swapped ancestor directory cannot redirect the
        # write outside the cell workspace (review round 4, finding 3).
        await _owned_io(
            write_host_file_chained, self.workspace_path, Path(*entry.parts), data,
            mode=mode, allow_prefix=prefix,
        )

    async def prepare_isolated_codex_homes(self, source_env: Mapping[str, str]) -> IsolatedCodexHomes:
        """Create the per-cell ``CODEX_HOME`` and ``HOME`` in the private staging area.

        Local only. Both directories live under ``<staging>/.tmp`` (never
        collected as artifacts, removed with the staging directory). The
        returned guard carries the warnings and the refresh check; the
        environment the adapter must set is stored in ``agent_env``.
        """
        if self.is_remote or self.output_path is None:
            raise WorkspaceProviderError("isolated codex homes need prepared local output")
        homes = await _owned_io(prepare_isolated_homes, self.output_path, source_env)
        self.isolated_homes = homes
        self.agent_env = homes.env()
        return homes

    async def stage_subject_file(self, data: bytes) -> Path:
        """Write a ``prompt`` subject into the cell-private staging area.

        Local only. The file lives at ``<staging>/.tmp/subject/prompt.md``: the
        ``.tmp`` directory is excluded from collected artifacts and removed
        with the staging directory. The directory and file are created
        exclusively with ``O_NOFOLLOW`` (the fixed name never derives from
        user input), and the path is recorded for the ``{subject_file}`` argv
        placeholder.
        """
        if self.is_remote or self.output_path is None:
            raise WorkspaceProviderError("subject staging needs prepared local output")
        path = await _owned_io(_stage_host_file, self.output_path, data)
        self.handle.metadata["subject_file"] = str(path)
        return path

    async def replace_workspace_file(
        self, relative: PurePosixPath | str, data: bytes, *, byte_limit: int
    ) -> tuple[bool, str | None]:
        """Write ``data`` to a workspace file, replacing a regular file in place.

        Returns ``(replaced, sha256_of_previous_content)``. Every component is
        opened with ``O_NOFOLLOW`` from the filesystem root; a symlink, a
        non-regular or hard-linked target, an oversized previous file, or a
        parent that is not a real directory raises
        :class:`WorkspaceProviderError`. The previous content is only hashed.
        """
        entry = _safe_workspace_relative(relative)
        safe_relative(str(entry))
        if self.is_remote:
            raise WorkspaceProviderError("provider does not support file replacement")
        return await _owned_io(
            _replace_host_file, self.workspace_path, Path(*entry.parts), data, byte_limit,
        )

    async def collect_output(self, execution_output: Path, host_output: Path, byte_limit: int) -> bool:
        if execution_output != self.output_path or self._host_output is None:
            raise WorkspaceProviderError("output transfer does not match the cell context")
        if (host_output.parent != self._host_output.parent
                or not host_output.name.startswith(".micro-eval-receive-")
                or host_output.is_symlink()):
            raise WorkspaceProviderError("output transfer requires a private receiving directory")
        if self.is_remote:
            return await _owned_io(
                self.provider.collect_output, self.handle, execution_output, host_output, byte_limit,
            )
        if execution_output == host_output:
            return False
        return copy_bounded_outputs(execution_output, host_output, byte_limit, warnings=self.output_warnings)

    def cleanup_staging(self) -> None:
        if self._local_staging is not None:
            shutil.rmtree(self._local_staging)
            self._local_staging = None

    def _within_execution_roots(self, path: Path) -> bool:
        if ".." in path.parts:
            return False
        roots = [self.workspace_path]
        if self.output_path is not None:
            roots.append(self.output_path)
        candidate = path if self.is_remote else path.resolve()
        return any(candidate.is_relative_to(root if self.is_remote else root.resolve()) for root in roots)


async def _owned_io(function, *args, **kwargs):
    """Join an SDK I/O worker before the caller can destroy its sandbox."""
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        # Retrieve failures so a canceled caller does not leak an unhandled
        # worker exception. The provider still owns its bounded SDK timeout.
        if not task.cancelled():
            task.exception()
        raise


def _create_host_directory(workspace: Path, entry: PurePosixPath, exclusive: bool) -> None:
    """Create a directory below the workspace without following any link.

    The workspace root is opened through an ``O_NOFOLLOW`` openat chain from
    the filesystem root (every ancestor must be a real directory), so an
    ancestor swapped for a symlink between workspace preparation and the
    mount cannot redirect creation or the subsequent writes. The final
    component uses an exclusive ``mkdir`` so a symlink, dangling link, file,
    or pre-existing directory can never be silently replaced; every parent
    is re-opened with ``O_NOFOLLOW`` before descending.
    """
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        fd = open_dir_chain(workspace)
    except WorkspaceProviderError as exc:
        raise WorkspaceProviderError(
            "workspace path must not pass through a symlink or missing component"
        ) from exc
    try:
        parts = entry.parts
        for index, part in enumerate(parts):
            final = index == len(parts) - 1
            try:
                os.mkdir(part, 0o700, dir_fd=fd)
            except FileExistsError:
                if final and exclusive:
                    raise WorkspaceEntryExistsError("workspace entry already exists") from None
            except OSError as exc:
                raise WorkspaceProviderError("workspace directory cannot be created") from exc
            try:
                child = os.open(part, dir_flags, dir_fd=fd)
            except OSError as exc:
                # ELOOP: the component is a symlink; ENOTDIR: it is a file.
                raise WorkspaceProviderError("workspace path passes through an unsafe entry") from exc
            os.close(fd)
            fd = child
    finally:
        os.close(fd)


def _stage_host_file(output_path: Path, data: bytes) -> Path:
    """Create ``.tmp/subject/prompt.md`` beneath the staging directory."""
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        fd = open_dir_chain(output_path)
    except WorkspaceProviderError as exc:
        raise WorkspaceProviderError("staging path must not pass through a symlink") from exc
    try:
        for part in (".tmp", "subject"):
            try:
                os.mkdir(part, 0o700, dir_fd=fd)
            except FileExistsError:
                if part == "subject":
                    raise WorkspaceProviderError("subject staging already exists") from None
            child = os.open(part, dir_flags, dir_fd=fd)
            os.close(fd)
            fd = child
        target = os.open(
            "prompt.md", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd,
        )
        with os.fdopen(target, "wb") as stream:
            stream.write(data)
    except OSError as exc:
        raise WorkspaceProviderError("subject staging failed") from exc
    finally:
        os.close(fd)
    return output_path / ".tmp" / "subject" / "prompt.md"


def _replace_host_file(
    workspace: Path, relative: Path, data: bytes, byte_limit: int
) -> tuple[bool, str | None]:
    """Replace (or create) a workspace file without following any link."""
    import hashlib

    from micro_eval.engine.providers.remote_files import _write_host_file_at

    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = open_dir_chain(workspace)
    try:
        for part in relative.parts[:-1]:
            try:
                child = os.open(part, dir_flags, dir_fd=fd)
            except OSError as exc:
                raise WorkspaceProviderError("workspace path passes through an unsafe entry") from exc
            os.close(fd)
            fd = child
        name = relative.name
        try:
            before = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            before = None
        digest: str | None = None
        if before is not None:
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > byte_limit:
                raise WorkspaceProviderError("unsafe replacement target")
            try:
                old = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            except OSError as exc:
                raise WorkspaceProviderError("unsafe replacement target") from exc
            with os.fdopen(old, "rb") as stream:
                opened = os.fstat(stream.fileno())
                if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino) or not stat.S_ISREG(opened.st_mode):
                    raise WorkspaceProviderError("unsafe replacement target")
                body = stream.read(byte_limit + 1)
            if len(body) > byte_limit:
                raise WorkspaceProviderError("unsafe replacement target")
            digest = hashlib.sha256(body).hexdigest()
        # The helper re-checks the destination (regular, single link) and
        # replaces it atomically through a temp file in the same directory.
        _write_host_file_at(fd, Path(name), data, 0o600)
        return before is not None, digest
    except OSError as exc:
        raise WorkspaceProviderError("workspace file replacement failed") from exc
    finally:
        os.close(fd)


def copy_bounded_outputs(
    source: Path, destination: Path, byte_limit: int, *, warnings: list[str] | None = None,
) -> bool:
    """Copy only private regular files, never traversing agent-owned links.

    Each complete body and the aggregate are bounded. Oversized files are
    omitted rather than retaining partial secrets at a truncation boundary.
    """
    remaining = max(0, byte_limit)
    skipped = False
    count = 0
    pending = [source]
    while pending:
        base = pending.pop()
        with os.scandir(base) as entries:
            batch = []
            for entry in entries:
                count += 1
                if count > 4096:
                    return True
                batch.append(entry)
        for item in sorted(batch, key=lambda entry: entry.name):
            entry = Path(item.path)
            if item.name == ".tmp":
                continue
            if item.is_dir(follow_symlinks=False):
                pending.append(entry)
                continue
            if item.name == "input.txt":
                continue
            try:
                info = entry.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > remaining:
                    skipped = True
                    if warnings is not None:
                        linked = stat.S_ISLNK(info.st_mode) or info.st_nlink != 1
                        reason = "symlink artifact skipped" if stat.S_ISLNK(info.st_mode) else "linked artifact skipped"
                        if linked and reason not in warnings:
                            warnings.append(reason)
                        if linked and entry.relative_to(source) == Path("output.txt"):
                            if "linked output file skipped" not in warnings:
                                warnings.append("linked output file skipped")
                    continue
                if not entry.resolve().is_relative_to(source.resolve()):
                    skipped = True
                    continue
                fd = _open_beneath(source, entry.relative_to(source), os.O_RDONLY | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    opened = os.fstat(stream.fileno())
                    if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                        skipped = True
                        continue
                    data = stream.read(remaining + 1)
                if len(data) > remaining:
                    skipped = True
                    continue
                target = destination / entry.relative_to(source)
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.resolve().is_relative_to(destination.resolve()):
                    raise WorkspaceProviderError("host output destination escapes cell")
                fd = _open_beneath(destination, entry.relative_to(source), os.O_WRONLY | os.O_CREAT | os.O_NONBLOCK)
                with os.fdopen(fd, "wb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise WorkspaceProviderError("host output is not a private regular file")
                    stream.truncate(0)
                    stream.write(data)
                remaining -= len(data)
            except OSError:
                skipped = True
    return skipped


def _open_beneath(root: Path, relative: Path, flags: int) -> int:
    """Open each component relative to an owned directory without following links."""
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise WorkspaceProviderError("invalid output path")
    parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in relative.parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent)
            parent = child
        return os.open(relative.name, flags | os.O_NOFOLLOW, 0o600, dir_fd=parent)
    finally:
        os.close(parent)
