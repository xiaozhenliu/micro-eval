"""OS policy execution for local workspaces.

Seatbelt allows host reads; Bubblewrap exposes explicit read-only runtime roots.
Neither provider promises confidentiality from readable host files. Only the
current workspace and its dedicated output staging directory are host-writable.

An opt-in sandbox profile (``claude_code_shell``, see ``enable_shell_profile``)
lets Claude Code's Bash tool run. Measured on macOS Seatbelt (GRO-1236): the
tool only needs its scratch directory redirected into the cell's private
output staging area, so the fixed list of extra host-writable paths is empty.
Linux Bubblewrap was not measured.
"""

from __future__ import annotations

import asyncio
import json
import os
import platform
import shutil
import sys
import tempfile
import textwrap
from dataclasses import replace
from pathlib import Path

from micro_eval.engine.command import resolve_command_argv
from micro_eval.engine.process_runner import run_process
from micro_eval.engine.providers.base import (
    CommandResult,
    ExecutionRequest,
    IsolationLevel,
    WorkspaceHandle,
)
from micro_eval.engine.providers.git_worktree import (
    GitWorktreeProvider,
    WorkspaceProviderError,
)
from micro_eval.models.environment import WorkspaceObservation
from micro_eval.models.task import WorkspaceSpec, WorkspaceType


# Opt-in sandbox profiles. A caller requests one explicitly through
# enable_shell_profile(); nothing is derived from user input or the task file.
SHELL_PROFILE_CLAUDE_CODE = "claude_code_shell"
# codex-cli (GRO-1295): its CODEX_HOME and HOME already live in the cell's
# output staging area, which is writable, so no host path is added.
SHELL_PROFILE_CODEX_CLI = "codex_cli"
_PROFILE_METADATA_KEY = "sandbox_profile"
# Extra host-writable paths per profile, fixed in code. Empty on purpose:
# Claude Code's Bash tool works with host writes limited to the cell workspace
# and output staging, provided its scratch dir is redirected (see below).
# ~/.claude is NOT writable; adding a path here widens the sandbox and must be
# backed by a measurement recorded in the work register.
_PROFILE_EXTRA_WRITE_PATHS: dict[str, tuple[Path, ...]] = {
    SHELL_PROFILE_CLAUDE_CODE: (),
    SHELL_PROFILE_CODEX_CLI: (),
}
# Claude Code hardcodes /tmp/claude-<uid> unless this variable moves it; that
# host path is denied by the sandbox, so point it at the cell's private tmp.
_PROFILE_TMP_ENV_KEYS: dict[str, tuple[str, ...]] = {
    SHELL_PROFILE_CLAUDE_CODE: ("CLAUDE_CODE_TMPDIR",),
    SHELL_PROFILE_CODEX_CLI: (),
}
# Extra Seatbelt rules per profile. Measured 2026-10-07 (codex-cli 0.160.0,
# macOS): without them codex exits at startup with "Failed to synchronize
# managed preferences" because the sandbox denies read access to the two
# POSIX shared-memory segments of the macOS preferences service. Both rules
# are read-only IPC to system preference state; they grant no file read or
# write beyond the base profile.
_PROFILE_SEATBELT_RULES: dict[str, str] = {
    SHELL_PROFILE_CODEX_CLI: (
        '(allow ipc-posix-shm-read-data (ipc-posix-name-prefix "apple.cfprefs."))\n'
        '(allow ipc-posix-shm-read-data (ipc-posix-name "apple.shm.notification_center"))'
    ),
}


def enable_shell_profile(handle: WorkspaceHandle, profile: str = SHELL_PROFILE_CLAUDE_CODE) -> None:
    """Explicitly request an opt-in sandbox profile for an os_policy handle."""
    if profile not in _PROFILE_EXTRA_WRITE_PATHS:
        raise WorkspaceProviderError(f"unknown OS policy sandbox profile {profile!r}")
    if handle.isolation_level != IsolationLevel.os_policy:
        raise WorkspaceProviderError("sandbox profiles require an os_policy workspace")
    handle.metadata[_PROFILE_METADATA_KEY] = profile
    handle.metadata["sandbox_extra_writable_paths"] = json.dumps(
        [str(path) for path in _PROFILE_EXTRA_WRITE_PATHS[profile]]
    )


def local_os_policy_sandbox() -> str | None:
    """Name of the OS sandbox provider this host can run, or ``None``.

    Same availability rule as the providers (platform plus executable on
    PATH). Used by callers that must know before a run is queued whether
    ``os_policy`` would silently degrade to ``logical`` (WorkspaceManager).
    """
    for provider in (SeatbeltProvider, BubblewrapProvider):
        if platform.system() == provider.platform_name and shutil.which(provider.executable) is not None:
            return provider.provider_name
    return None


