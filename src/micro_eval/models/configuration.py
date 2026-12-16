"""Canonical configuration models."""

from __future__ import annotations

import math
import re
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from micro_eval.harness.catalog import (
    CUSTOM_HARNESS, SUBJECT_FILE_PLACEHOLDER, HarnessError, derive_agent, effective_params, get_harness, is_derived, validate_model,
)
from micro_eval.models.column_environment import EnvironmentSpec, reject_unknown_keys
from micro_eval.models.column_mount import MountSpec
from micro_eval.models.ids import canonical_digest

SCHEMA_VERSION = "1.0"
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")
# Limits on newly authored configurations (GRO-1309). They are enforced by the
# loader, the matrix expansion, the config editor and the planner, never by the
# ConfigurationSpec validator: run.json / manifest artifacts written before the
# limits existed are re-validated through that model and must keep loading.
MAX_REPETITIONS = 100
MAX_RUN_CELLS = 2000
SUBJECT_ROOT_ALIAS_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
# Kept in sync with the spec-level rules for SubjectSpec.path; the full
# plan-time entry check (remote_files.CONTROL_NAMES) lives in engine/subjects.py.
SUBJECT_FORBIDDEN_SEGMENTS = frozenset({".micro-eval", ".git"})


# The explicit spelling of the implicit rule of an argv-style column.
LEGACY_IMPLICIT_MOUNT: dict[str, Any] = {"skill": {"target_dir": ".claude/skills"}}


class InputMode(str, Enum):
    """How task input is passed to an agent."""

    stdin = "stdin"
    file = "file"


class OutputMode(str, Enum):
    """How agent output is selected."""

    stdout = "stdout"
    file = "file"
    directory = "directory"


class SubjectKind(str, Enum):
    """What kind of Subject (experimental variable) a column mounts.

    The schema accepts all three values. ``skill`` is mounted for every
    catalog harness; ``prompt`` is mounted for ``claude-code`` and
    ``instructions`` for ``claude-code`` and ``codex-cli`` (GRO-1291,
    GRO-1295). A custom column mounts the kinds its own ``mount`` declares
    (GRO-1296); an argv-style column without ``harness`` only the implicit
    ``skill`` rule. Any other harness / kind combination is rejected at plan
    time (spec §3.2.3 / §3.2.4).
    """

    skill = "skill"
    prompt = "prompt"
    instructions = "instructions"


def validate_subject_path(value: str) -> str:
    """Literal validation for ``SubjectSpec.path``, shared by loader/editor.

    The rule set mirrors the spec: a non-empty relative POSIX path with no
    traversal, no control characters, and no reserved runtime segments. The
    offending value is never echoed back in error messages.
    """
    if not isinstance(value, str) or not value:
        raise ValueError("subject.path must be a non-empty relative POSIX path")
    if len(value) > 1024:
        raise ValueError("subject.path must be at most 1024 characters")
    if value.startswith("/") or "\\" in value or value.startswith("~"):
        raise ValueError("subject.path must be a relative path (no leading '/', no '~', no backslash)")
    if re.match(r"^[A-Za-z]:", value):
        raise ValueError("subject.path must not use a Windows drive prefix")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("subject.path must not contain empty, '.', or '..' segments")
    if any(any(ord(char) < 0x20 for char in part) for part in parts):
        raise ValueError("subject.path must not contain control characters")
    if any(part in SUBJECT_FORBIDDEN_SEGMENTS for part in parts):
        raise ValueError("subject.path must not point into '.micro-eval' or '.git'")
    return value


