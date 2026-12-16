"""Column-level environment: authored spec, effective value, and lookup order.

Spec: architecture.md Part II section 3.4.2 "列级 environment" (GRO-1292).

``EnvironmentSpec`` is what a user writes on a configuration (column) or under
``defaults.environment``; every field is optional and an unset field inherits.
``EffectiveEnvironment`` is the fully resolved value one cell runs under. The
lookup is done per field: column, then ``defaults.environment``, then the
legacy isolation fields on the task ``workspace``, then the built-in default.
It happens once, at plan time, from the freshly loaded task: a task that went
through a dump/load round trip carries every field as "declared" and could not
be told apart from an authored one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from micro_eval.models.task import IsolationLevel, NetworkPolicy, TrustLevel, WorkspaceSpec

SCHEMA_VERSION = "1.0"

ENVIRONMENT_FIELDS = ("isolation_level", "trust_level", "network_policy", "resource_limits")
RESOURCE_LIMIT_KEYS = ("memory_mb", "cpu_cores")

# Limits a provider can really enforce, by isolation level. Only the Modal
# container provider forwards memory and CPU to its sandbox; every other level
# has no enforcement, and a limit that cannot be enforced is a validation
# error rather than a silently ignored setting.
ENFORCED_RESOURCE_LIMITS: dict[IsolationLevel, tuple[str, ...]] = {
    IsolationLevel.logical: (),
    IsolationLevel.os_policy: (),
    IsolationLevel.container: ("memory_mb", "cpu_cores"),
    IsolationLevel.vm: (),
}


def reject_unknown_keys(data: Any, allowed: tuple[str, ...], what: str) -> Any:
    """Refuse keys outside ``allowed`` without echoing them.

    A key is user text and could be a pasted secret, so only the fixed list of
    allowed names is shown.
    """
    if isinstance(data, Mapping):
        allowed_keys = {*allowed, "schema_version"}
        if any(key not in allowed_keys for key in data):
            raise ValueError(f"{what} has an unknown field (allowed: {', '.join(allowed)})")
    return data


class ResourceLimits(BaseModel):
    """Resource limits of one environment; only enforceable keys exist."""

    schema_version: str = SCHEMA_VERSION
    memory_mb: int | None = None
    cpu_cores: float | None = None

    @model_validator(mode="before")
    @classmethod
    def only_known_keys(cls, data: Any) -> Any:
        return reject_unknown_keys(data, RESOURCE_LIMIT_KEYS, "environment.resource_limits")

    @field_validator("memory_mb", mode="before")
    @classmethod
    def memory_is_a_positive_integer(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError("environment.resource_limits.memory_mb must be a positive integer")
        return value

    @field_validator("cpu_cores", mode="before")
    @classmethod
    def cpu_is_a_positive_number(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < 1024:
            raise ValueError("environment.resource_limits.cpu_cores must be a number greater than 0")
        return float(value)

    def declared(self) -> dict[str, int | float]:
        """The keys that are set, in a stable order."""
        values = {"memory_mb": self.memory_mb, "cpu_cores": self.cpu_cores}
        return {key: value for key, value in values.items() if value is not None}


class EnvironmentSpec(BaseModel):
    """Authored environment of a column or of ``defaults.environment``."""

    schema_version: str = SCHEMA_VERSION
    isolation_level: IsolationLevel | None = None
    trust_level: TrustLevel | None = None
    network_policy: NetworkPolicy | None = None
    resource_limits: ResourceLimits | None = None

    @model_validator(mode="before")
    @classmethod
    def only_known_keys(cls, data: Any) -> Any:
        return reject_unknown_keys(data, ENVIRONMENT_FIELDS, "environment")

    def is_empty(self) -> bool:
        return all(getattr(self, name) is None for name in ENVIRONMENT_FIELDS)


class EffectiveEnvironment(BaseModel):
    """The environment one cell runs under, after the lookup order."""

    schema_version: str = SCHEMA_VERSION
    isolation_level: IsolationLevel = IsolationLevel.logical
    trust_level: TrustLevel = TrustLevel.trusted
    # ``None`` is "no policy declared anywhere"; each provider then applies
    # its own default (full for local providers, none for remote ones).
    network_policy: NetworkPolicy | None = None
    resource_limits: dict[str, int | float] = Field(default_factory=dict)

    def digest_material(self) -> dict[str, Any]:
        """Canonical digest input. ``resource_limits`` appears only when set.

        Projects that never declare a limit keep the digest they had before
        column-level environments existed.
        """
        material: dict[str, Any] = {
            "isolation_level": self.isolation_level.value,
            "trust_level": self.trust_level.value,
            "network_policy": None if self.network_policy is None else self.network_policy.value,
        }
        if self.resource_limits:
            material["resource_limits"] = dict(sorted(self.resource_limits.items()))
        return material

    def apply_to(self, workspace: WorkspaceSpec) -> WorkspaceSpec:
        """The task workspace with this environment's isolation fields applied."""
        return workspace.model_copy(update={
            "isolation_level": self.isolation_level,
            "trust_level": self.trust_level,
            "network_policy": self.network_policy,
        })


def resolve_environment(
    *,
    column: EnvironmentSpec | None,
    defaults: EnvironmentSpec | None,
    workspace: WorkspaceSpec,
) -> tuple[EffectiveEnvironment, dict[str, str]]:
    """Resolve one column's environment for one task.

    Returns the effective environment and, per field, which layer supplied it
    (``column``, ``defaults``, ``task`` or ``builtin``). Each field is looked
    up on its own; ``resource_limits`` is taken whole from the first layer
    that sets it. The task layer only counts fields the task file declared.
    """
    declared = workspace.model_fields_set
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for name in ENVIRONMENT_FIELDS:
        for source, spec in (("column", column), ("defaults", defaults)):
            value = None if spec is None else getattr(spec, name)
            if value is not None:
                values[name] = value
                sources[name] = source
                break
        else:
            # ``resource_limits`` has no legacy task field.
            if name != "resource_limits" and name in declared and getattr(workspace, name) is not None:
                values[name] = getattr(workspace, name)
                sources[name] = "task"
            else:
                sources[name] = "builtin"
    limits = values.get("resource_limits")
    effective = EffectiveEnvironment(
        isolation_level=values.get("isolation_level", IsolationLevel.logical),
        trust_level=values.get("trust_level", TrustLevel.trusted),
        network_policy=values.get("network_policy"),
        resource_limits={} if limits is None else limits.declared(),
    )
    return effective, sources
