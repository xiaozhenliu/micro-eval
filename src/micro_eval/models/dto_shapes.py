"""Describe-only shapes of dict-built JSON payloads (GRO-1250).

Several cross-boundary payloads are assembled as plain ``dict`` objects (the
``config show`` project draft, raw eval.yaml, the quick-compare response and
limits) instead of Pydantic models. This module gives them a Python-side
shape source so the zod mirrors in ``ui/src/lib`` can be compared against a
JSON Schema (see ``scripts/generate-golden.py`` and the parity test).

Nothing here runs on the production path: the producers keep building dicts
and these models are never used to serialize or to validate user input. They
are used by ``scripts/generate-golden.py`` (JSON Schema snapshot) and by the
contract tests that validate real payloads against them, so a producer that
drifts from its shape fails a Python test instead of only a UI parse.

The draft sub-shapes keep ``extra="allow"`` where the producer dumps a full
spec (``ConfigurationSpec`` / ``TaskSpec``) and the UI types only the fields
it reads, matching the ``.loose()`` zod mirrors.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator


class _Shape(BaseModel):
    """Strict base: a payload with a wrong JSON type must not validate by coercion."""

    model_config = ConfigDict(strict=True)


class _Open(_Shape):
    """Producer dumps a full spec; only the listed fields are described."""

    model_config = ConfigDict(strict=True, extra="allow")


class AgentDraft(_Open):
    name: str
    command: list[str]
    input_mode: Literal["stdin", "file"]
    output_mode: Literal["stdout", "file", "directory"]
    timeout_s: float
    env: dict[str, str]
    required_secrets: list[str]


class SubjectDraft(_Open):
    kind: Literal["skill", "prompt", "instructions"]
    root: str
    path: str
    version: str | None


class ResourceLimitsDraft(_Open):
    # A limit equal to a declared secret is shown as its redaction placeholder
    # string (see ``editor.redact_environment_limits``).
    memory_mb: int | str | None
    cpu_cores: float | str | None


class EnvironmentDraft(_Open):
    isolation_level: Literal["logical", "os_policy", "container", "vm"] | None
    trust_level: Literal["trusted", "semi_trusted", "untrusted", "adversarial"] | None
    network_policy: Literal["full", "allowlist", "none"] | None
    resource_limits: ResourceLimitsDraft | None


class SkillMountDraft(_Open):
    target_dir: str


class InstructionsMountDraft(_Open):
    target_file: str


class PromptMountDraft(_Open):
    pass


class MountDraft(_Open):
    skill: SkillMountDraft | None
    instructions: InstructionsMountDraft | None
    prompt: PromptMountDraft | None


class ConfigurationDraft(_Open):
    id: str
    name: str
    agent: AgentDraft
    repetitions: int
    role: str | None
    skills_profile: dict[str, Any]
    parameters: dict[str, Any]
    subject: SubjectDraft | None
    harness: str | None
    model: str | None
    params: dict[str, Any]
    environment: EnvironmentDraft | None
    mount: MountDraft | None


class ConfigurationError(_Shape):
    index: int
    id: str | None
    error: str


class TaskDraft(_Open):
    id: str
    name: str
    description: str
    input_payload: str
    expected_output: str | None
    rubric: str | dict[str, Any] | None
    expectations: list[dict[str, Any]]
    workspace: dict[str, Any]
    business_impact_tier: int
    tags: list[str]


class TaskEntry(_Shape):
    path: str
    task: TaskDraft | None
    error: str | None


class DefaultsDraft(_Shape):
    """Typed project defaults of ``config show`` (GRO-1298)."""

    environment: EnvironmentDraft | None


class ProjectDraft(_Shape):
    """Payload of ``micro-eval config show`` (``build_project_draft``)."""

    schema_version: Literal["1.0"]
    project_name: str
    description: str
    defaults: DefaultsDraft
    configurations: list[ConfigurationDraft]
    configuration_errors: list[ConfigurationError]
    tasks: list[TaskEntry]
    warnings: list[str]


class RawConfig(_Shape):
    """Payload of ``micro-eval config show-raw`` (``show_raw_config``)."""

    content: str
    redacted: bool


class SetRawResult(_Shape):
    """Payload of ``micro-eval config set-raw``."""

    saved: Literal[True]

    @field_validator("saved", mode="before")
    @classmethod
    def _saved_must_be_a_json_boolean(cls, value: object) -> object:
        # Literal[True] would coerce 1 / 1.0 to True even in strict mode.
        if not isinstance(value, bool):
            raise ValueError("saved must be the JSON boolean true")
        return value


class QuickCompareColumn(_Shape):
    id: Literal["a", "b"]
    role: str
    subject_id: str | None
    # Present only when a tier above ``edit`` was requested.
    tools: Literal["edit", "web", "shell"] | None = None


class QuickCompareResponse(_Shape):
    """Payload of ``micro-eval workspace quick-compare`` (``create_quick_compare``)."""

    workspace_id: str
    workspace_name: str
    job_id: str
    status: Literal["queued"]
    position: int | None
    plan_digest: str
    configurations: list[QuickCompareColumn]
    # Present only when a tier above ``edit`` was requested.
    isolation_level: Literal["logical", "os_policy"] | None = None


class QuickCompareLimits(_Shape):
    """Payload of ``micro-eval workspace quick-compare-limits``."""

    schema_version: Literal["1.0"]
    max_tools: Literal["edit", "web", "shell"]
    sandbox_available: bool