def _requested_profile(handle: WorkspaceHandle) -> str | None:
    profile = handle.metadata.get(_PROFILE_METADATA_KEY)
    if profile is None:
        return None
    if profile not in _PROFILE_EXTRA_WRITE_PATHS:
        raise WorkspaceProviderError(f"unknown OS policy sandbox profile {profile!r}")
    return profile


class _OsPolicyProvider:
    platform_name: str
    executable: str
    provider_name: str

    def __init__(self, project_root: Path) -> None:
        self._project_root = project_root.resolve()
        self._inner = GitWorktreeProvider(project_root)
        self._available = (
            platform.system() == self.platform_name
            and shutil.which(self.executable) is not None
        )

    @property
    def name(self) -> str:
        return self.provider_name

    @property
    def supported_levels(self) -> list[IsolationLevel]:
        return [IsolationLevel.os_policy] if self._available else []

    def create(self, spec: WorkspaceSpec, *, cell_id: str, run_id: str) -> WorkspaceHandle:
        policy = _network_policy(spec.network_policy.value if spec.network_policy else "full")
        # Workspace materialization must never run setup on the host first.
        inner = self._inner.create(
            spec.model_copy(update={"setup": []}), cell_id=cell_id, run_id=run_id,
        )
        try:
            handle = replace(
                inner,
                provider_name=self.name,
                isolation_level=IsolationLevel.os_policy,
                metadata={
                    **inner.metadata,
                    "sandbox_type": self.name,
                    "network_policy": policy,
                    "network_policy_requested": policy,
                    "network_policy_effective": policy,
                    "filesystem_read_boundary": (
                        "host-readable-files" if self.name == "seatbelt" else
                        json.dumps([str(path) for path in _runtime_roots(self._project_root)])
                    ),
                },
            )
            if spec.setup:
                # The async lifecycle runs setup after preparing output. This
                # synchronous compatibility path has no output directory yet.
                with tempfile.TemporaryDirectory(prefix=".micro-eval-tmp-", dir=handle.workspace_path) as tmp:
                    env = {key: value for key, value in os.environ.items()
                           if key in GitWorktreeProvider.SETUP_ENV_KEYS}
                    env.update({"TMPDIR": tmp, "TEMP": tmp, "TMP": tmp})
                    for command in spec.setup:
                        result = self.exec_command(handle, resolve_command_argv(command), env=env)
                        handle.setup_exit_code = result.exit_code
                        if result.exit_code:
                            break
                if (spec.type == WorkspaceType.git_repo and self._inner._has_non_ignored_changes(
                    handle.workspace_path, base_commit=handle.metadata.get("source_commit"),
                )):
                    handle.metadata["setup_modified"] = "true"
            return handle
        except BaseException:
            self._inner.cleanup(inner)
            raise

    async def execute(self, handle: WorkspaceHandle, request: ExecutionRequest) -> CommandResult:
        if not request.argv or not all(isinstance(arg, str) and arg for arg in request.argv):
            raise ValueError("exec_command requires a non-empty argv list of non-empty strings")
        policy = _network_policy(handle.metadata.get("network_policy", "full"))
        output_path = _output_path(handle)
        cwd = request.cwd or handle.workspace_path
        profile = _requested_profile(handle)
        extra: tuple[Path, ...] = ()
        if profile is not None:
            if output_path is None:
                raise WorkspaceProviderError("sandbox profile requires the cell output staging directory")
            extra = _PROFILE_EXTRA_WRITE_PATHS[profile]
            tmp = str(output_path / ".tmp")
            request = replace(request, env={
                **(request.env or {}), **{key: tmp for key in _PROFILE_TMP_ENV_KEYS[profile]},
            })
        extra_read = _executable_read_roots(request.argv[0], request.env, cwd)
        recorded = handle.metadata.get("filesystem_read_boundary")
        if extra_read and self.name == "bubblewrap" and recorded is not None:
            handle.metadata["filesystem_read_boundary"] = json.dumps(
                sorted({*json.loads(recorded), *(str(path) for path in extra_read)}),
            )
        argv = self._wrap(
            handle.workspace_path, policy, request.argv, output_path, cwd=cwd, extra_write=extra,
            extra_rules=_PROFILE_SEATBELT_RULES.get(profile or "", ""), extra_read=extra_read,
        )
        return await run_process(replace(request, argv=argv, cwd=cwd))

    def _wrap(
        self, workspace: Path, policy: str, argv: list[str], output: Path | None, *, cwd: Path,
        extra_write: tuple[Path, ...] = (), extra_rules: str = "", extra_read: tuple[Path, ...] = (),
    ) -> list[str]:
        raise NotImplementedError

    def exec_command(
        self, handle: WorkspaceHandle, argv: list[str], *,
        env: dict[str, str] | None = None, timeout_s: float | None = None,
    ) -> CommandResult:
        if env is None:
            env = {key: value for key, value in os.environ.items()
                   if key in GitWorktreeProvider.SETUP_ENV_KEYS}
        return asyncio.run(self.execute(handle, ExecutionRequest(
            argv=argv, cwd=handle.workspace_path, env=env, timeout_s=timeout_s,
        )))

    def collect_artifacts(self, handle: WorkspaceHandle) -> list:
        """Legacy compatibility shim; Environment no longer creates artifacts."""
        return self._inner.collect_artifacts(handle)

    def collect_diff(self, handle: WorkspaceHandle) -> str | None:
        return self._inner.collect_diff(handle)

    def observe_final(self, handle: WorkspaceHandle, *, byte_limit: int) -> WorkspaceObservation:
        return self._inner.observe_final(handle, byte_limit=byte_limit)

    def snapshot(self, handle: WorkspaceHandle) -> str:
        return self._inner.snapshot(handle)

    def restore(self, handle: WorkspaceHandle, snap: str) -> None:
        raise NotImplementedError(f"restore not supported for {self.name} provider")

    def cleanup(self, handle: WorkspaceHandle) -> None:
        self._inner.cleanup(handle)


