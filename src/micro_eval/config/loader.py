"""Configuration and task loading for micro-eval projects."""

from __future__ import annotations

import functools
import os
import re
import shlex
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import IO, Any

import yaml
from pydantic import ValidationError

from micro_eval.config.matrix import MATRIX_KEYS, MatrixError, column_error_field, expand_matrix
from micro_eval.engine.git_refs import INVALID_GIT_REF_HINT
from micro_eval.harness.catalog import is_derived
from micro_eval.models.configuration import (
    AgentSpec,
    ComponentFieldError,
    ConfigurationSpec,
    EvaluationContract,
    Guardrails,
    MAX_REPETITIONS,
    SubjectSpec,
    JudgeConfig,
    InputMode,
    OutputMode,
    ProjectConfigV2,
    ProjectDefaults,
    TraceConfig,
)
from micro_eval.models.column_environment import EnvironmentSpec, ResourceLimits
from micro_eval.models.ids import canonical_digest, sha256_text
from micro_eval.models.task import ExpectationSpec, RubricSpec, TaskSpec, WorkspaceSpec


class ConfigError(Exception):
    """Raised when configuration is invalid or missing.

    ``reason`` carries a stable machine-readable cause when the error maps
    to a user-actionable fix (e.g. ``invalid_git_ref`` for a workspace ref
    that does not resolve to a commit); it is ``None`` for generic errors.
    ``field`` is the dotted path of the offending field inside its entry
    (``params``, ``agent.command``) when known; the configuration preview
    turns it into a field path such as ``configurations[1].params``.
    """

    def __init__(self, message: str, *, reason: str | None = None, field: str | None = None) -> None:
        self.reason = reason
        self.field = field
        super().__init__(message)


def config_error_hint(error: ConfigError) -> str:
    """Fixed actionable hint for a known structured ``ConfigError`` reason.

    Empty string for generic errors; callers append it to the message on
    CLI output paths only.
    """
    return INVALID_GIT_REF_HINT if error.reason == "invalid_git_ref" else ""


# Pydantic echoes the offending value (``input_value=...``) in validation
# errors; strip it here so no local CLI error surface repeats raw task or
# configuration input (the Team Server strips it again in _safe_detail).
_INPUT_VALUE_RE = re.compile(r"input_value=[^\n]*")
_VALUE_ERROR_PREFIX_RE = re.compile(r"^Value error, ")


def _sanitize_validation_message(exc: BaseException) -> str:
    return _INPUT_VALUE_RE.sub("input_value=<omitted>", str(exc))


ProjectConfig = ProjectConfigV2

# Stable marker for the derived skills_profile deprecation warnings. The
# warning text itself must stay byte-compatible with pre-marker releases for
# CLI output; only this marker's substring is load-bearing for digests.
SKILLS_PROFILE_DEPRECATED_MARKER = "skills_profile is deprecated and is not delivered to the agent"


def load_config(path: Path | str, *, strict_paths: bool = False) -> ProjectConfigV2:
    """Load canonical or legacy project configuration from eval.yaml.

    With ``strict_paths`` (Team Server) the file is opened with ``O_NOFOLLOW``
    and must be a single-link regular file, so a symlink or hard link swapped
    in after any earlier check still cannot pull content from outside the
    workspace (round-7 review, 2026-09-13).
    """
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}")

    raw = _load_yaml_mapping(path, nofollow=strict_paths)
    return parse_config_mapping(raw, str(path))


# Mappings whose keys are user text, never echoed in an error path.
_FREE_FORM_KEYS = frozenset({"params", "env", "parameters", "skills_profile", "metadata"})
UNENCODABLE_TEXT_MESSAGE = "text is not valid Unicode (unpaired surrogate)"


def unencodable_text_path(value: Any, path: str = "") -> str | None:
    """Path of the first key or string that cannot be encoded as UTF-8, else ``None``.

    JSON input (drafts, editor requests, YAML escapes) can carry unpaired
    surrogates that no file can hold and that break digests later. The path
    only names schema fields and list positions: any other key (unknown,
    free-form, possibly a pasted secret) stops the path at its parent, so the
    path is safe to show unredacted. YAML alias cycles are visited once.
    """
    return _find_unencodable(value, path, set())


