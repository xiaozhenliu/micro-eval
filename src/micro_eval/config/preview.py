"""Configuration preview: derive argv, errors and differing dimensions for a draft.

Spec: architecture.md Part II section 3.1 "预览接口" (GRO-1293). The draft is
an eval.yaml document as JSON. It is never written to disk: it goes through
the same parse -> task load -> plan path ``micro-eval validate`` uses, so the
argv, errors and warnings agree with validating the same document as a file.
The browser only displays the result and never builds an argv itself.

Every string in the result passes a redactor that holds the host
``MICRO_EVAL_SECRET_*`` values and the inline ``agent.env`` secrets declared
in the draft itself, and host paths under the project directory are stripped.
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from micro_eval.config.editor import (
    FORM_LEGACY_LAYOUT_NOTE,
    FORM_MATRIX_LAYOUT_NOTE,
    _is_legacy_layout,
    _merge_redacted_env,
    load_raw_eval_yaml,
    restore_environment_placeholders,
    with_defaults_environment,
)
from micro_eval.config.environment import describe_effective_environments
from micro_eval.config.loader import (
    UNENCODABLE_TEXT_MESSAGE,
    ConfigError,
    _parse_configuration,
    guardrails_mapping,
    load_task_paths,
    parse_config_mapping,
    unencodable_text_path,
)
from micro_eval.config.matrix import MatrixError, column_error_field, expand_matrix
from micro_eval.config.planner import (
    build_run_plan,
    derive_column_argv,
    describe_columns,
    plan_warnings,
)
from micro_eval.decision.comparability import differing_dimensions
from micro_eval.engine.adapter import Redactor
from micro_eval.engine.subjects import SubjectRoot, build_subject_redactor
from micro_eval.models.column_environment import EnvironmentSpec
from micro_eval.models.configuration import (
    ConfigurationSpec,
    EvaluationContract,
    Guardrails,
    JudgeConfig,
    ProjectDefaults,
    TraceConfig,
)
from micro_eval.models.task import TaskSpec

PREVIEW_SCHEMA_VERSION = "1.0"

# "Not given" for an optional argument that may legitimately be None.
_UNSET: Any = object()

# Prefix pydantic puts in front of messages raised by validators.
_VALUE_ERROR_PREFIX = "Value error, "
_CONFIG_ID_RE = re.compile(r"configuration '?([A-Za-z0-9_.:-]+)'?:")
# An absolute host path left in a message after the project prefix is gone,
# for example the resolved target of a symlink that leaves the workspace.
# A quoted path is replaced whole, spaces included (its closing quote must not
# be followed by more path text, so a directory name that itself contains a
# quote is not cut at that quote). An unquoted path runs to the end of its
# token and may contain quote characters; a trailing quote is not part of it.
# It also takes the following words, after a space, comma or semicolon, that
# still contain "/", so a directory name with one of those characters does not
# leave its tail behind.
_QUOTED_PATH_RE = re.compile(r"(['\"`])/[^'\"`\n]+\1(?![\w/.-])")
_PATH_TOKEN = r"[^\s,;()\[\]]"
_PATH_END = r"[^\s,;()\[\]'\"`]"
# A word may end in a quote when another "/" word follows it ("host' b/c").
# In free text a lone quote is not a word ("'/' a/b" is ordinary text); right
# after the existing part of a path it is ("host" exists, "host' b/c" does not).
_PATH_FOLLOWED = rf"(?=[ ,;]{_PATH_TOKEN}*/)"
_PATH_BODY = rf"(?:{_PATH_END}{_PATH_TOKEN}*{_PATH_FOLLOWED}|{_PATH_TOKEN}*{_PATH_END})"
_PATH_BODY_AFTER_EXISTING = rf"(?:{_PATH_TOKEN}+{_PATH_FOLLOWED}|{_PATH_TOKEN}*{_PATH_END})"
_PATH_MORE = rf"(?:[ ,;]{_PATH_TOKEN}*/{_PATH_BODY}?)*"
_PATH_MORE_AFTER_EXISTING = rf"(?:[ ,;]{_PATH_TOKEN}*/{_PATH_BODY_AFTER_EXISTING}?)*"
_ABSOLUTE_PATH_RE = re.compile(rf"(?<![\w.~\])\]])/{_PATH_BODY}{_PATH_MORE}")
_OUTSIDE_PATH = "<path outside the project>"
# Where an absolute path can start in a message, and the longest message the
# filesystem-backed path scan looks at (it stats every prefix).
_PATH_START_RE = re.compile(r"(?<![\w.~\])\]])/(?=[^\s/])")
_MAX_PATH_SCAN = 2048
# What follows the existing part of a path: the rest of its token and the
# words after it that still contain "/" (the same rule as above).
_PATH_REST_RE = re.compile(rf"{_PATH_BODY_AFTER_EXISTING}?{_PATH_MORE_AFTER_EXISTING}")


def preview_draft(
    draft: Mapping[str, Any],
    project_dir: Path,
    *,
    strict_paths: bool = False,
    subject_roots: Sequence[SubjectRoot] | None = None,
) -> dict[str, Any]:
    """Preview one configuration draft; never raises for content problems.

    ``project_dir`` anchors task files and the ``project`` subject root, like
    the directory of the eval.yaml ``validate`` reads. ``strict_paths`` is the
    Team Server mode (no symlinks, no references leaving the directory).
    """
    redactor = _result_redactor(draft)
    errors: list[dict[str, str]] = []
    raw = dict(draft)

    # A JSON draft can carry unpaired surrogates ("\ud800"), which no eval.yaml
    # file can hold and which break digests later; refuse them up front.
    bad_text = unencodable_text_path(raw)
    if bad_text is not None:
        content = _scrub(
            {"errors": [_error(bad_text, UNENCODABLE_TEXT_MESSAGE)]}, redactor, project_dir
        )
        return {
            "schema_version": PREVIEW_SCHEMA_VERSION, "valid": False, **content,
            "warnings": [], "baseline_id": None, "columns": [],
        }

    configurations_raw = raw.get("configurations")
    specs: list[ConfigurationSpec | None] = []
    # A matrix draft (GRO-1286) is expanded by the loader like a file; its
    # errors carry matrix.<key>[<index>] paths instead of configurations[i].
    matrix_draft = "matrix" in raw
    if matrix_draft:
        specs, matrix_errors = _parse_matrix_columns(raw["matrix"])
        errors.extend(matrix_errors)
        errors.extend(_section_errors(raw))
    elif not isinstance(configurations_raw, list):
        errors.append(_error("configurations", "preview requires configurations[] or matrix (a list of columns)"))
    else:
        for index, item in enumerate(configurations_raw):
            spec, item_errors = _parse_item(index, item)
            specs.append(spec)
            errors.extend(item_errors)
        errors.extend(_section_errors(raw))

    project = None
    tasks: list[TaskSpec] = []
    plan = None
    if (matrix_draft or isinstance(configurations_raw, list)) and not errors:
        try:
            project = parse_config_mapping(raw, "draft")
        except ConfigError as exc:
            errors.append(_error(exc.field or "", str(exc)))
        else:
            tasks, task_error = _load_tasks(project, project_dir, strict_paths)
            if task_error is not None:
                errors.append(task_error)
            try:
                plan = build_run_plan(
                    project, tasks, project_root=project_dir, subject_roots=subject_roots,
                )
            except (ConfigError, ValueError) as exc:
                errors.append(_plan_error(exc, project.configurations, raw.get("matrix") if matrix_draft else None))

    parsed = [spec for spec in specs if spec is not None]
    # Inline agent.env secrets of every column that parsed join the redactor
    # (the planner's own table, so the result and a validate run agree).
    for name, value in build_subject_redactor(parsed).values.items():
        redactor.register(name.split("#", 1)[0], value)

    derived = plan.derived_argv if plan is not None else derive_column_argv(parsed, redactor)
    columns = describe_columns(parsed, derived)
    baseline_id = _baseline_id(parsed)
    differing = _differing_by_column(plan, baseline_id)
    # The effective environment comes from the planner's own lookup, so the
    # form shows the value and the layer it came from without repeating it.
    environments = describe_effective_environments(parsed, _declared_defaults_environment(raw), tasks)
    # Per-column slot; the entries are filled in after redaction (below).
    column_environments = [environments.get(str(column["id"])) for column in columns]
    for column in columns:
        column["differing_dimensions"] = None if baseline_id is None else differing.get(str(column["id"]))
        column["environment"] = None

    # Host paths leave the messages before redaction, so the placeholder text
    # itself passes through the Redactor like every other output string.
    warnings = plan_warnings(project, plan) if project is not None else []
    content = _scrub(
        {
            "errors": [{**error, "message": _hide_host_paths(error["message"], project_dir)} for error in errors],
            "warnings": [_hide_host_paths(warning, project_dir) for warning in warnings],
            "baseline_id": baseline_id,
            "columns": columns,
        },
        redactor,
        project_dir,
    )
    for column, environment in zip(content["columns"], column_environments, strict=True):
        column["environment"] = _environment_entries(environment, redactor, project_dir)
    # Protocol fields stay outside redaction: a secret whose value happens to
    # be "1.0" must not rewrite the schema version.
    return {"schema_version": PREVIEW_SCHEMA_VERSION, "valid": not errors, **content}


def _environment_entries(
    environment: Mapping[str, Mapping[str, Any]] | None, redactor: Redactor, project_dir: Path
) -> dict[str, dict[str, Any]] | None:
    """Effective environment entries for the result, redacted field by field.

    ``source`` and ``varies_by_task`` are protocol values (a secret equal to
    ``builtin`` must not break the layer name). Enum values come from a fixed
    set and stay readable, as in ``config show``; limit numbers go through the
    same redaction as every other number.
    """
    if environment is None:
        return None
    entries: dict[str, dict[str, Any]] = {}
    for name, entry in environment.items():
        value = entry["value"]
        entries[name] = {
            "value": value if isinstance(value, str) else _scrub(value, redactor, project_dir),
            "source": entry["source"],
            "varies_by_task": entry["varies_by_task"],
        }
    return entries


def preview_column_edit(
    project_dir: Path,
    editing_id: str | None,
    configuration: Any,
    *,
    defaults_environment: Any = _UNSET,
    strict_paths: bool = False,
    subject_roots: Sequence[SubjectRoot] | None = None,
) -> dict[str, Any]:
    """Preview the stored eval.yaml with one column replaced or appended.

    The component form sends only the edited column. The would-be document is
    built here from the stored file the way a save builds it: the column
    whose id is ``editing_id`` is replaced in place (a new column is
    appended), every project-level setting stays as stored, and a
    ``[REDACTED:NAME]`` env value (or environment limit) the form sent back is
    swapped for the stored value. ``configuration`` ``None`` leaves the
    columns as stored. When ``defaults_environment`` is given (an object, or
    ``None`` to remove it) it replaces ``defaults.environment`` the way
    ``config set-defaults-environment`` would write it, so every column's
    inherited values reflect the unsaved project defaults.
    The result is ``preview_draft``'s plus ``edited_index`` (the edited
    column's position in the document; -1 when no column was edited or no
    document could be built)
    and ``configuration_ids`` (the id of each entry in document order, null
    for an entry without a string id). Never raises for content problems; a
    stored file that cannot be read raises ``ConfigEditError`` like the save.
    """
    raw = load_raw_eval_yaml(project_dir) or {"project_name": "unnamed", "configurations": []}
    try:
        # A YAML alias can refer to itself; such a document cannot be previewed
        # (the edited column comes from JSON, so only the stored part can loop).
        json.dumps(raw, default=str)
    except (ValueError, TypeError, RecursionError):
        # Walking the looping document for inline secrets would not end;
        # host secrets still apply to the message.
        return _no_document_result(
            "eval.yaml cannot be previewed (self-referencing alias)", _result_redactor({}), project_dir
        )
    if _is_legacy_layout(raw):
        return _no_document_result(FORM_LEGACY_LAYOUT_NOTE, _result_redactor(raw), project_dir)
    if "matrix" in raw:
        return _no_document_result(FORM_MATRIX_LAYOUT_NOTE, _result_redactor(raw), project_dir)

    stored = raw.get("configurations")
    stored = stored if isinstance(stored, list) else []
    configurations = list(stored)
    position = -1
    if configuration is not None:
        position = next(
            (
                index
                for index, item in enumerate(stored)
                if isinstance(editing_id, str) and isinstance(item, dict) and item.get("id") == editing_id
            ),
            None,
        )
        stored_item = stored[position] if position is not None else None
        column = copy.deepcopy(configuration)
        agent = column.get("agent") if isinstance(column, dict) else None
        if isinstance(agent, dict) and isinstance(agent.get("env"), dict):
            stored_agent = stored_item.get("agent") if isinstance(stored_item, dict) else None
            stored_env = stored_agent.get("env") if isinstance(stored_agent, dict) else None
            # Only string values can be placeholders; anything else is the
            # preview's to report.
            texts = {key: value for key, value in agent["env"].items() if isinstance(value, str)}
            _merge_redacted_env(texts, stored_env if isinstance(stored_env, dict) else {})
            agent["env"].update(texts)
        if isinstance(column, dict) and isinstance(column.get("environment"), dict):
            restore_environment_placeholders(
                column["environment"], stored_item.get("environment") if isinstance(stored_item, dict) else None
            )
        if position is None:
            configurations.append(column)
            position = len(configurations) - 1
        else:
            configurations[position] = column
    document = {**raw, "configurations": configurations}

    if defaults_environment is not _UNSET:
        override = copy.deepcopy(defaults_environment)
        section = raw.get("defaults")
        if isinstance(override, dict):
            restore_environment_placeholders(
                override, section.get("environment") if isinstance(section, dict) else None
            )
        document = with_defaults_environment(document, override)

    result = preview_draft(document, project_dir, strict_paths=strict_paths, subject_roots=subject_roots)
    ids = [item.get("id") if isinstance(item, dict) and isinstance(item.get("id"), str) else None for item in configurations]
    # An id can equal a declared secret value; it passes the same redactor.
    result["edited_index"] = position
    result["configuration_ids"] = _scrub(ids, _result_redactor(document), project_dir)
    return result


def _declared_defaults_environment(raw: Mapping[str, Any]) -> EnvironmentSpec | None:
    """``defaults.environment`` of a draft, ``None`` when absent or invalid.

    An invalid section is reported by ``_section_errors``; here it only means
    "no project default" for the effective-value display.
    """
    section = raw.get("defaults")
    if not section or not isinstance(section, Mapping):
        return None
    try:
        return ProjectDefaults.model_validate(section).environment
    except (ValidationError, TypeError, ValueError, RecursionError):
        return None


def _no_document_result(message: str, redactor: Redactor, project_dir: Path) -> dict[str, Any]:
    """Preview result for a project whose document cannot be assembled.

    The message is fixed text, but a declared secret could equal part of it,
    so it passes the same Redactor as every other output string.
    """
    content = _scrub({"errors": [_error("", message)]}, redactor, project_dir)
    return {
        "schema_version": PREVIEW_SCHEMA_VERSION, "valid": False, **content,
        "warnings": [], "baseline_id": None, "columns": [], "edited_index": -1, "configuration_ids": [],
    }


def _result_redactor(draft: Mapping[str, Any]) -> Redactor:
    """Host secrets plus every inline ``MICRO_EVAL_SECRET_*`` env entry in the draft.

    Collected from the raw draft (not from parsed specs) so a draft that fails
    to parse still cannot echo its own secrets through an error message.
    """
    redactor = Redactor.from_env()
    for node in _walk(draft):
        env = node.get("env") if isinstance(node, Mapping) else None
        if not isinstance(env, Mapping):
            continue
        for key, value in env.items():
            if isinstance(key, str) and key.startswith(Redactor.SECRET_ENV_PREFIX) and value is not None:
                redactor.register(key, str(value))
    return redactor


def _walk(value: Any):
    """Yield every mapping nested anywhere inside ``value``."""
    if isinstance(value, Mapping):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _error(path: str, message: str) -> dict[str, str]:
    return {"path": path, "message": message}


def _join(prefix: str, field: str | None) -> str:
    return f"{prefix}.{field}" if field else prefix


def _parse_item(index: int, item: Any) -> tuple[ConfigurationSpec | None, list[dict[str, str]]]:
    """Parse one column on its own so every broken column is reported."""
    prefix = f"configurations[{index}]"
    try:
        return _parse_configuration(item), []
    except ConfigError as exc:
        return None, [_error(_join(prefix, exc.field), str(exc))]
    except ValidationError as exc:
        # An argv-style column may keep its agent fields at the top level, so
        # only an explicit ``agent`` mapping gives AgentSpec errors an agent. prefix.
        agent_prefix = "agent" if isinstance(item, Mapping) and "agent" in item else None
        base = _join(prefix, agent_prefix) if exc.title == "AgentSpec" else prefix
        return None, [
            _error(_join(base, ".".join(str(part) for part in err["loc"])), _clean_message(err["msg"]))
            for err in exc.errors(include_input=False, include_url=False, include_context=False)
        ]
    except (TypeError, ValueError) as exc:
        return None, [_error(prefix, _clean_message(str(exc)))]
    except (AttributeError, KeyError, OverflowError) as exc:
        # A wrongly shaped value the loader does not name yet is still a draft
        # problem (exit 3), not a preview failure; the type name only, no input.
        return None, [_error(prefix, f"invalid configuration entry ({type(exc).__name__})")]


def _parse_matrix_columns(matrix: Any) -> tuple[list[ConfigurationSpec | None], list[dict[str, str]]]:
    """Expand a matrix draft and parse each column on its own (GRO-1286).

    Like hand-written columns, every broken column is reported and the
    columns that parse keep their argv. Error paths point at the matrix value
    the column came from (``matrix.params[1]``), else at ``matrix``.
    """
    try:
        columns = expand_matrix(matrix)
    except MatrixError as exc:
        return [], [_error(exc.field, str(exc))]
    specs: list[ConfigurationSpec | None] = []
    errors: list[dict[str, str]] = []
    for column in columns:
        spec, item_errors = _parse_item(0, column.item)
        specs.append(spec)
        for error in item_errors:
            field = error["path"].removeprefix("configurations[0]").lstrip(".")
            entry = _error(
                column_error_field(field, column.origin), f"matrix column '{column.item['id']}': {error['message']}"
            )
            if entry not in errors:
                errors.append(entry)
    return specs, errors


def _clean_message(message: str) -> str:
    return message[len(_VALUE_ERROR_PREFIX):] if message.startswith(_VALUE_ERROR_PREFIX) else message


def _section_errors(raw: Mapping[str, Any]) -> list[dict[str, str]]:
    """Validate the top-level sections the loader builds with plain models."""
    errors: list[dict[str, str]] = []
    for name, model in (
        ("defaults", ProjectDefaults),
        ("guardrails", Guardrails),
        ("evaluation", EvaluationContract),
        ("trace", TraceConfig),
        ("judge", JudgeConfig),
    ):
        # Same coercion as the loader: an absent or falsy section is empty.
        data = raw.get(name) or {}
        if not isinstance(data, Mapping):
            errors.append(_error(name, f"{name} must be a mapping"))
            continue
        if name == "guardrails":
            data = guardrails_mapping(dict(raw))
        try:
            model(**data)
        except ValidationError as exc:
            for err in exc.errors(include_input=False, include_url=False, include_context=False):
                loc = ".".join(str(part) for part in err["loc"])
                errors.append(_error(_join(name, loc), _clean_message(err["msg"])))
        except TypeError as exc:
            errors.append(_error(name, _clean_message(str(exc))))
    return errors


def _load_tasks(
    project: Any, project_dir: Path, strict_paths: bool
) -> tuple[list[TaskSpec], dict[str, str] | None]:
    """Load the tasks the draft references, resolved against ``project_dir``.

    A task problem is reported but does not stop the preview: argv and
    differing dimensions do not depend on the task files.
    """
    try:
        return load_task_paths(project_dir / "eval.yaml", project, strict_paths=strict_paths), None
    except ConfigError as exc:
        return [], _error("tasks" if project.tasks else "tasks_dir", str(exc))


def _plan_error(
    exc: Exception, configurations: Sequence[ConfigurationSpec], matrix: Any = None
) -> dict[str, str]:
    """Attach a plan-time error to its column (and subject) when it names one.

    For a matrix draft the column is not a ``configurations[i]`` entry: a
    subject problem points at the ``matrix.subjects[k]`` value it came from,
    anything else at ``matrix``.
    """
    message = str(exc)
    match = _CONFIG_ID_RE.search(message)
    ids = [configuration.id for configuration in configurations]
    if match is None or match.group(1) not in ids:
        # A plan-wide limit (cell total) names its own field; a matrix draft
        # has no configurations list, so it points at the matrix.
        field = getattr(exc, "field", None)
        if field == "configurations" and matrix is not None:
            field = "matrix"
        return _error(field or "", message)
    reason = getattr(exc, "reason", None) or ""
    is_subject = "subject" in reason or ": subject " in message
    if matrix is not None:
        path = "matrix"
        if is_subject:
            origin = expand_matrix(matrix)[ids.index(match.group(1))].origin
            if "subjects" in origin:
                path = f"matrix.subjects[{origin['subjects']}]"
        return _error(path, message)
    path = f"configurations[{ids.index(match.group(1))}]"
    if is_subject:
        path = f"{path}.subject"
    else:
        # An environment problem names its field (resource_limits, isolation_level).
        field = getattr(exc, "field", None)
        if isinstance(field, str) and field.startswith("environment"):
            path = f"{path}.{field}"
    return _error(path, message)


def _baseline_id(specs: Sequence[ConfigurationSpec]) -> str | None:
    """The column the others are compared with.

    The single column with ``role: baseline`` (the one the decision layer
    uses); without exactly one, the first column.
    """
    if not specs:
        return None
    flagged = [spec.id for spec in specs if spec.role == "baseline"]
    return flagged[0] if len(flagged) == 1 else specs[0].id


def _differing_by_column(plan: Any, baseline_id: str | None) -> dict[str, list[str]]:
    """Differing dimensions of every non-baseline column against the baseline.

    Reuses the GRO-1282 dimension digests and ``differing_dimensions`` rule of
    the decision layer; digests exist only for a plan that built.
    """
    if plan is None or baseline_id is None or plan.same_start_snapshot is None:
        return {}
    digests = plan.same_start_snapshot.dimension_digests
    baseline = digests.get(baseline_id)
    if baseline is None:
        return {}
    return {
        column_id: differing_dimensions(baseline, column_digests)
        for column_id, column_digests in digests.items()
        if column_id != baseline_id
    }


def _scrub(value: Any, redactor: Redactor, project_dir: Path) -> Any:
    """Redact secrets and strip the project directory from every string.

    A number whose text contains a secret value (a param equal to a numeric
    secret) is replaced by its redacted text, like the same value in argv.
    """
    if isinstance(value, str):
        return _strip_project_dir(redactor.redact(value), project_dir)
    if isinstance(value, float) and not math.isfinite(value):
        # A stored .nan / .inf is not valid JSON; show its text instead.
        return str(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        text = str(value)
        redacted = redactor.redact(text)
        return value if redacted == text else redacted
    if isinstance(value, list):
        return [_scrub(item, redactor, project_dir) for item in value]
    if isinstance(value, dict):
        return {key: _scrub(item, redactor, project_dir) for key, item in value.items()}
    return value


def _hide_host_paths(message: str, project_dir: Path) -> str:
    """Project paths become relative; any other absolute path is a placeholder.

    Only messages go through this; argv keeps its absolute paths.
    """
    message = _strip_project_dir(message, project_dir)
    message = _hide_existing_paths(message)
    message = _QUOTED_PATH_RE.sub(lambda match: f"{match[1]}{_OUTSIDE_PATH}{match[1]}", message)
    return _ABSOLUTE_PATH_RE.sub(_OUTSIDE_PATH, message)


def _hide_existing_paths(message: str) -> str:
    """Replace each absolute path that exists on disk, whatever characters it holds.

    A resolved symlink target can contain quotes, spaces or commas that no
    pattern can tell from the surrounding message; the longest prefix after a
    path start that exists is the path. Paths that do not exist are left to
    the patterns.
    """
    if len(message) > _MAX_PATH_SCAN:
        return message
    parts: list[str] = []
    position = 0
    for match in _PATH_START_RE.finditer(message):
        start = match.start()
        if start < position:
            continue
        end = next(
            (end for end in range(len(message), start + 1, -1) if os.path.lexists(message[start:end])),
            None,
        )
        if end is None:
            continue
        # The existing part may be only a parent (a directory, or a file a
        # symlink points at) of a path that does not exist; the rest of the
        # path, words after a space included, goes with it.
        rest = _PATH_REST_RE.match(message, end)
        if rest is not None and rest.end() > end:
            end = rest.end()
        parts.append(message[position:start])
        parts.append(_OUTSIDE_PATH)
        position = end
    parts.append(message[position:])
    return "".join(parts)


def _strip_project_dir(message: str, project_dir: Path) -> str:
    """Messages never carry the host path of the project (error contract)."""
    for candidate in sorted({str(project_dir), os.path.realpath(project_dir)}, key=len, reverse=True):
        message = message.replace(candidate + os.sep, "").replace(candidate, ".")
    return message
