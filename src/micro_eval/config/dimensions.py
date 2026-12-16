"""Plan-time per-dimension digests for per-dimension comparability.

Spec: architecture.md Part I section 7 "分项可比性" (GRO-1282). Every column
gets one digest per dimension (``harness``, ``model``, ``params``,
``subject``, ``environment``), each a 64-char lowercase sha256 hex of
canonical JSON. The decision layer compares these digests only; it never
sees the digest inputs.

A column without a catalog harness (argv-style, or ``harness: custom``) is a
``custom`` harness: the harness digest covers the whole ``agent`` segment and
the old ``parameters``; ``model`` and ``params`` are fixed empty-input
digests. No model is inferred from argv.

A column with a derived harness (``claude-code``, ``echo``; GRO-1285) hashes
the catalog id plus the agent fields the user can still set (``env``,
``timeout_s``, ``required_secrets``); ``model`` is the raw string and
``params`` the effective parameters with harness defaults applied. The
derived argv is not hashed: it is a pure function of these inputs.

A custom column that declares ``mount`` (GRO-1296) adds it to the harness
digest; a column without one keeps its earlier digest.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from micro_eval.engine.adapter import Redactor
from micro_eval.harness.catalog import is_derived
from micro_eval.models.column_environment import EffectiveEnvironment
from micro_eval.models.configuration import ConfigurationSpec
from micro_eval.models.environment import SubjectEvidence
from micro_eval.models.ids import canonical_digest
from micro_eval.models.task import TaskSpec

DIMENSIONS = ("harness", "model", "params", "subject", "environment")

# Stand-in for any env value that is, or contains, a declared secret value.
# A digest of a secret is a brute-force oracle, so the value never enters the
# digest input; secrets must reach the agent through required_secrets anyway.
_SECRET_PLACEHOLDER = "<declared-secret>"


def _env_for_digest(configuration: ConfigurationSpec, redactor: Redactor) -> dict[str, str]:
    """``agent.env`` with declared-secret values replaced by a fixed marker."""
    env: dict[str, str] = {}
    for key, value in configuration.agent.env.items():
        is_secret = key.startswith(Redactor.SECRET_ENV_PREFIX) or redactor.redact(value) != value
        env[key] = _SECRET_PLACEHOLDER if is_secret else value
    return env


def _harness_digest(configuration: ConfigurationSpec, redactor: Redactor) -> str:
    agent = configuration.agent
    if is_derived(configuration.harness):
        return canonical_digest(
            {
                "harness": configuration.harness,
                "agent": {
                    "env": _env_for_digest(configuration, redactor),
                    "timeout_s": agent.timeout_s,
                    "required_secrets": sorted(agent.required_secrets),
                },
            }
        )
    material = {
        "harness": "custom",
        "agent": {
            "command": agent.command,
            "env": _env_for_digest(configuration, redactor),
            "timeout_s": agent.timeout_s,
            "input_mode": agent.input_mode.value,
            "output_mode": agent.output_mode.value,
            "required_secrets": sorted(agent.required_secrets),
        },
        "parameters": configuration.parameters,
    }
    # Where the program reads subjects from is part of how this harness is set
    # up (GRO-1296). Only a declared mount adds a key, so an argv-style column
    # keeps its digest; the explicit form of its implicit rule is neutral too.
    mount = configuration.mount_for_digest()
    if mount is not None:
        material["mount"] = mount
    return canonical_digest(material)


def _environment_digest(
    tasks: Iterable[TaskSpec], environment: Mapping[str, EffectiveEnvironment] | None = None,
) -> str:
    """Declared isolation conditions of one column across the run's tasks.

    ``environment`` is the column's resolved ``{task_id: EffectiveEnvironment}``
    (column, ``defaults.environment``, then the legacy task fields). Without it
    the task fields stand in, which is what every column used before
    column-level environments. The digest input keeps the pre-existing shape
    (``resource_limits`` only appears when set), so a project that declares no
    column environment keeps its old digest. Runtime downgrades are not part
    of it (they are judged by the isolation caveat rule).
    """
    material = []
    for task in sorted(tasks, key=lambda item: item.id):
        effective = (environment or {}).get(task.id)
        if effective is None:
            effective = EffectiveEnvironment(
                isolation_level=task.workspace.isolation_level,
                trust_level=task.workspace.trust_level,
                network_policy=task.workspace.network_policy,
            )
        material.append({"task_id": task.id, **effective.digest_material()})
    return canonical_digest(material)


def compute_dimension_digests(
    configurations: Iterable[ConfigurationSpec],
    *,
    tasks: Iterable[TaskSpec],
    subjects: Mapping[str, SubjectEvidence | None],
    redactor: Redactor,
    environments: Mapping[str, Mapping[str, EffectiveEnvironment]] | None = None,
) -> dict[str, dict[str, str]]:
    """Return ``{configuration_id: {dimension: digest}}`` for one plan."""
    tasks = list(tasks)
    digests: dict[str, dict[str, str]] = {}
    for configuration in configurations:
        evidence = subjects.get(configuration.id)
        digests[configuration.id] = {
            "harness": _harness_digest(configuration, redactor),
            # Raw string, never normalized (G9); unset is the empty string.
            "model": canonical_digest(configuration.model or ""),
            # Effective params: writing a default explicitly changes nothing.
            "params": canonical_digest(configuration.effective_params()),
            # Content digest only: root / path / version do not participate.
            "subject": canonical_digest("" if evidence is None else evidence.digest),
            "environment": _environment_digest(tasks, (environments or {}).get(configuration.id)),
        }
    return digests