class SeatbeltProvider(_OsPolicyProvider):
    """macOS sandbox-exec filesystem-write and network restrictions."""

    platform_name = "Darwin"
    executable = "sandbox-exec"
    provider_name = "seatbelt"

    def _wrap(
        self, workspace: Path, policy: str, argv: list[str], output: Path | None, *, cwd: Path,
        extra_write: tuple[Path, ...] = (), extra_rules: str = "",
        extra_read: tuple[Path, ...] = (),
    ) -> list[str]:
        profile = _build_seatbelt_profile(
            workspace, policy, output, extra_write_paths=extra_write, extra_rules=extra_rules,
        )
        return ["sandbox-exec", "-p", profile, *argv]


class BubblewrapProvider(_OsPolicyProvider):
    """Linux Bubblewrap filesystem mounts and network namespace restrictions."""

    platform_name = "Linux"
    executable = "bwrap"
    provider_name = "bubblewrap"

    def _wrap(
        self, workspace: Path, policy: str, argv: list[str], output: Path | None, *, cwd: Path,
        extra_write: tuple[Path, ...] = (), extra_rules: str = "",
        extra_read: tuple[Path, ...] = (),
    ) -> list[str]:
        # Seatbelt-only rules; bubblewrap has no equivalent and needs none.
        return _build_bwrap_argv(
            workspace, policy, argv, output, project_root=self._project_root, cwd=cwd,
            extra_write_paths=extra_write, extra_read_paths=extra_read,
        )


def _network_policy(policy: str) -> str:
    if policy not in {"full", "none"}:
        raise WorkspaceProviderError(
            f"OS policy network mode {policy!r} is unsupported; use full or none. "
            "allowlist requires explicit rules and is not implemented."
        )
    return policy


def _output_path(handle: WorkspaceHandle) -> Path | None:
    value = handle.metadata.get("output_path")
    if value is None:
        return None
    path = Path(value)
    if (path.is_symlink() or path.resolve().parent != handle.workspace_path.resolve().parent
            or not path.name.startswith(".micro-eval-io-") or not path.is_dir()):
        raise WorkspaceProviderError("OS policy output staging must be a dedicated workspace sibling")
    return path.resolve()


def _seatbelt_string(path: Path) -> str:
    return str(path).replace("\\", "\\\\").replace('"', '\\"')


def _build_seatbelt_profile(
    workspace_path: Path, network_policy: str, output_path: Path | None = None,
    *, extra_write_paths: tuple[Path, ...] = (), extra_rules: str = "",
) -> str:
    """Allow host reads, but grant host writes only to these exact subtrees."""
    policy = _network_policy(network_policy)
    paths = [workspace_path, *([output_path] if output_path is not None else []), *extra_write_paths]
    write_rules = "\n".join(
        f'(allow file-write* (subpath "{_seatbelt_string(path)}"))' for path in paths
    )
    network_rule = "(allow network*)" if policy == "full" else "(deny network*)"
    # Empty for every profile without extra rules: the default output stays
    # byte-identical.
    rules_block = f"\n{extra_rules}" if extra_rules else ""
    return textwrap.dedent(f"""\
        (version 1)
        (deny default)
        (allow process*)
        (allow sysctl*)
        (allow mach*)
        (allow signal)
        (allow file-read*)
        {write_rules}
        (allow file-write-data (literal "/dev/null"))
        (allow file-write-data (literal "/dev/dtracehelper"))
        {network_rule}{rules_block}
    """)