def _find_unencodable(value: Any, path: str, seen: set[int]) -> str | None:
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return path
        return None
    if not isinstance(value, (Mapping, list)):
        return None
    if id(value) in seen:
        return None
    seen.add(id(value))
    if isinstance(value, list):
        for index, item in enumerate(value):
            found = _find_unencodable(item, f"{path}[{index}]", seen)
            if found is not None:
                return found
        return None
    free_form = re.sub(r"\[\d+\]$", "", path.rsplit(".", 1)[-1]) in _FREE_FORM_KEYS
    for key, item in value.items():
        if free_form or not isinstance(key, str) or key not in _path_keys():
            if _find_unencodable(key, "", seen) is not None or _find_unencodable(item, "", seen) is not None:
                return path
            continue
        found = _find_unencodable(item, f"{path}.{key}" if path else key, seen)
        if found is not None:
            return found
    return None


@functools.cache
def _path_keys() -> frozenset[str]:
    """Schema field names that may appear in an unencodable-text error path."""
    names: set[str] = {"configurations", "matrix", "baseline", "candidate", "tasks", "tasks_dir", "secrets"}
    names.update(MATRIX_KEYS)
    for model in (
        ProjectConfigV2, ProjectDefaults, ConfigurationSpec, AgentSpec, SubjectSpec, EvaluationContract,
        Guardrails, EnvironmentSpec, ResourceLimits,
    ):
        names.update(model.model_fields)
    return frozenset(names)


def parse_config_mapping(raw: dict[str, Any], source: str) -> ProjectConfigV2:
    """Parse an already-loaded eval.yaml document into a project config.

    The single parse path shared by ``load_config`` (file) and the
    configuration preview (draft JSON), so both accept and reject exactly the
    same documents. ``source`` only labels error messages.
    """
    bad_text = unencodable_text_path(raw)
    if bad_text is not None:
        raise ConfigError(UNENCODABLE_TEXT_MESSAGE, field=bad_text or None)
    expanded = matrix_specs(raw) if "matrix" in raw else None
    try:
        if expanded is not None:
            config = _parse_canonical_config(raw, expanded)
        elif "configurations" in raw:
            config = _parse_canonical_config(raw)
        else:
            config = _parse_legacy_config(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(
            f"Config validation error in {source}: {_sanitize_validation_message(exc)}"
        ) from exc

    hash_material: dict[str, Any] = {
        "project_name": config.project_name,
        "description": config.description,
        "configurations": [_configuration_hash_material(spec) for spec in config.configurations],
        "tasks": config.tasks,
        "tasks_dir": config.tasks_dir,
        "guardrails": config.guardrails,
        "evaluation": _evaluation_hash_material(config.evaluation),
        "trace": config.trace,
        "judge": config.judge,
    }
    if config.defaults is not None:
        # Only when declared, so a project without defaults keeps its hash.
        hash_material["defaults"] = config.defaults.model_dump(mode="json", exclude_none=True)
    config.config_hash = canonical_digest(hash_material)
    return config


def matrix_specs(raw: dict[str, Any]) -> list[ConfigurationSpec]:
    """The columns a ``matrix:`` section expands to (GRO-1286).

    The expanded entries go through the normal column parser, so the project
    is identical to one that spelled the columns out by hand; ``matrix`` is
    not part of ``config_hash`` for the same reason.
    """
    if "configurations" in raw:
        raise ConfigError("matrix and configurations cannot both be set in one config", field="matrix")
    if "baseline" in raw or "candidate" in raw:
        raise ConfigError("matrix cannot be combined with the legacy baseline/candidate layout", field="matrix")
    return matrix_configurations(raw["matrix"])


def matrix_configurations(matrix: Any) -> list[ConfigurationSpec]:
    """Expand and parse a ``matrix:`` value into configuration specs."""
    try:
        columns = expand_matrix(matrix)
    except MatrixError as exc:
        raise ConfigError(str(exc), field=exc.field) from None
    specs: list[ConfigurationSpec] = []
    for column in columns:
        try:
            specs.append(_parse_configuration(column.item))
        except ConfigError as exc:
            field = column_error_field(exc.field, column.origin)
            raise ConfigError(f"{field}: {exc}", field=field) from None
        except ValidationError as exc:
            detail = "; ".join(
                f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}"
                for err in exc.errors(include_input=False, include_url=False, include_context=False)
            )
            raise ConfigError(
                f"matrix column '{column.item['id']}': {detail}", field="matrix"
            ) from None
    return specs