class SubjectSpec(BaseModel):
    """Declared Subject (the experimental variable) for one configuration.

    Only the declaration lives here; content resolution, the content digest
    and mount-time behaviour are owned by ``engine/subjects.py``. The
    declaration never carries an absolute host path — the alias in ``root``
    is resolved against the roots registered at plan time (spec §3.2.2).
    """

    schema_version: str = SCHEMA_VERSION
    kind: SubjectKind
    root: str = "project"
    path: str
    version: str | None = None

    @field_validator("path")
    @classmethod
    def path_must_be_relative(cls, value: str) -> str:
        return validate_subject_path(value)

    @field_validator("root")
    @classmethod
    def root_must_be_an_alias(cls, value: str) -> str:
        if not isinstance(value, str) or not SUBJECT_ROOT_ALIAS_RE.fullmatch(value):
            raise ValueError("subject.root must be a lowercase alias matching ^[a-z][a-z0-9-]{0,31}$")
        return value

    @field_validator("version", mode="before")
    @classmethod
    def version_must_be_a_string(cls, value: Any) -> Any:
        # YAML ``version: 1.2`` arrives as a float; auto-coercion would turn
        # 1.10 into "1.1", so reject with a quoting hint instead.
        if isinstance(value, bool) or isinstance(value, (int, float)):
            raise ValueError('subject.version must be a string; quote numeric versions (version: "1.2")')
        return value

    def display(self) -> str:
        """Alias-relative reference used in every user-facing message."""
        return f"{self.root}:{self.path}"


