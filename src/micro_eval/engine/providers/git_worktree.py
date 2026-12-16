"""GitWorktreeProvider: Level 0 (logical) isolation via git worktrees."""

from __future__ import annotations

import asyncio
import os
from dataclasses import replace
import difflib
import selectors
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from micro_eval.engine.command import resolve_command_argv
from micro_eval.engine.git_refs import GitRefResolutionError, resolve_commit
from micro_eval.engine.providers.base import (
    CommandResult,
    ExecutionRequest,
    IsolationLevel,
    WorkspaceHandle,
    WorkspaceProvider,
)
from micro_eval.models.environment import WorkspaceObservation
from micro_eval.models.ids import safe_path_segment
from micro_eval.models.task import WorkspaceSpec, WorkspaceType


class GitWorktreeProvider:
    """Level 0 isolation: git worktrees / blank / file-copy workspaces.

    This provider encapsulates the original WorkspaceManager logic for
    creating isolated directories via git worktree, blank dirs, or file copies.
    """

    SETUP_ENV_KEYS = {
        "PATH",
        "HOME",
        "TMPDIR",
        "TEMP",
        "TMP",
        "LANG",
        "LC_ALL",
        "SYSTEMROOT",
    }

    @property
    def name(self) -> str:
        return "git_worktree"

    @property
    def supported_levels(self) -> list[IsolationLevel]:
        return [IsolationLevel.logical]

    def __init__(self, project_root: Path) -> None:
        self._project_root = project_root.resolve()

    def create(self, spec: WorkspaceSpec, *, cell_id: str, run_id: str) -> WorkspaceHandle:
        workspace_root = self._project_root / ".micro-eval" / "workspaces" / safe_path_segment(run_id)
        safe_cell = safe_path_segment(cell_id)
        source_repo: Path | None = None
        source_commit: str | None = None

        if spec.type == WorkspaceType.git_repo:
            source_repo = self._resolve_source_path(spec.path)
            source_commit = _resolve_git_commit(source_repo, spec.ref)
            workspace_path = self._create_git_worktree(
                source_repo, source_commit, safe_cell, workspace_root
            )
        elif spec.type == WorkspaceType.files:
            workspace_path = self._create_local_workspace_dir(safe_cell, workspace_root)
            try:
                self._copy_files(spec, workspace_path)
            except BaseException:
                shutil.rmtree(workspace_path)
                raise
        else:
            workspace_path = self._create_local_workspace_dir(safe_cell, workspace_root)

        setup_exit_code: int | None = None
        if spec.setup:
            try:
                setup_exit_code = self._run_setup(spec.setup, workspace_path)
            except BaseException:
                self.cleanup(WorkspaceHandle(
                    workspace_path=workspace_path, provider_name=self.name,
                    isolation_level=IsolationLevel.logical, source_repo=source_repo,
                ))
                raise

        setup_modified = (
            spec.type == WorkspaceType.git_repo
            and bool(spec.setup)
            and self._has_non_ignored_changes(workspace_path, base_commit=source_commit)
        )

        return WorkspaceHandle(
            workspace_path=workspace_path,
            provider_name=self.name,
            isolation_level=IsolationLevel.logical,
            source_repo=source_repo,
            workspace_type=spec.type,
            setup_exit_code=setup_exit_code,
            metadata={
                "network_policy": "full",
                "network_policy_requested": spec.network_policy.value if spec.network_policy else "full",
                "network_policy_effective": "full",
                **({"source_commit": source_commit} if source_commit else {}),
                **({"setup_modified": "true"} if setup_modified else {}),
            },
        )

    def exec_command(
        self,
        handle: WorkspaceHandle,
        argv: list[str],
        *,
        env: dict[str, str] | None = None,
        timeout_s: float | None = None,
    ) -> CommandResult:
        if not argv or not all(isinstance(part, str) and part for part in argv):
            raise ValueError("exec_command requires a non-empty argv list of non-empty strings")
        result = asyncio.run(self.execute(handle, ExecutionRequest(
            argv=argv, env=env, timeout_s=timeout_s,
        )))
        return replace(result, exit_code=-1) if result.timed_out else result

    async def execute(self, handle: WorkspaceHandle, request: ExecutionRequest) -> CommandResult:
        from micro_eval.engine.process_runner import run_process

        env = request.env if request.env is not None else {
            key: value for key, value in os.environ.items() if key in self.SETUP_ENV_KEYS
        }
        return await run_process(replace(request, cwd=request.cwd or handle.workspace_path, env=env))

    def create_conversation_bridge(self, handle: WorkspaceHandle, *, agent, env, turn_timeout_s):
        from micro_eval.engine.agent_bridge import SubprocessBridge

        output = Path(handle.metadata["output_path"])
        replacements = {
            "{output_dir}": str(output), "{output_file}": str(output / "output.txt"),
            "{input_file}": str(output / "input.txt"),
        }
        if "subject_file" in handle.metadata:
            replacements["{subject_file}"] = handle.metadata["subject_file"]
        resolved_agent = agent.model_copy(update={"command": resolve_command_argv(
            agent.command, replacements=replacements,
        )})
        return SubprocessBridge(
            agent=resolved_agent, cwd=handle.workspace_path, env=env, turn_timeout_s=turn_timeout_s,
        )

    def collect_artifacts(self, handle: WorkspaceHandle) -> list:
        """Legacy compatibility shim; Environment no longer creates artifacts."""
        return []

    def collect_diff(self, handle: WorkspaceHandle) -> str | None:
        """Legacy raw-diff shim retained for callers predating observe_final()."""
        return self.observe_final(handle, byte_limit=50 * 1024 * 1024).diff_text

    def observe_final(self, handle: WorkspaceHandle, *, byte_limit: int) -> WorkspaceObservation:
        """Collect bounded, raw terminal facts while the workspace is live."""
        warnings: list[str] = []
        if handle.metadata.get("setup_modified") == "true":
            warnings.append("diff_includes_setup_changes")

        if handle.workspace_type != WorkspaceType.git_repo:
            return WorkspaceObservation(workspace_type=handle.workspace_type, warnings=tuple(warnings))

        limit = max(0, byte_limit)
        return self._observe_git_diff(handle, limit, warnings)

    def snapshot(self, handle: WorkspaceHandle) -> str:
        try:
            result = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=handle.workspace_path,
                capture_output=True,
                text=True,
                check=True,
            )
            return result.stdout.strip()
        except (subprocess.CalledProcessError, FileNotFoundError):
            return ""

    def restore(self, handle: WorkspaceHandle, snap: str) -> None:
        raise NotImplementedError("restore not supported for git worktree provider")

    def cleanup(self, handle: WorkspaceHandle) -> None:
        if handle.source_repo is not None:
            try:
                subprocess.run(
                    ["git", "worktree", "remove", "--force", str(handle.workspace_path)],
                    cwd=handle.source_repo,
                    capture_output=True,
                    check=True,
                )
                subprocess.run(
                    ["git", "worktree", "prune"],
                    cwd=handle.source_repo,
                    capture_output=True,
                    check=False,
                )
                return
            except (subprocess.CalledProcessError, FileNotFoundError):
                pass
        # Fallback: `git worktree remove` failed or git is unavailable. Only
        # ever delete inside the workspaces root this provider creates under.
        if handle.workspace_path.exists() or handle.workspace_path.is_symlink():
            self._assert_removable(handle.workspace_path)
            shutil.rmtree(handle.workspace_path)
        if handle.source_repo is not None:
            # Drop the stale `.git/worktrees/<name>` registration left behind
            # when `worktree remove` failed; best effort, never raises.
            try:
                subprocess.run(
                    ["git", "worktree", "prune"],
                    cwd=handle.source_repo,
                    capture_output=True,
                    check=False,
                )
            except OSError:
                pass

    def _assert_removable(self, path: Path) -> None:
        """Refuse recursive deletion of anything outside the workspaces root.

        The check is lexical on the unresolved path and also rejects any
        symlinked component from ``.micro-eval`` downward, so a replaced
        ancestor cannot redirect the deletion to another directory.
        """
        base = self._project_root / ".micro-eval"
        root = base / "workspaces"
        if ".." in path.parts or self._project_root.resolve() != self._project_root:
            # `..` can hide a symlink component; a project root (or ancestor)
            # that no longer resolves to itself was replaced after creation.
            raise WorkspaceProviderError(f"Refusing to delete an unverifiable path: {path}")
        normalized = Path(os.path.normpath(path))
        try:
            relative = normalized.relative_to(root)
        except ValueError:
            relative = None
        if relative is None or not relative.parts:
            raise WorkspaceProviderError(
                f"Refusing to delete a path outside the workspaces root: {path}"
            )
        if base.is_symlink():
            raise WorkspaceProviderError(f"Refusing to delete through a symlinked path component: {base}")
        current = base
        for part in (Path("workspaces"), *[Path(p) for p in relative.parts]):
            current = current / part
            if current.is_symlink():
                raise WorkspaceProviderError(
                    f"Refusing to delete through a symlinked path component: {current}"
                )

    def _resolve_source_path(self, path_value: str | None) -> Path:
        source = Path(path_value) if path_value else self._project_root
        if not source.is_absolute():
            source = self._project_root / source
        source = source.resolve()
        _assert_within_root(source, self._project_root)
        if not source.exists():
            raise WorkspaceProviderError(f"Workspace source does not exist: {source}")
        if not _is_git_repo(source):
            raise WorkspaceProviderError(f"Workspace source is not a git repository: {source}")
        return source

    def _create_local_workspace_dir(self, safe_cell: str, workspace_root: Path) -> Path:
        workspace_path = workspace_root / safe_cell
        if workspace_path.exists():
            raise WorkspaceProviderError(f"Workspace path already exists: {workspace_path}")
        workspace_path.mkdir(parents=True)
        return workspace_path

    def _create_git_worktree(
        self, source_repo: Path, commit: str, safe_cell: str, workspace_root: Path
    ) -> Path:
        workspace_path = workspace_root / safe_cell
        if workspace_path.exists():
            raise WorkspaceProviderError(f"Workspace path already exists: {workspace_path}")
        workspace_path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "worktree", "add", "--detach", str(workspace_path), commit],
            cwd=source_repo,
            capture_output=True,
            text=True,
            check=True,
        )
        return workspace_path

    def _copy_files(self, workspace: WorkspaceSpec, workspace_path: Path) -> None:
        paths = workspace.files or ([workspace.path] if workspace.path else [])
        for item in paths:
            source = Path(item)
            if not source.is_absolute():
                source = self._project_root / source
            source = source.resolve()
            _assert_within_root(source, self._project_root)
            if not source.exists():
                raise WorkspaceProviderError(f"Workspace file source does not exist: {source}")
            destination = workspace_path / source.name
            if source.is_dir():
                shutil.copytree(source, destination)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)

    def _run_setup(self, setup: list[list[str]], workspace_path: Path) -> int:
        exit_code = 0
        for command in setup:
            if not command or any(not isinstance(part, str) or not part for part in command):
                raise WorkspaceProviderError("workspace setup commands must be non-empty argv lists")
            handle = WorkspaceHandle(workspace_path, self.name, IsolationLevel.logical)
            result = self.exec_command(handle, resolve_command_argv(command), timeout_s=300)
            exit_code = result.exit_code
            if exit_code != 0:
                break
        return exit_code

    def _has_non_ignored_changes(self, workspace_path: Path, *, base_commit: str | None) -> bool:
        base = base_commit or "HEAD"
        tracked = subprocess.run(
            ["git", "diff", "--quiet", base, "--"],
            cwd=workspace_path,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if tracked.returncode != 0:
            return True
        _, untracked, _ = _run_capped(
            ["git", "ls-files", "--others", "--exclude-standard", "-z"],
            cwd=workspace_path,
            byte_limit=1,
        )
        return bool(untracked)

    def _observe_git_diff(
        self, handle: WorkspaceHandle, byte_limit: int, warnings: list[str]
    ) -> WorkspaceObservation:
        excluded_paths, tracked_complete = self._tracked_exclusions(handle, byte_limit, warnings)
        # A mounted subject is engine input, not an agent change: keep it out
        # of both the tracked diff and the untracked listing (GRO-1062 §4.4).
        mount_path = handle.metadata.get("subject_mount_path")
        if mount_path:
            excluded_paths.append(mount_path)
        # A mounted ``instructions`` subject is the baseline for its own path:
        # the replacement is engine input, so that one path is diffed against
        # the mounted bytes below instead of against the base commit.
        baseline = handle.subject_baseline
        if baseline is not None:
            excluded_paths.append(baseline[0])
        pathspecs = [".", *(f":(exclude,literal){path}" for path in excluded_paths)]
        untracked_argv = ["git", "ls-files", "--others", "--exclude-standard", "-z", "--"]
        untracked_argv.extend(f":(exclude,literal){path}" for path in excluded_paths)
        base_commit = handle.metadata.get("source_commit", "HEAD")
        if tracked_complete:
            tracked_code, tracked_bytes, tracked_truncated = _run_capped(
                [
                    "git", "diff", "--no-color", "--no-ext-diff",
                    base_commit, "--", *pathspecs,
                ],
                cwd=handle.workspace_path,
                byte_limit=byte_limit,
            )
            if tracked_code != 0:
                warnings.append("observation_unavailable")
                return WorkspaceObservation(
                    workspace_type=handle.workspace_type,
                    diff_truncated=tracked_truncated,
                    warnings=tuple(_unique(warnings)),
                )
        else:
            # Without a complete old/new mode inventory, including any
            # tracked diff would fail open for an unseen symlink, submodule,
            # or special entry. Sacrifice tracked text rather than persist
            # an unsafe body; untracked processing below remains independent.
            tracked_bytes = b""
            tracked_truncated = False
            warnings.append("tracked_diff_skipped")

        diff_bytes = bytearray(tracked_bytes)
        if tracked_truncated:
            warnings.append("diff_truncated")
            # Never persist a prefix of a tracked file: the retained prefix
            # may be an incomplete secret or an unsafe over-cap body.
            diff_bytes.clear()
            warnings.append("tracked_diff_skipped")
        if tracked_complete:
            _, numstat, numstat_truncated = _run_capped(
                [
                    "git", "diff", "--numstat", "--no-ext-diff", "-z",
                    base_commit, "--", *pathspecs,
                ],
                cwd=handle.workspace_path,
                byte_limit=byte_limit,
            )
            if b"\t-\t-\t" in numstat:
                warnings.append("tracked_binary_skipped")
            if numstat_truncated:
                warnings.append("tracked_change_listing_truncated")

        _, listing, listing_truncated = _run_capped(
            untracked_argv,
            cwd=handle.workspace_path,
            byte_limit=byte_limit,
        )
        diff_truncated = tracked_truncated
        if listing_truncated:
            warnings.append("untracked_listing_truncated")
            # The final record may be a partial pathname. Do not interpret or
            # persist any untracked body when the inventory is incomplete.
            diff_truncated = True
            listing = b""

        remaining = max(0, byte_limit - len(diff_bytes))
        for raw_path in listing.split(b"\x00"):
            if not raw_path:
                continue
            relative = raw_path.decode(errors="surrogateescape")
            candidate = _safe_untracked_path(handle.workspace_path, relative, warnings)
            if candidate is None:
                continue
            try:
                file_stat = candidate.lstat()
            except OSError:
                warnings.append("untracked_file_unavailable")
                continue
            if file_stat.st_size > remaining:
                warnings.append("untracked_file_exceeds_diff_cap")
                diff_truncated = True
                continue
            try:
                data = _read_file_capped(candidate, remaining)
            except OSError:
                warnings.append("untracked_file_unavailable")
                continue
            if data is None:
                warnings.append("untracked_file_exceeds_diff_cap")
                diff_truncated = True
                continue
            if _looks_binary_file(data):
                warnings.append("untracked_binary_skipped")
                continue

            text = data.decode(errors="replace")
            generated = "".join(
                difflib.unified_diff(
                    [],
                    text.splitlines(keepends=True),
                    fromfile="/dev/null",
                    tofile=f"b/{relative}",
                )
            ).encode()
            if len(generated) > remaining:
                warnings.append("untracked_file_exceeds_diff_cap")
                diff_truncated = True
                continue
            diff_bytes.extend(generated)
            remaining -= len(generated)

        if baseline is not None:
            remaining = max(0, byte_limit - len(diff_bytes))
            generated, baseline_truncated = _baseline_diff(
                handle.workspace_path, baseline, remaining=remaining,
                read_limit=len(baseline[1]) + byte_limit, warnings=warnings,
            )
            if baseline_truncated:
                warnings.append("diff_truncated")
                diff_truncated = True
            elif generated is not None:
                diff_bytes.extend(generated)

        if len(diff_bytes) > byte_limit:
            # This is defensive: every append above is bounded, but the final
            # invariant is enforced at the Environment boundary as well.
            del diff_bytes[byte_limit:]
            diff_truncated = True
            warnings.append("diff_truncated")
        return WorkspaceObservation(
            workspace_type=handle.workspace_type,
            diff_text=bytes(diff_bytes).decode(errors="replace") or None,
            diff_truncated=diff_truncated,
            warnings=tuple(_unique(warnings)),
        )

    def _tracked_exclusions(
        self, handle: WorkspaceHandle, byte_limit: int, warnings: list[str]
    ) -> tuple[list[str], bool]:
        """Return changed tracked paths unsafe to include in a text diff."""
        tracked_modes, modes_complete = self._tracked_modes(handle, byte_limit, warnings)
        base_commit = handle.metadata.get("source_commit", "HEAD")
        _, changed, listing_truncated = _run_capped(
            ["git", "diff", "--no-renames", "--name-only", "-z", base_commit, "--"],
            cwd=handle.workspace_path,
            byte_limit=byte_limit,
        )
        if listing_truncated:
            warnings.append("tracked_change_listing_truncated")
        if not modes_complete or listing_truncated:
            return [], False

        excluded: list[str] = []
        for raw_path in changed.split(b"\x00"):
            if not raw_path:
                continue
            relative = raw_path.decode(errors="surrogateescape")
            relative_path = Path(relative)
            if relative_path.is_absolute() or ".." in relative_path.parts:
                warnings.append("tracked_path_rejected")
                continue
            modes = tracked_modes.get(relative, ())
            if not modes:
                warnings.append("tracked_mode_unavailable")
                return [], False
            old_mode, _new_mode = modes
            special_modes = [mode for mode in modes if mode not in {"000000", "100644", "100755"}]
            if special_modes:
                if "120000" in special_modes:
                    warnings.append("tracked_symlink_skipped")
                elif "160000" in special_modes:
                    warnings.append("tracked_submodule_skipped")
                else:
                    warnings.append("tracked_special_file_skipped")
                excluded.append(relative)
                continue
            if old_mode != "000000":
                warning = self._head_blob_warning(handle, relative, byte_limit)
                if warning is not None:
                    warnings.append(warning)
                    excluded.append(relative)
                    continue
            candidate = handle.workspace_path / relative_path
            try:
                file_stat = candidate.lstat()
            except FileNotFoundError:
                # A deleted file is checked through the source HEAD below.
                code, data, truncated = _run_capped(
                    ["git", "show", f"{base_commit}:{relative}"],
                    cwd=handle.workspace_path,
                    byte_limit=byte_limit,
                )
                if code == 0 and (truncated or _looks_binary_file(data)):
                    warnings.append(
                        "tracked_file_exceeds_diff_cap" if truncated else "tracked_binary_skipped"
                    )
                    excluded.append(relative)
                continue
            except OSError:
                warnings.append("tracked_path_rejected")
                excluded.append(relative)
                continue

            if candidate.is_symlink():
                warnings.append("tracked_symlink_skipped")
                excluded.append(relative)
                continue
            if file_stat.st_nlink > 1:
                warnings.append("tracked_linked_file_skipped")
                excluded.append(relative)
                continue
            if not stat.S_ISREG(file_stat.st_mode):
                warnings.append("tracked_special_file_skipped")
                excluded.append(relative)
                continue
            if file_stat.st_size > byte_limit:
                warnings.append("tracked_file_exceeds_diff_cap")
                excluded.append(relative)
                continue
            try:
                data = _read_file_capped(candidate, byte_limit)
            except OSError:
                warnings.append("tracked_file_unavailable")
                excluded.append(relative)
                continue
            if data is None:
                warnings.append("tracked_file_exceeds_diff_cap")
                excluded.append(relative)
            elif _looks_binary_file(data):
                warnings.append("tracked_binary_skipped")
                excluded.append(relative)
        return excluded, True

    def _head_blob_warning(
        self, handle: WorkspaceHandle, relative: str, byte_limit: int
    ) -> str | None:
        """Classify a HEAD blob without retaining more than the diff cap."""
        base_commit = handle.metadata.get("source_commit", "HEAD")
        code, data, truncated = _run_capped(
            ["git", "show", f"{base_commit}:{relative}"],
            cwd=handle.workspace_path,
            byte_limit=byte_limit,
        )
        if code != 0:
            return "tracked_file_unavailable"
        if truncated:
            return "tracked_file_exceeds_diff_cap"
        if _looks_binary_file(data):
            return "tracked_binary_skipped"
        return None

    def _tracked_modes(
        self, handle: WorkspaceHandle, byte_limit: int, warnings: list[str]
    ) -> tuple[dict[str, tuple[str, str]], bool]:
        """Read old/new Git modes without reading changed file bodies."""
        _, raw, truncated = _run_capped(
            [
                "git", "diff", "--no-renames", "--raw", "-z",
                handle.metadata.get("source_commit", "HEAD"), "--",
            ],
            cwd=handle.workspace_path,
            byte_limit=byte_limit,
        )
        if truncated:
            warnings.append("tracked_change_listing_truncated")
        modes: dict[str, tuple[str, str]] = {}
        records = raw.split(b"\x00")
        index = 0
        while index < len(records):
            record = records[index]
            if not record:
                index += 1
                continue
            if b"\t" in record:
                header, raw_path = record.split(b"\t", 1)
            else:
                header = record
                index += 1
                if index >= len(records):
                    break
                raw_path = records[index]
            fields = header.split()
            if len(fields) < 2:
                index += 1
                continue
            old_mode = fields[0].lstrip(b":").decode(errors="replace")
            new_mode = fields[1].decode(errors="replace")
            modes[raw_path.decode(errors="surrogateescape")] = (old_mode, new_mode)
            index += 1
        return modes, not truncated


class WorkspaceProviderError(Exception):
    """Raised when a workspace provider operation fails."""


class WorkspaceEntryExistsError(WorkspaceProviderError):
    """An exclusive workspace entry could not be created: it already exists."""


def _assert_within_root(source: Path, root: Path) -> None:
    try:
        source.relative_to(root)
    except ValueError:
        raise WorkspaceProviderError(
            f"Workspace source path escapes the project root: {source} "
            f"(project root: {root})"
        )


def _is_git_repo(path: Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=path,
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode == 0
    except FileNotFoundError:
        return False


def _resolve_git_commit(repo: Path, ref: str | None) -> str:
    """Resolve the requested ref to a commit before any worktree is created."""
    try:
        return resolve_commit(ref, repo=repo)
    except GitRefResolutionError as exc:
        # The message is fixed and carries neither the raw ref nor git
        # output; the provider layer has no channel for structured reasons.
        raise WorkspaceProviderError(str(exc)) from exc


def _run_capped(
    argv: list[str], *, cwd: Path, byte_limit: int, env: dict[str, str] | None = None,
) -> tuple[int, bytes, bool]:
    """Run a command while retaining at most *byte_limit* bytes of output."""
    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except (FileNotFoundError, OSError):
        return 127, b"", False

    selector = selectors.DefaultSelector()
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            selector.register(stream, selectors.EVENT_READ)
    retained_stdout = bytearray()
    truncated = False
    try:
        while selector.get_map():
            for key, _ in selector.select():
                data = os.read(key.fileobj.fileno(), 8192)
                if not data:
                    selector.unregister(key.fileobj)
                    key.fileobj.close()
                    continue
                if key.fileobj is proc.stdout:
                    remaining = max(0, byte_limit - len(retained_stdout))
                    if remaining:
                        retained_stdout.extend(data[:remaining])
                    if len(data) > remaining:
                        truncated = True
                # stderr is deliberately drained but never mixed into the
                # structured stdout used for diff/mode/path parsing.
    finally:
        selector.close()
    return proc.wait(), bytes(retained_stdout), truncated


def _safe_untracked_path(root: Path, relative: str, warnings: list[str]) -> Path | None:
    candidate = root / relative
    try:
        relative_path = Path(relative)
        if relative_path.is_absolute() or ".." in relative_path.parts:
            warnings.append("untracked_path_rejected")
            return None
        file_stat = candidate.lstat()
        if candidate.is_symlink():
            warnings.append("untracked_symlink_skipped")
            return None
        if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_nlink > 1:
            warnings.append("untracked_linked_file_skipped")
            return None
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root.resolve())
        return candidate
    except (OSError, ValueError):
        warnings.append("untracked_path_rejected")
        return None


# Git file modes of the baseline tree entries; the mount writes mode 0600.
_GIT_MODE_FILE = "100644"
_GIT_MODE_EXECUTABLE = "100755"


def _baseline_diff(
    root: Path, baseline: tuple[str, bytes], *, remaining: int, read_limit: int,
    warnings: list[str],
) -> tuple[bytes | None, bool]:
    """Git patch of one path against its mounted baseline bytes.

    Returns ``(patch, truncated)``; ``patch`` is ``None`` when there is no
    reportable change. The live file is read through an ``O_NOFOLLOW`` fd
    chain and identity-checked after open, so a symlink swapped in at any
    point is never followed. A symlink or special entry left by the agent is
    skipped with a warning, like any other unsafe tracked path.

    The patch itself comes from ``git diff-tree`` over two one-entry trees
    built in a throwaway bare repository, so content, mode changes, deletion
    and missing final newlines use git's own patch format, and nothing is
    written to the source repository's object store.
    """
    relative, base = baseline
    current = _read_baseline_target(root, relative, read_limit, warnings)
    if current is _TOO_LARGE:
        return None, True
    if current is _UNSAFE:
        return None, False
    if current == (base, _GIT_MODE_FILE):
        return None, False
    # Check the whole content: git only scans a prefix for NUL bytes, so a
    # binary body past that window would otherwise become a text patch.
    if _looks_binary_file(base) or (current is not None and _looks_binary_file(current[0])):
        warnings.append("tracked_binary_skipped")
        return None, False
    scratch = Path(tempfile.mkdtemp(prefix="micro-eval-baseline-diff-"))
    try:
        git_dir = scratch / "repo.git"
        env = {
            key: value for key, value in os.environ.items() if not key.startswith("GIT_")
        }
        env.update({"GIT_DIR": str(git_dir), "GIT_CONFIG_NOSYSTEM": "1"})
        try:
            subprocess.run(
                ["git", "init", "--bare", "-q", str(git_dir)],
                cwd=scratch, env=env, check=True, capture_output=True, timeout=60,
            )
            base_tree = _scratch_tree(scratch, env, relative, (base, _GIT_MODE_FILE))
            new_tree = _scratch_tree(scratch, env, relative, current)
        except (OSError, subprocess.SubprocessError):
            warnings.append("observation_unavailable")
            return None, False
        code, patch, truncated = _run_capped(
            [
                "git", "diff-tree", "-p", "--no-color", "--no-ext-diff", "--no-textconv",
                base_tree, new_tree,
            ],
            cwd=scratch, byte_limit=remaining, env=env,
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    if truncated:
        return None, True
    if code != 0:
        warnings.append("observation_unavailable")
        return None, False
    if b"\nBinary files " in b"\n" + patch:
        warnings.append("tracked_binary_skipped")
    return (patch or None), False


_UNSAFE = object()
_TOO_LARGE = object()


def _read_baseline_target(
    root: Path, relative: str, read_limit: int, warnings: list[str]
) -> tuple[bytes, str] | None | object:
    """Read ``root/relative`` without following links.

    Returns ``(bytes, git_mode)``, ``None`` when the file is gone, or
    ``_UNSAFE`` (with a warning) for a symlink, special, hard-linked or
    unreadable entry, or ``_TOO_LARGE`` when it cannot fit in the diff cap.
    """
    from micro_eval.engine.providers.remote_files import open_dir_chain

    parts = PurePosixPath(relative).parts
    try:
        fd = open_dir_chain(root)
    except WorkspaceProviderError:
        warnings.append("untracked_file_unavailable")
        return _UNSAFE
    try:
        for part in parts[:-1]:
            try:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                return None
            except OSError:
                warnings.append("tracked_special_file_skipped")
                return _UNSAFE
            os.close(fd)
            fd = child
        name = parts[-1]
        try:
            before = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        except OSError:
            warnings.append("untracked_file_unavailable")
            return _UNSAFE
        if not stat.S_ISREG(before.st_mode) or before.st_nlink > 1:
            warnings.append("tracked_special_file_skipped")
            return _UNSAFE
        if before.st_size > read_limit:
            return _TOO_LARGE
        try:
            file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except OSError:
            # ELOOP: swapped for a symlink after the stat; never followed.
            warnings.append("tracked_special_file_skipped")
            return _UNSAFE
        with os.fdopen(file_fd, "rb") as stream:
            opened = os.fstat(stream.fileno())
            if (
                (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                or not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink > 1
            ):
                warnings.append("tracked_special_file_skipped")
                return _UNSAFE
            data = stream.read(read_limit + 1)
        if len(data) > read_limit:
            return _TOO_LARGE
        # Git records only the owner execute bit.
        mode = _GIT_MODE_EXECUTABLE if opened.st_mode & stat.S_IXUSR else _GIT_MODE_FILE
        return data, mode
    finally:
        os.close(fd)


def _scratch_tree(
    scratch: Path, env: dict[str, str], relative: str, entry: tuple[bytes, str] | None
) -> str:
    """Write a tree holding only ``relative`` (or nothing) to the scratch repo.

    ``relative`` may be nested (``docs/AGENT.md``): git trees hold one path
    segment per entry, so the blob goes under the last segment and each parent
    segment wraps the tree below it, innermost first.
    """

    def mktree(listing: bytes) -> str:
        return subprocess.run(
            ["git", "mktree"],
            cwd=scratch, env=env, input=listing, check=True, capture_output=True, timeout=60,
        ).stdout.decode("ascii").strip()

    if entry is None:
        return mktree(b"")
    data, mode = entry
    blob = subprocess.run(
        ["git", "hash-object", "-w", "--no-filters", "--stdin"],
        cwd=scratch, env=env, input=data, check=True, capture_output=True, timeout=60,
    ).stdout.decode("ascii").strip()
    *parents, leaf = relative.split("/")
    tree = mktree(f"{mode} blob {blob}\t{leaf}\n".encode())
    for segment in reversed(parents):
        tree = mktree(f"040000 tree {tree}\t{segment}\n".encode())
    return tree


def _read_file_capped(path: Path, byte_limit: int) -> bytes | None:
    with path.open("rb") as stream:
        data = stream.read(max(0, byte_limit) + 1)
    return None if len(data) > byte_limit else data


def _looks_binary_file(data: bytes) -> bool:
    return b"\x00" in data


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))