def _evaluation_hash_material(evaluation: EvaluationContract) -> dict[str, Any]:
    """Hash input for the evaluation contract inside ``config_hash``.

    ``tested_dimensions`` is omitted while empty so a config that does not
    declare it keeps its pre-GRO-1282 ``config_hash``.
    """
    data = evaluation.model_dump(mode="json")
    if evaluation.budget_limit_usd is None:
        # "No limit" hashes the same however it was spelled (absent, {}, null).
        data["budget"] = None
    if not data.get("tested_dimensions"):
        data.pop("tested_dimensions", None)
    return data


def _configuration_hash_material(spec: ConfigurationSpec) -> dict[str, Any]:
    """Hash input for one configuration inside ``config_hash``.

    Mirrors the historical full ``model_dump`` payload, except the
    ``subject`` key is omitted when no subject is declared, so a
    configuration without a subject keeps its pre-subject ``config_hash``
    (decision R4).
    """
    data = spec.model_dump(mode="json")
    if spec.subject is None:
        data.pop("subject", None)
    # Same rule for the component fields (GRO-1285): absent for an argv-style
    # column, so its config_hash is unchanged.
    if spec.harness is None:
        data.pop("harness", None)
    if spec.model is None:
        data.pop("model", None)
    if not spec.params:
        data.pop("params", None)
    # Same rule for the column-level environment (GRO-1292).
    if spec.environment is None:
        data.pop("environment", None)
    # Same rule for ``mount`` (GRO-1296); the legacy-equivalent form is neutral.
    mount = spec.mount_for_digest()
    if mount is None:
        data.pop("mount", None)
    else:
        data["mount"] = mount
    return data


def _reject_link(path: Path, what: str) -> None:
    """Task inputs must be plain files inside the project: a symlink or a
    multi-link file could pull content from outside the project boundary."""
    if path.is_symlink():
        raise ConfigError(f"{what} must not be a symlink: {path.name}")
    try:
        if path.is_file() and path.stat().st_nlink > 1:
            raise ConfigError(f"{what} must not have multiple hard links: {path.name}")
    except OSError as exc:
        raise ConfigError(f"{what} cannot be inspected: {path.name}") from exc


def load_tasks(tasks_dir: Path | str) -> list[TaskSpec]:
    """Load all task YAML files from a directory."""
    tasks_dir = Path(tasks_dir)
    if not tasks_dir.exists():
        raise ConfigError(f"Tasks directory not found: {tasks_dir}")
    _reject_link(tasks_dir, "Tasks directory")

    tasks: list[TaskSpec] = []
    for task_file in sorted(tasks_dir.glob("*.yaml")):
        tasks.append(load_task(task_file))
    return tasks


def load_task(path: Path | str) -> TaskSpec:
    """Load one canonical task file."""
    path = Path(path)
    _reject_link(path, "Task file")
    with _open_plain_file(path) as handle:
        text = handle.read()
    return _parse_task_text(text, path)


def _parse_task_text(text: str, path: Path) -> TaskSpec:
    """Parse task YAML already read into memory; the revision hashes the
    same text, so no second (path-based) read ever happens."""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path.name}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"Task file must be a YAML mapping: {path.name}")
    try:
        return _parse_task(raw, path, source_text=text)
    except (TypeError, ValueError) as exc:
        raise ConfigError(
            f"Task validation error in {path.name}: {_sanitize_validation_message(exc)}"
        ) from exc


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)


def _strict_parts(raw: str, what: str) -> list[str]:
    parts = raw.split("/")
    if raw.startswith("/") or any(part in ("", ".", "..") for part in parts):
        # The offending value is not echoed: it may be an absolute path.
        raise ConfigError(f"{what} must be a relative path inside the project (no leading '/', '.', '..')")
    if parts[0] == ".micro-eval":
        raise ConfigError(f"{what} must not point into the .micro-eval runtime directory")
    return parts