class AgentSpec(BaseModel):
    """Canonical agent invocation configuration."""

    schema_version: str = SCHEMA_VERSION
    name: str
    command: list[str]
    input_mode: InputMode = InputMode.stdin
    output_mode: OutputMode = OutputMode.stdout
    timeout_s: float = 300.0
    env: dict[str, str] = Field(default_factory=dict)
    required_secrets: list[str] = Field(default_factory=list)

    @field_validator("command")
    @classmethod
    def command_must_be_argv(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("agent.command must be a non-empty argv list")
        if any(not isinstance(part, str) or part == "" for part in value):
            raise ValueError("agent.command entries must be non-empty strings")
        return value

    @field_validator("timeout_s")
    @classmethod
    def timeout_must_be_positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("timeout_s must be positive")
        return value

    @field_validator("required_secrets")
    @classmethod
    def secrets_must_use_prefix(cls, value: list[str]) -> list[str]:
        bad = [name for name in value if not name.startswith("MICRO_EVAL_SECRET_")]
        if bad:
            raise ValueError("required_secrets must use MICRO_EVAL_SECRET_* names")
        return value


class ComponentFieldError(ValueError):
    """A component field (harness / model / params / agent invocation) is invalid.

    The message names the exact field and is safe to show as-is; the loader
    unwraps it from pydantic's ``ValidationError`` so users do not see the
    pydantic framing around it. ``field`` is the dotted field path inside the
    column when known (see ``HarnessError``).
    """

    def __init__(self, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


class ConfigurationSpec(BaseModel):
    """One comparable configuration in the run matrix."""

    schema_version: str = SCHEMA_VERSION
    id: str
    name: str
    agent: AgentSpec
    repetitions: int = 1
    role: str | None = None
    skills_profile: dict[str, Any] = Field(default_factory=dict)
    parameters: dict[str, Any] = Field(default_factory=dict)
    subject: SubjectSpec | None = None
    # Component fields (I9.2 item 3). ``harness`` is None for an argv-style
    # column, which is read as ``custom`` without being rewritten. For a
    # non-custom harness ``agent.command`` / ``input_mode`` / ``output_mode``
    # are derived from these fields at validation time and never authored.
    harness: str | None = None
    model: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    # Column-level environment (I9.2 item 4, GRO-1292). ``None`` inherits
    # ``defaults.environment`` and then the legacy task fields; an empty
    # mapping is read as ``None`` so it never changes a digest.
    environment: EnvironmentSpec | None = None
    # Mount rules of a custom column (I9.2 item 5, GRO-1296): where the user's
    # own program reads each kind of subject from. ``None`` for every other
    # column; an empty mapping is read as ``None`` so it never changes a digest.
    mount: MountSpec | None = None

    @field_validator("environment", mode="after")
    @classmethod
    def empty_environment_is_unset(cls, value: EnvironmentSpec | None) -> EnvironmentSpec | None:
        return None if value is not None and value.is_empty() else value

    @field_validator("mount", mode="after")
    @classmethod
    def empty_mount_is_unset(cls, value: MountSpec | None) -> MountSpec | None:
        return None if value is not None and value.is_empty() else value

    @model_validator(mode="after")
    def check_mount_declaration(self) -> "ConfigurationSpec":
        """Shape rules of ``mount`` that need the rest of the column.

        ``mount`` belongs to custom columns (an argv-style column without a
        ``harness`` is one). On an explicit ``harness: custom`` column, and on
        an argv-style column that declares ``mount.prompt``, an argv element
        may carry ``{subject_file}`` only as a whole element, never inside a
        longer argument, and a ``prompt`` rule needs that element. Other
        argv-style columns keep their argv exactly as before.
        """
        label = f"configuration '{self.id}': "
        if self.mount is not None and is_derived(self.harness):
            raise ComponentFieldError(f"{label}mount is only allowed for harness: custom", field="mount")
        if is_derived(self.harness):
            return self
        prompt_rule = self.mount is not None and self.mount.prompt is not None
        if self.harness is None and not prompt_rule:
            return self
        command = self.agent.command
        if any(part != SUBJECT_FILE_PLACEHOLDER and SUBJECT_FILE_PLACEHOLDER in part for part in command):
            raise ComponentFieldError(
                f"{label}agent.command may use {SUBJECT_FILE_PLACEHOLDER} only as a whole argument, "
                "not inside a longer argument",
                field="agent.command",
            )
        if prompt_rule and SUBJECT_FILE_PLACEHOLDER not in command:
            raise ComponentFieldError(
                f"{label}mount.prompt requires agent.command to contain {SUBJECT_FILE_PLACEHOLDER} "
                "as a separate argument",
                field="mount.prompt",
            )
        return self

    def mount_for_digest(self) -> dict[str, Any] | None:
        """Declared mount as digest input, ``None`` when it changes nothing.

        An argv-style column (no ``harness``) with only the explicit form of
        its implicit rule, ``skill: {target_dir: .claude/skills}``, mounts
        exactly as before, so it keeps its pre-GRO-1296 digests (the form
        writes this rule when it saves such a column).
        """
        if self.mount is None:
            return None
        canonical = self.mount.canonical()
        if self.harness is None and canonical == LEGACY_IMPLICIT_MOUNT:
            return None
        return canonical

    @model_validator(mode="before")
    @classmethod
    def derive_component_agent(cls, data: Any) -> Any:
        """Validate the component fields and derive the agent for a non-custom harness."""
        if not isinstance(data, dict):
            return data
        label = f"configuration '{data['id']}': " if isinstance(data.get("id"), str) else ""
        harness = data.get("harness")
        try:
            spec = get_harness(CUSTOM_HARNESS if harness is None else harness)
            if not is_derived(harness):
                # custom (or an argv-style column): no model, no params table.
                validate_model(spec, data.get("model"))
                effective_params(spec, data.get("params"))
                return data
            declared_subject = data.get("subject")
            if isinstance(declared_subject, SubjectSpec):
                subject_kind = declared_subject.kind.value
            elif isinstance(declared_subject, dict):
                raw_kind = declared_subject.get("kind")
                subject_kind = raw_kind.value if isinstance(raw_kind, Enum) else raw_kind
            else:
                subject_kind = None
            derived = derive_agent(
                harness, data.get("model"), data.get("params"),
                subject_kind if isinstance(subject_kind, str) else None,
            )
            agent = data.get("agent")
            if isinstance(agent, AgentSpec):
                agent = agent.model_dump()
            if agent is None:
                agent = {}
            if not isinstance(agent, dict):
                return data
            agent = dict(agent)
            # A dumped spec round-trips: the derived values are accepted back,
            # anything else is an authored value this harness does not allow.
            for key, derived_value in (
                ("command", derived.argv), ("input_mode", "stdin"), ("output_mode", derived.output_mode),
            ):
                given = agent.get(key)
                given = given.value if isinstance(given, Enum) else given
                if given is not None and given != derived_value:
                    raise HarnessError(f"agent.{key} is only allowed for harness: custom", field=f"agent.{key}")
        except HarnessError as exc:
            raise ComponentFieldError(f"{label}{exc}", field=getattr(exc, "field", None)) from exc
        agent["command"] = derived.argv
        agent["input_mode"] = "stdin"
        agent["output_mode"] = derived.output_mode
        agent.setdefault("name", harness)
        # Display name defaults to the column id: two columns on one harness
        # would otherwise both be called after it.
        return {"name": data.get("id") or agent["name"], **data, "agent": agent}

    @property
    def result_format(self) -> str:
        """How the cell output is read from stdout (catalog-declared)."""
        return get_harness(self.harness or CUSTOM_HARNESS).result_format

    def effective_params(self) -> dict[str, Any]:
        """Params with the harness defaults applied (digest input)."""
        return effective_params(get_harness(self.harness or CUSTOM_HARNESS), self.params)

    @field_validator("id")
    @classmethod
    def id_must_not_be_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("configuration id is required")
        if not SAFE_ID_RE.fullmatch(value):
            raise ValueError("configuration id must be path-safe: A-Z a-z 0-9 _ . : - only")
        return value

    @field_validator("repetitions")
    @classmethod
    def repetitions_must_be_positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("repetitions must be >= 1")
        return value

    @property
    def digest(self) -> str:
        """Return the replay-affecting configuration digest.

        ``subject`` participates only when declared (R4): configurations
        without a subject keep the exact pre-subject digest, so historical
        drift detection does not see a mass change on upgrade.
        """
        return canonical_digest(self.digest_material())

    def digest_material(self) -> dict[str, Any]:
        """Canonical digest input; the ``subject`` key appears only when set."""
        material: dict[str, Any] = {
            "id": self.id,
            "agent": self.agent,
            "skills_profile": self.skills_profile,
            "parameters": self.parameters,
            "repetitions": self.repetitions,
        }
        if self.subject is not None:
            material["subject"] = self.subject
        # Component fields appear only when declared, so an argv-style column
        # keeps its pre-GRO-1285 digest.
        if self.harness is not None:
            material["harness"] = self.harness
        if self.model is not None:
            material["model"] = self.model
        if self.params:
            material["params"] = self.params
        # Declared environment only: a column without one keeps its old digest.
        if self.environment is not None:
            material["environment"] = self.environment.model_dump(mode="json", exclude_none=True)
        # Declared mount only (GRO-1296); the legacy-equivalent form is neutral.
        mount = self.mount_for_digest()
        if mount is not None:
            material["mount"] = mount
        return material


class Guardrails(BaseModel):
    """Execution guardrails for a run."""

    schema_version: str = SCHEMA_VERSION
    max_concurrency: int = 4
    timeout_s: float = 300.0
    output_cap_bytes: int = 10 * 1024 * 1024
    artifact_cap_bytes: int = 50 * 1024 * 1024
    stop_on_cell_error: bool = False
    randomize_execution_order: bool = False

    @field_validator("max_concurrency")
    @classmethod
    def concurrency_must_be_positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("max_concurrency must be >= 1")
        return value


# Dimension names accepted by ``evaluation.tested_dimensions``: the five
# configuration dimensions plus ``agent`` (harness x model x params).
TESTED_DIMENSION_NAMES = ("harness", "model", "params", "agent", "subject", "environment")


BUDGET_USD_MESSAGE = "budget_usd must be a finite number greater than 0, or null for no limit"


class BudgetSpec(BaseModel):
    """Typed ``evaluation.budget`` (architecture.md section 5.4.2).

    v1 has only ``budget_usd``: a cap on the known cost of one run. Unknown
    keys in an older file are ignored here; the loader turns them into a
    ``migration_warnings`` entry without echoing the key names.
    """

    schema_version: str = SCHEMA_VERSION
    budget_usd: float | None = None

    @field_validator("budget_usd", mode="before")
    @classmethod
    def budget_usd_must_be_a_positive_number(cls, value: Any) -> float | None:
        if value is None:
            return None
        # bool is an int subclass; strings are never coerced. The message never
        # echoes the authored value.
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(BUDGET_USD_MESSAGE)
        try:
            number = float(value)
        except OverflowError:
            raise ValueError(BUDGET_USD_MESSAGE) from None
        if not math.isfinite(number) or number <= 0:
            raise ValueError(BUDGET_USD_MESSAGE)
        return number


def tolerant_evaluation_contract(value: Any) -> Any:
    """Read a stored contract without letting an invalid old budget fail the load.

    Stored run.json / plan.json files predate the typed budget and were never
    validated; a budget that no longer passes validation is read as "no limit"
    instead of making the whole artifact unreadable. Config entry points keep
    the strict validation.
    """
    if not isinstance(value, dict) or value.get("budget") is None:
        return value
    try:
        BudgetSpec.model_validate(value["budget"])
    except ValueError:
        return {**value, "budget": None}
    return value


class EvaluationContract(BaseModel):
    """MVP evaluation contract copied into planning and report context."""

    schema_version: str = SCHEMA_VERSION
    comparison_subject: str | None = None
    task_set_version: str = ""
    success_criteria: list[str] = Field(default_factory=list)
    budget: BudgetSpec | None = None
    decision_threshold: float | None = None
    inconclusive_policy: Literal["warn", "block"] = "warn"
    min_repetitions: int = 1
    required_evaluators: list[str] = Field(default_factory=lambda: ["validator"])
    denominator_policy: Literal["include_failed", "exclude_failed"] = "include_failed"
    # Dimensions the author intends to vary together; see architecture.md
    # section 7 "分项可比性". Empty means none declared.
    tested_dimensions: list[str] = Field(default_factory=list)

    @field_validator("budget", mode="before")
    @classmethod
    def budget_must_be_a_mapping(cls, value: Any) -> Any:
        if value is not None and not isinstance(value, (dict, BudgetSpec)):
            raise ValueError("budget must be a mapping with budget_usd, or null")
        return value

    @property
    def budget_limit_usd(self) -> float | None:
        """The run cost cap in USD, or ``None`` when no limit is set."""
        return None if self.budget is None else self.budget.budget_usd

    @field_validator("tested_dimensions")
    @classmethod
    def tested_dimensions_known(cls, value: list[str]) -> list[str]:
        unknown = [name for name in value if name not in TESTED_DIMENSION_NAMES]
        if unknown:
            raise ValueError(
                "tested_dimensions entries must be one of: " + ", ".join(TESTED_DIMENSION_NAMES)
            )
        return list(dict.fromkeys(value))

    @field_validator("required_evaluators", mode="before")
    @classmethod
    def migrate_required_evaluators(cls, value: Any) -> list[str]:
        if value is None:
            return ["validator"]
        if isinstance(value, int):
            return ["validator"] if value <= 0 else ["validator", *[f"human-{index}" for index in range(1, value + 1)]]
        if isinstance(value, str):
            return [value]
        return value

    @field_validator("denominator_policy", mode="before")
    @classmethod
    def migrate_denominator_policy(cls, value: Any) -> str:
        if value == "all_cells":
            return "include_failed"
        if value == "completed_cells":
            return "exclude_failed"
        return value or "include_failed"

    @field_validator("min_repetitions")
    @classmethod
    def min_repetitions_must_be_positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("min_repetitions must be >= 1")
        return value

    @field_validator("decision_threshold")
    @classmethod
    def decision_threshold_must_be_a_rate_delta(cls, value: float | None) -> float | None:
        if value is not None and not 0 < value <= 1:
            raise ValueError("decision_threshold must be null or greater than 0 and less than or equal to 1")
        return value


class JudgeConfig(BaseModel):
    """Optional LLM judge configuration without inline credentials."""

    schema_version: str = SCHEMA_VERSION
    enabled: bool = False
    provider: Literal["deepeval", "deepeval_conversational"] = "deepeval"
    model: str = ""
    temperature: float = 0.0
    pass_threshold: float = 0.5
    required_secrets: list[str] = Field(default_factory=list)
    # Conversational evaluation parameters
    max_turns: int = 10
    turn_timeout_s: float = 60.0
    simulator_model: str = ""
    conversational_metrics: list[str] = Field(default_factory=list)

    @field_validator("required_secrets")
    @classmethod
    def secrets_must_use_prefix(cls, value: list[str]) -> list[str]:
        bad = [name for name in value if not name.startswith("MICRO_EVAL_SECRET_")]
        if bad:
            raise ValueError("judge.required_secrets must use MICRO_EVAL_SECRET_* names")
        return value


class TraceConfig(BaseModel):
    """Optional trace provider configuration without credentials."""

    schema_version: str = SCHEMA_VERSION
    enabled: bool = False
    provider: Literal["process", "langfuse"] = "process"


class ProjectDefaults(BaseModel):
    """Run-level defaults a column inherits (architecture.md section 3.4.2)."""

    schema_version: str = SCHEMA_VERSION
    environment: EnvironmentSpec | None = None

    @model_validator(mode="before")
    @classmethod
    def only_known_keys(cls, data: Any) -> Any:
        return reject_unknown_keys(data, ("environment",), "defaults")

    @field_validator("environment", mode="after")
    @classmethod
    def empty_environment_is_unset(cls, value: EnvironmentSpec | None) -> EnvironmentSpec | None:
        return None if value is not None and value.is_empty() else value

    def is_empty(self) -> bool:
        return self.environment is None


class ProjectConfigV2(BaseModel):
    """Canonical project configuration."""

    schema_version: str = SCHEMA_VERSION
    project_name: str = "unnamed"
    description: str = ""
    defaults: ProjectDefaults | None = None
    configurations: list[ConfigurationSpec]
    tasks: list[str] = Field(default_factory=list)
    tasks_dir: str = "tasks"
    output_dir: str = ".micro-eval/runs"
    guardrails: Guardrails = Field(default_factory=Guardrails)
    evaluation: EvaluationContract = Field(default_factory=EvaluationContract)
    trace: TraceConfig = Field(default_factory=TraceConfig)
    judge: JudgeConfig = Field(default_factory=JudgeConfig)
    migration_warnings: list[str] = Field(default_factory=list)
    config_hash: str = ""

    @field_validator("defaults", mode="after")
    @classmethod
    def empty_defaults_are_unset(cls, value: ProjectDefaults | None) -> ProjectDefaults | None:
        return None if value is not None and value.is_empty() else value

    @field_validator("output_dir")
    @classmethod
    def output_dir_must_stay_inside_project(cls, value: str) -> str:
        path = Path(value)
        if path.is_absolute() or any(part == ".." for part in path.parts):
            raise ValueError("output_dir must be a relative path inside the project root")
        return value

    @model_validator(mode="after")
    def require_configurations(self) -> "ProjectConfigV2":
        if not self.configurations:
            raise ValueError("at least one configuration is required")
        ids = [cfg.id for cfg in self.configurations]
        if len(ids) != len(set(ids)):
            raise ValueError("configuration ids must be unique")
        return self