def _runtime_roots(project_root: Path | None) -> list[Path]:
    """Read-only roots needed by system tools, host Python, venv and project code.

    A venv interpreter can point into a uv/pyenv installation outside /usr; both
    its logical prefix and resolved installation must remain executable. These
    mounts grant read access, never host write access, and are recorded in the
    provider handle instead of claiming a confidentiality boundary.
    """
    candidates = [Path(path) for path in ("/usr", "/bin", "/lib", "/lib64", "/etc")]
    candidates.extend([
        Path(sys.prefix), Path(sys.base_prefix), Path(sys.executable).resolve().parent.parent,
        Path(__file__).resolve().parents[3],
    ])
    # A managed venv can target a stable alias rather than the versioned
    # installation. Expose the alias only when it names an already allowed
    # runtime root, and preserve argv[0] so Python keeps its venv packages.
    base_executable = getattr(sys, "_base_executable", None) or sys.executable
    base_alias = Path(base_executable).absolute().parent.parent
    if base_alias.resolve() in {path.resolve() for path in candidates if path.exists()}:
        candidates.append(base_alias)
    if project_root is not None:
        candidates.append(project_root)
    return sorted({path.absolute() for path in candidates if path.exists()}, key=lambda p: (len(p.parts), str(p)))


def _executable_read_roots(executable: str, env: dict[str, str] | None, cwd: Path) -> tuple[Path, ...]:
    """Read-only install roots that let ``executable`` start under Bubblewrap.

    A CLI installed under nvm, npm-global, ~/.local or linuxbrew keeps its
    interpreter and package files beside its bin directory, so the install
    prefix (the bin directory's parent) is exposed read-only. HOME, / and
    their ancestors are never exposed this way: the bin directory, or else
    the file itself, is used instead. The symlink target gets the same rule.
    A relative command or a hit through a relative or empty PATH entry adds
    nothing: it lives under the cell cwd, which is already mounted.
    shortcut: a shebang interpreter outside these roots is not followed; add
    that when a real CLI needs it.
    """
    if os.sep in executable:
        # A relative command lives under the cell cwd, which is already mounted.
        found = shutil.which(executable) if os.path.isabs(executable) else None
    else:
        search = (os.environ if env is None else env).get("PATH") or os.defpath
        found = None
        for entry in search.split(os.pathsep):
            # Mirror the cell's lookup: relative and empty entries mean its cwd, not the host cwd.
            hit = shutil.which(executable, path=str(cwd / entry) if entry else str(cwd))
            if hit is not None:
                if not os.path.isabs(entry):
                    return ()  # found under the already-mounted cell cwd
                found = hit
                break
    if found is None:
        return ()
    home = Path.home().resolve()
    too_broad = {home, *home.parents}
    roots: list[Path] = []
    exe = Path(found).absolute()
    for candidate in (exe, exe.resolve()):
        root = next(
            (path for path in (candidate.parent.parent, candidate.parent, candidate)
             if path.resolve() not in too_broad),
            None,
        )
        if root is not None and root not in roots:
            roots.append(root)
    return tuple(roots)


def _build_bwrap_argv(
    workspace_path: Path, network_policy: str, inner_argv: list[str],
    output_path: Path | None = None, *, project_root: Path | None = None, cwd: Path | None = None,
    extra_write_paths: tuple[Path, ...] = (), extra_read_paths: tuple[Path, ...] = (),
) -> list[str]:
    """Mount runtime read-only before the two narrowly writable cell paths."""
    policy = _network_policy(network_policy)
    # Hide host processes: a shared /proc can otherwise expose their root
    # filesystem views through /proc/<pid>/root despite read-only mounts.
    argv = ["bwrap", "--die-with-parent", "--unshare-pid"]
    # Anonymous /tmp is private to this invocation, never the host's /tmp.
    argv.extend(["--tmpfs", "/tmp"])
    runtime = _runtime_roots(project_root)
    for path in runtime:
        argv.extend(["--ro-bind", str(path), str(path)])
    for path in extra_read_paths:
        if not any(path.is_relative_to(root) for root in runtime):
            argv.extend(["--ro-bind", str(path), str(path)])
    argv.extend(["--proc", "/proc", "--dev", "/dev"])
    for path in [workspace_path, *([output_path] if output_path is not None else []), *extra_write_paths]:
        argv.extend(["--bind", str(path), str(path)])
    argv.extend(["--chdir", str(cwd or workspace_path)])
    if policy == "none":
        argv.append("--unshare-net")
    argv.extend(["--", *inner_argv])
    return argv