def _open_dir_below(base: Path, parts: list[str], what: str) -> int:
    """Open ``base/parts...`` one component at a time with ``O_NOFOLLOW``.

    Returns a directory fd the caller closes. Used by the strict (Team
    Server) loader so an intermediate directory swapped for a symlink after
    any earlier check is still refused (round-8 review, 2026-09-13).
    """
    try:
        fd = os.open(str(base), _DIR_FLAGS)
    except OSError as exc:
        raise ConfigError("project directory cannot be opened") from exc
    try:
        for part in parts:
            try:
                next_fd = os.open(part, _DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                raise ConfigError(f"{what} not found: {part}") from None
            except OSError as exc:
                raise ConfigError(f"{what} must not pass through a symlink: {part}") from exc
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def _read_file_at(dfd: int, name: str, what: str) -> str:
    try:
        fd = os.open(name, _FILE_FLAGS, dir_fd=dfd)
    except FileNotFoundError:
        raise ConfigError(f"{what} not found: {name}") from None
    except OSError as exc:
        raise ConfigError(f"{what} must be a plain file (no symlink or hard link): {name}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ConfigError(f"{what} must be a plain file (no symlink or hard link): {name}")
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            return handle.read()
    finally:
        if fd != -1:
            os.close(fd)


def _load_task_paths_strict(base: Path, config: ProjectConfigV2) -> list[TaskSpec]:
    if config.tasks:
        tasks: list[TaskSpec] = []
        for task_path in config.tasks:
            if not isinstance(task_path, str) or not task_path:
                raise ConfigError("task path must be a non-empty relative path")
            parts = _strict_parts(task_path, "task path")
            dfd = _open_dir_below(base, parts[:-1], "task path")
            try:
                text = _read_file_at(dfd, parts[-1], "Task file")
            finally:
                os.close(dfd)
            tasks.append(_parse_task_text(text, Path(task_path)))
        return tasks
    if not isinstance(config.tasks_dir, str) or not config.tasks_dir:
        raise ConfigError("tasks_dir must be a non-empty relative path")
    parts = _strict_parts(config.tasks_dir, "tasks_dir")
    dfd = _open_dir_below(base, parts, "tasks_dir")
    try:
        names = sorted(name for name in os.listdir(dfd) if name.endswith(".yaml"))
        return [_parse_task_text(_read_file_at(dfd, name, "Task file"), Path(name)) for name in names]
    finally:
        os.close(dfd)


def _project_relative(base: Path, raw: str, what: str, *, strict: bool) -> Path:
    """Resolve a project-relative reference without following symlinks.

    Always refuses a symlink on any component below ``base``. With
    ``strict`` (used by the Team Server, where the workspace directory is
    the trust boundary) it also refuses absolute paths and ``..`` segments;
    local projects may keep layouts such as ``../tasks/x.yaml`` relative to
    a config file that lives in a subdirectory (round-5 review, 2026-09-12).
    """
    if not isinstance(raw, str) or not raw:
        raise ConfigError(f"{what} must be a non-empty relative path")
    candidate = Path(raw)
    if strict and (candidate.is_absolute() or any(part in ("..", "") for part in raw.split("/"))):
        raise ConfigError(f"{what} must be a relative path inside the project: {raw}")
    current = base
    for part in candidate.parts:
        current = current / part
        if current.is_symlink():
            raise ConfigError(f"{what} must not pass through a symlink: {raw}")
    return current


def load_task_paths(
    config_path: Path | str, config: ProjectConfigV2, *, strict_paths: bool = False
) -> list[TaskSpec]:
    """Load task files referenced by canonical tasks or legacy tasks_dir.

    ``strict_paths`` confines every reference to the config's directory (no
    absolute paths, no ``..``); the Team Server passes it because the
    workspace directory is the trust boundary there.
    """
    base = Path(config_path).parent
    _reject_duplicate_task_files(base, config, strict=strict_paths)
    if strict_paths:
        return _load_task_paths_strict(base, config)
    if config.tasks:
        return [
            load_task(_project_relative(base, task_path, "task path", strict=False))
            for task_path in config.tasks
        ]
    return load_tasks(_project_relative(base, config.tasks_dir, "tasks_dir", strict=False))


def _reject_duplicate_task_files(
    base: Path, config: ProjectConfigV2, *, strict: bool
) -> None:
    """Refuse a ``tasks`` list that names one real file more than once.

    Compares file identity (device + inode), so spelling variants of one path
    (``./`` segments, case-insensitive file systems, ``..`` detours) are caught
    even when the task declares no explicit id. Entries that cannot be
    inspected are skipped here; the loaders report them with their own errors.
    Only the listed paths are reported, never file content. With ``strict``
    (Team Server) an entry is only inspected when it is a safe relative path
    reached through no symlink, so this check cannot probe files outside the
    workspace; unsafe entries are left to the strict loader's own error.
    """
    seen: dict[tuple[int, int], str] = {}
    for task_path in config.tasks or ():
        if not isinstance(task_path, str) or not task_path:
            continue
        try:
            if strict:
                key = _strict_file_identity(base, task_path)
            else:
                info = os.stat(base / task_path)
                key = (info.st_dev, info.st_ino)
        except (OSError, ValueError, ConfigError):
            continue
        if key in seen:
            from micro_eval.engine.subjects import build_subject_redactor

            message = (
                f"duplicate task in one run: {task_path} is the same file as {seen[key]}; "
                "list each task once (use repetitions to run a task more than once)"
            )
            raise ConfigError(
                build_subject_redactor(config.configurations).redact(message),
                reason="duplicate_task_id",
            )
        seen[key] = task_path


def _strict_file_identity(base: Path, raw: str) -> tuple[int, int]:
    """Identity of a workspace file reached without following any symlink.

    Walks ``base`` with ``O_NOFOLLOW`` descriptors (the same chain the strict
    loader uses), so the check cannot be steered to files outside the
    workspace by a path or directory swapped for a symlink.
    """
    parts = _strict_parts(raw, "task path")
    dfd = _open_dir_below(base, parts[:-1], "task path")
    try:
        fd = os.open(parts[-1], _FILE_FLAGS, dir_fd=dfd)
    finally:
        os.close(dfd)
    try:
        info = os.fstat(fd)
    finally:
        os.close(fd)
    return (info.st_dev, info.st_ino)


def _open_plain_file(path: Path) -> IO[str]:
    """Open ``path`` for reading without following a final symlink.

    The descriptor is checked to be a regular file with a single hard link
    before any content is read, closing the gap between a path-based check
    and the actual ``open``.
    """
    # O_NONBLOCK so a FIFO cannot block the open; fstat rejects it below.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError:
        raise ConfigError(f"File not found: {path.name}") from None
    except OSError as exc:
        # ELOOP: the final component is a symlink.
        raise ConfigError(f"{path.name} must be a plain file (no symlink or hard link)") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ConfigError(f"{path.name} must be a plain file (no symlink or hard link)")
        return os.fdopen(fd, "r", encoding="utf-8")
    except BaseException:
        os.close(fd)
        raise


def _load_yaml_mapping(path: Path, *, nofollow: bool = False) -> dict[str, Any]:
    try:
        handle = _open_plain_file(path) if nofollow else open(path)
        with handle as file:
            raw = yaml.safe_load(file)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError(f"Config must be a YAML mapping, got {type(raw).__name__}")
    return raw


def _tasks_list(raw: dict[str, Any]) -> list[str]:
    if "tasks" not in raw:
        return []
    field = raw["tasks"]
    if not isinstance(field, list):
        # An explicit ``tasks: null`` is a mistake, not "use tasks_dir".
        raise ConfigError("tasks must be a list of task paths", field="tasks")
    return list(field)


def _parse_canonical_config(
    raw: dict[str, Any], expanded: list[ConfigurationSpec] | None = None
) -> ProjectConfigV2:
    if expanded is not None:
        configurations = expanded
    else:
        configurations_raw = raw.get("configurations")
        if not isinstance(configurations_raw, list):
            raise ConfigError("canonical config requires configurations[]")
        configurations = [_parse_configuration(item) for item in configurations_raw]
    guardrails_raw = guardrails_mapping(raw)

    # skills_profile is deprecated: it is accepted (and keeps participating
    # in the configuration digest) but nothing is delivered to the agent;
    # non-empty values get a migration warning pointing at `subject`. The
    # marker below identifies these derived warnings so admission digests
    # can exclude them without string-drift (GRO-1062 review finding 5).
    migration_warnings = [
        f"configuration '{spec.id}': {SKILLS_PROFILE_DEPRECATED_MARKER}; "
        "declare subject: {kind: skill, path: ...} instead"
        for spec in configurations
        if spec.skills_profile
    ]

    return ProjectConfigV2(
        project_name=raw.get("project_name", "unnamed"),
        description=raw.get("description", ""),
        defaults=raw.get("defaults"),
        configurations=configurations,
        tasks=_tasks_list(raw),
        tasks_dir=raw.get("tasks_dir", "tasks"),
        output_dir=raw.get("output_dir", ".micro-eval/runs"),
        guardrails=Guardrails(**guardrails_raw),
        evaluation=_parse_evaluation(raw.get("evaluation", {}) or {}),
        trace=TraceConfig(**(raw.get("trace", {}) or {})),
        judge=JudgeConfig(**(raw.get("judge", {}) or {})),
        migration_warnings=migration_warnings + _budget_migration_warnings(raw.get("evaluation")),
    )


def _parse_evaluation(data: Any) -> EvaluationContract:
    """Build the contract; a bad ``evaluation.budget`` is a field-level config error.

    The message is the model's fixed text: it never echoes the authored value.
    """
    try:
        return EvaluationContract(**data)
    except ValidationError as exc:
        for error in exc.errors(include_input=False, include_url=False, include_context=False):
            loc = error.get("loc", ())
            if loc and loc[0] == "budget":
                message = _VALUE_ERROR_PREFIX_RE.sub("", error.get("msg", ""))
                field = ".".join(["evaluation", *(str(part) for part in loc)])
                raise ConfigError(message, field=field) from exc
        raise


def _budget_migration_warnings(evaluation: Any) -> list[str]:
    """Warn about ``evaluation.budget`` keys v1 does not read, without naming them."""
    budget = evaluation.get("budget") if isinstance(evaluation, dict) else None
    if not isinstance(budget, dict):
        return []
    unknown = [key for key in budget if key != "budget_usd"]
    if not unknown:
        return []
    return [
        f"evaluation.budget has {len(unknown)} unsupported "
        f"{'key' if len(unknown) == 1 else 'keys'} that {'is' if len(unknown) == 1 else 'are'} ignored; "
        "only budget_usd is read"
    ]


def guardrails_mapping(raw: dict[str, Any]) -> dict[str, Any]:
    """The ``guardrails`` mapping, with the top-level ``timeout_s`` folded in."""
    guardrails_raw = raw.get("guardrails", {}) or {}
    if "timeout_s" in raw and "timeout_s" not in guardrails_raw:
        guardrails_raw = {**guardrails_raw, "timeout_s": raw["timeout_s"]}
    return guardrails_raw


def _parse_legacy_config(raw: dict[str, Any]) -> ProjectConfigV2:
    warnings = [
        "legacy baseline/candidate config converted to canonical configurations[]"
    ]
    timeout = float(raw.get("timeout_s", 300.0))
    baseline = _parse_legacy_agent(raw.get("baseline", {}), "baseline", timeout)
    candidate = _parse_legacy_agent(raw.get("candidate", {}), "candidate", timeout)
    return ProjectConfigV2(
        project_name=raw.get("project_name", "unnamed"),
        description=raw.get("description", ""),
        configurations=[baseline, candidate],
        tasks_dir=raw.get("tasks_dir", "tasks"),
        output_dir=raw.get("output_dir", ".micro-eval/runs"),
        guardrails=Guardrails(
            max_concurrency=2 if raw.get("parallel", True) else 1,
            timeout_s=timeout,
        ),
        evaluation=EvaluationContract(),
        migration_warnings=warnings,
    )


_INVOCATION_KEYS = ("command", "input_mode", "output_mode")


def reject_authored_invocation(data: Any) -> None:
    """Refuse user-authored invocation fields on a derived-harness column.

    Shared by the YAML loader and the config editor so every user entry point
    applies the same rule: ``agent.command`` / ``input_mode`` /
    ``output_mode`` belong to ``harness: custom`` only, even when the value
    equals the derived one. ``ConfigurationSpec`` itself still accepts the
    derived values, because internal re-loads of a dumped spec carry them.
    """
    if not isinstance(data, Mapping):
        return
    harness = data.get("harness")
    if not isinstance(harness, str) or not is_derived(harness):
        return
    config_id = str(data.get("id") or data.get("name") or harness)
    if "command" in data:
        raise ConfigError(
            f"configuration '{config_id}': command is only allowed for harness: custom", field="command"
        )
    agent_raw = data.get("agent")
    if isinstance(agent_raw, Mapping):
        for key in _INVOCATION_KEYS:
            if key in agent_raw:
                raise ConfigError(
                    f"configuration '{config_id}': agent.{key} is only allowed for harness: custom",
                    field=f"agent.{key}",
                )


def _params_field(data: dict[str, Any]) -> Any:
    """Raw ``params`` for validation: only null/omitted means "defaults".

    A wrong shape (``[]``, ``false``, ``0``) is handed on unchanged so the
    component validation rejects it by name instead of reading it as empty.
    """
    value = data.get("params")
    return {} if value is None else value


def _repetitions_field(data: Mapping[str, Any]) -> int:
    """Authored ``repetitions``, capped before any cell is enumerated (GRO-1309)."""
    raw = data.get("repetitions", 1)
    # The message never echoes the authored value: it may be any pasted text.
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        raise ConfigError("repetitions must be an integer", field="repetitions") from None
    if value > MAX_REPETITIONS:
        raise ConfigError(f"repetitions must be at most {MAX_REPETITIONS} per configuration", field="repetitions")
    return value


def _build_configuration(**fields: Any) -> ConfigurationSpec:
    """Build a spec, surfacing a component-field error as a plain ConfigError."""
    try:
        return ConfigurationSpec(**fields)
    except ValidationError as exc:
        for error in exc.errors():
            cause = error.get("ctx", {}).get("error")
            if isinstance(cause, ComponentFieldError):
                raise ConfigError(str(cause), field=cause.field) from exc
        raise


def _parse_configuration(data: Any) -> ConfigurationSpec:
    if not isinstance(data, dict):
        raise ConfigError("configuration entries must be mappings")
    harness = data.get("harness")
    if harness is not None and harness != "custom":
        return _parse_component_configuration(data)
    agent_raw = data.get("agent", data)
    if not isinstance(agent_raw, dict):
        raise ConfigError("configuration.agent must be a mapping", field="agent")
    agent = _parse_canonical_agent(agent_raw)
    config_id = data.get("id") or data.get("name") or agent.name
    return _build_configuration(
        id=str(config_id),
        name=data.get("name", agent.name),
        agent=agent,
        repetitions=_repetitions_field(data),
        role=data.get("role"),
        skills_profile=data.get("skills_profile", {}) or {},
        parameters=data.get("parameters", {}) or {},
        subject=data.get("subject"),
        harness=harness,
        model=data.get("model"),
        params=_params_field(data),
        environment=data.get("environment"),
        mount=data.get("mount"),
    )


def _parse_component_configuration(data: dict[str, Any]) -> ConfigurationSpec:
    """A column declared with a harness: ``agent.command`` is derived, not read.

    Any authored ``command`` / ``input_mode`` / ``output_mode`` is rejected here.
    """
    config_id = str(data.get("id") or data.get("name") or data.get("harness"))
    if "command" in data:
        raise ConfigError(
            f"configuration '{config_id}': agent.command is only allowed for harness: custom", field="command"
        )
    agent_raw = data.get("agent")
    if agent_raw is None:
        agent_raw = {}
    if not isinstance(agent_raw, dict):
        raise ConfigError("configuration.agent must be a mapping", field="agent")
    # User YAML never authors the invocation of a derived harness, not even a
    # value equal to the derived one. ConfigurationSpec itself still accepts
    # the derived values back, because internal re-loads of a dumped spec
    # (plan, manifest, run.json, editor drafts) carry them.
    reject_authored_invocation(data)
    agent: dict[str, Any] = {}
    if "name" in agent_raw:
        agent["name"] = agent_raw["name"]
    agent["timeout_s"] = float(agent_raw.get("timeout_s", 300.0))
    agent["env"] = _env_mapping(agent_raw.get("env"))
    agent["required_secrets"] = [
        str(v) for v in (agent_raw.get("required_secrets", agent_raw.get("secrets", [])) or [])
    ]
    return _build_configuration(
        id=config_id,
        name=data.get("name", config_id),
        agent=agent,
        repetitions=_repetitions_field(data),
        role=data.get("role"),
        skills_profile=data.get("skills_profile", {}) or {},
        parameters=data.get("parameters", {}) or {},
        subject=data.get("subject"),
        harness=data["harness"],
        model=data.get("model"),
        params=_params_field(data),
        environment=data.get("environment"),
        mount=data.get("mount"),
    )


def _env_mapping(raw: Any) -> dict[str, str]:
    """``agent.env`` as a string mapping; absent or empty means no variables."""
    if not raw:
        return {}
    if not isinstance(raw, Mapping):
        raise ConfigError("agent.env must be a mapping", field="agent.env")
    return {str(k): str(v) for k, v in raw.items()}


def _parse_canonical_agent(data: dict[str, Any]) -> AgentSpec:
    command = data.get("command")
    if isinstance(command, str):
        raise ConfigError("canonical agent.command must be an argv list, not a string")
    if not isinstance(command, list):
        raise ConfigError("agent.command is required and must be an argv list")
    return AgentSpec(
        name=data.get("name", "agent"),
        command=[str(part) for part in command],
        input_mode=InputMode(data.get("input_mode", "stdin")),
        output_mode=OutputMode(data.get("output_mode", "stdout")),
        timeout_s=float(data.get("timeout_s", 300.0)),
        env=_env_mapping(data.get("env")),
        required_secrets=[str(v) for v in (data.get("required_secrets", data.get("secrets", [])) or [])],
    )


def _parse_legacy_agent(data: Any, label: str, project_timeout: float) -> ConfigurationSpec:
    if not isinstance(data, dict) or not data:
        raise ConfigError(f"Missing '{label}' agent configuration")
    if "command" not in data:
        raise ConfigError(f"Agent '{label}' missing 'command' field")
    command = data["command"]
    if not isinstance(command, str):
        raise ConfigError(f"Legacy agent '{label}' command must be a string")
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise ConfigError(f"Invalid legacy command for '{label}': {exc}") from exc
    agent_name = data.get("name", label)
    agent = AgentSpec(
        name=agent_name,
        command=argv,
        input_mode=InputMode(data.get("input_mode", "stdin")),
        output_mode=OutputMode(data.get("output_mode", "stdout")),
        timeout_s=float(data.get("timeout_s", project_timeout)),
        env=_env_mapping(data.get("env")),
    )
    return ConfigurationSpec(
        id=label,
        name=agent_name,
        agent=agent,
        repetitions=1,
        role=label,
    )


def _parse_task(raw: dict[str, Any], path: Path, source_text: str | None = None) -> TaskSpec:
    expectations = [ExpectationSpec(**item) for item in raw.get("expectations", []) or []]
    expected = raw.get("expected_output")
    if expected is not None and not expectations:
        expectations.append(ExpectationSpec(type="contains", value=str(expected), stream="output"))
    rubric_raw = raw.get("rubric")
    rubric: str | RubricSpec | None
    if isinstance(rubric_raw, dict):
        rubric = RubricSpec(**rubric_raw)
    else:
        rubric = rubric_raw
    workspace_raw = dict(raw.get("workspace", {}) or {})
    if "repo" in workspace_raw and "path" not in workspace_raw:
        workspace_raw["path"] = workspace_raw["repo"]
    if "setup_commands" in workspace_raw and "setup" not in workspace_raw:
        workspace_raw["setup"] = workspace_raw["setup_commands"]
    task = TaskSpec(
        id=raw.get("id", raw.get("task_id", path.stem)),
        name=raw.get("name", path.stem),
        description=raw.get("description", ""),
        input_payload=raw.get("input_payload", raw.get("prompt", "")),
        expected_output=expected,
        rubric=rubric,
        expectations=expectations,
        workspace=WorkspaceSpec(**workspace_raw),
        business_impact_tier=int(raw.get("business_impact_tier", 3)),
        tags=list(raw.get("tags", []) or []),
        # Conversational fields were silently dropped before 2026-09-12; the
        # judge only saw them via ad-hoc access. Map them like every other field.
        scenario=raw.get("scenario"),
        expected_outcome=raw.get("expected_outcome"),
        user_description=raw.get("user_description"),
    )
    # Callers that already hold the file text (e.g. the fd-based config editor)
    # pass it in so the revision is computed without a second, path-based read.
    task.revision_id = sha256_text(source_text if source_text is not None else path.read_text())
    return task
