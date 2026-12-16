"""Plan-time resolution and validation of column-level environments.

Spec: architecture.md Part II section 3.4.2 "列级 environment" (GRO-1292).

Every cell of the plan gets its own :class:`EffectiveEnvironment`, resolved
from (column, ``defaults.environment``, the task's legacy fields, built-in
default). Nothing here is cached by task id alone: the result is keyed by
(configuration id, task id), so one column's relaxed setting can never leak
into another column's cells.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from enum import Enum
from typing import Any

from micro_eval.config.loader import ConfigError
from micro_eval.models.column_environment import (
    ENFORCED_RESOURCE_LIMITS,
    ENVIRONMENT_FIELDS,
    EffectiveEnvironment,
    EnvironmentSpec,
    resolve_environment,
)
from micro_eval.models.configuration import ConfigurationSpec, ProjectConfigV2
from micro_eval.models.task import IsolationLevel, TaskSpec, WorkspaceSpec

# {configuration_id: {task_id: EffectiveEnvironment}}
PlanEnvironments = dict[str, dict[str, EffectiveEnvironment]]

CONVERSATIONAL_REQUIRES_LOGICAL = (
    "configuration '{configuration}': task '{task}' is conversational and can only run with "
    "isolation_level logical, but this column's effective isolation_level is {level}"
)
LIMIT_NOT_ENFORCED = (
    "configuration '{configuration}': environment.resource_limits.{key} cannot be enforced at "
    "isolation_level {level} ({supported}); remove it or choose an isolation_level whose provider enforces it"
)
OVERRIDE_HINT = (
    "[task={task}] workspace.{field} on the task is overridden by {source} for configuration "
    "'{configuration}'; the task field is only the last default"
)


def resolve_plan_environments(
    config: ProjectConfigV2,
    tasks: Sequence[TaskSpec],
    *,
    conversational_task_ids: frozenset[str] = frozenset(),
) -> tuple[PlanEnvironments, list[str]]:
    """Resolve and validate every (column, task) environment of a plan.

    Returns the environments and the override hints (a column or
    ``defaults.environment`` value replacing a different value the task file
    declared). Raises :class:`ConfigError` for a resource limit no provider
    can enforce and for a conversational task on a non-logical column.
    """
    defaults = config.defaults.environment if config.defaults is not None else None
    environments: PlanEnvironments = {}
    hints: list[str] = []
    for configuration in config.configurations:
        per_task: dict[str, EffectiveEnvironment] = {}
        for task in tasks:
            effective, sources = resolve_environment(
                column=configuration.environment, defaults=defaults, workspace=task.workspace,
            )
            _validate_effective(configuration.id, task.id, effective, conversational_task_ids)
            per_task[task.id] = effective
            for name, source in sources.items():
                if source not in {"column", "defaults"} or name not in task.workspace.model_fields_set:
                    continue
                if getattr(task.workspace, name, None) in (None, getattr(effective, name)):
                    continue
                label = f"configuration '{configuration.id}' environment" if source == "column" else "defaults.environment"
                hints.append(OVERRIDE_HINT.format(
                    task=task.id, field=name, source=label, configuration=configuration.id,
                ))
        environments[configuration.id] = per_task
    return environments, list(dict.fromkeys(hints))


def _validate_effective(
    configuration_id: str, task_id: str, effective: EffectiveEnvironment,
    conversational_task_ids: frozenset[str],
) -> None:
    level = effective.isolation_level
    if task_id in conversational_task_ids and level != IsolationLevel.logical:
        raise ConfigError(
            CONVERSATIONAL_REQUIRES_LOGICAL.format(
                configuration=configuration_id, task=task_id, level=level.value,
            ),
            reason="conversational_requires_logical",
            field="environment.isolation_level",
        )
    supported = ENFORCED_RESOURCE_LIMITS[level]
    for key in effective.resource_limits:
        if key not in supported:
            raise ConfigError(
                LIMIT_NOT_ENFORCED.format(
                    configuration=configuration_id, key=key, level=level.value,
                    supported=("enforced: " + ", ".join(supported)) if supported else "no limit is enforced there",
                ),
                reason="resource_limit_not_enforced",
                field="environment.resource_limits",
            )


def describe_effective_environments(
    configurations: Sequence[ConfigurationSpec],
    defaults: EnvironmentSpec | None,
    tasks: Sequence[TaskSpec],
) -> dict[str, dict[str, dict[str, Any]]]:
    """Effective environment of each column with the layer each field came from.

    For the component form's preview (GRO-1298). It calls the same
    ``resolve_environment`` the plan uses, once per task, so the browser never
    repeats the lookup order. Per field the entry is ``{value, source,
    varies_by_task}`` with ``source`` one of ``column``, ``defaults``,
    ``task`` (a legacy field of a task file) or ``builtin``. A field the tasks
    disagree on (only possible through the task layer) is reported as
    ``{value: None, source: "task", varies_by_task: True}``. Without any task
    the lookup runs against a blank workspace, so only the column, defaults
    and built-in layers show.
    """
    workspaces = [task.workspace for task in tasks] or [WorkspaceSpec()]
    described: dict[str, dict[str, dict[str, Any]]] = {}
    for configuration in configurations:
        resolutions = [
            resolve_environment(column=configuration.environment, defaults=defaults, workspace=workspace)
            for workspace in workspaces
        ]
        fields: dict[str, dict[str, Any]] = {}
        for name in ENVIRONMENT_FIELDS:
            seen = {
                json.dumps([_plain(getattr(effective, name)), sources[name]], sort_keys=True)
                for effective, sources in resolutions
            }
            if len(seen) == 1:
                effective, sources = resolutions[0]
                fields[name] = {"value": _plain(getattr(effective, name)), "source": sources[name], "varies_by_task": False}
            else:
                fields[name] = {"value": None, "source": "task", "varies_by_task": True}
        described[configuration.id] = fields
    return described


def _plain(value: Any) -> Any:
    """JSON-ready form of one effective field (enum value, number mapping or None)."""
    if isinstance(value, Enum):
        return value.value
    return value
