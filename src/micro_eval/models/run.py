"""Canonical run planning and result models."""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from micro_eval.models.artifact import ArtifactRef, EvidenceItem, TraceRef
from micro_eval.models.column_environment import EffectiveEnvironment
from micro_eval.models.configuration import (
    ConfigurationSpec,
    EvaluationContract,
    Guardrails,
    JudgeConfig,
    TraceConfig,
    tolerant_evaluation_contract,
)
from micro_eval.models.decision import LEGACY_COMPARABILITY_CAVEAT, Comparability, DecisionReport
from micro_eval.models.environment import (
    CellSnapshot, ReplayCanonical, SameStartSnapshot, SnapshotGateResult, SubjectMount,
)
from micro_eval.models.evaluation import EvaluationResult
from micro_eval.models.task import TaskSpec, WorkspaceSpec

SCHEMA_VERSION = "1.0"


class RunStatus(str, Enum):
    """Run lifecycle status."""

    planned = "planned"
    running = "running"
    completed = "completed"
    failed = "failed"
    partial = "partial"
    cancelled = "cancelled"


class StopReason(str, Enum):
    """Why a run stopped scheduling cells before the plan was exhausted.

    ``None`` on ``RunRecord.stop_reason`` for every other run. A later reason
    is added as a new member here.
    """

    budget_exceeded = "budget_exceeded"


class CellStatus(str, Enum):
    """Cell execution status."""

    passed = "pass"
    failed = "fail"
    error = "error"
    timeout = "timeout"


class RunCell(BaseModel):
    """One task/configuration/repetition execution cell."""

    schema_version: str = SCHEMA_VERSION
    cell_id: str
    task: TaskSpec
    configuration: ConfigurationSpec
    repetition: int = 1
    # The environment this cell runs under, resolved at plan time from the
    # column, ``defaults.environment`` and the task's legacy fields. ``None``
    # only for cells of plans written before column-level environments: those
    # run under the task's own fields.
    environment: EffectiveEnvironment | None = None

    def effective_workspace(self) -> WorkspaceSpec:
        """The task workspace with this cell's environment applied."""
        if self.environment is None:
            return self.task.workspace
        return self.environment.apply_to(self.task.workspace)


class ToolPermissionsProvenance(BaseModel):
    """Submit-time facts of a quick compare that enabled non-default tool tiers.

    Only booleans and a tier name: nothing here comes from free text.
    """

    model_config = ConfigDict(frozen=True)

    schema_version: str = SCHEMA_VERSION
    confirmed_tools: bool
    confirmed_unsandboxed: bool = False
    max_tools_at_submit: Literal["edit", "web", "shell"] = "edit"
    sandbox_available_at_submit: bool = True


class ServerContext(BaseModel):
    """Immutable Team Server provenance attached to a run."""

    model_config = ConfigDict(frozen=True)

    schema_version: str = SCHEMA_VERSION
    workspace_id: str
    owner: str
    template_id: str | None = None
    template_version: str | None = None
    job_id: str
    server_name: str
    tool_permissions: ToolPermissionsProvenance | None = None


class RunPlan(BaseModel):
    """Canonical execution plan consumed by the Execution Kernel."""

    schema_version: str = SCHEMA_VERSION
    run_id: str
    project_name: str
    created_at: str
    output_dir: str
    guardrails: Guardrails
    trace: TraceConfig = Field(default_factory=TraceConfig)
    judge: JudgeConfig = Field(default_factory=JudgeConfig)
    cells: list[RunCell]
    config_hash: str
    migration_warnings: list[str] = Field(default_factory=list)
    same_start_snapshot: SameStartSnapshot | None = None
    replay_canonical: ReplayCanonical | None = None
    configuration_roles: dict[str, str | None] = Field(default_factory=dict)
    evaluation_contract: EvaluationContract | None = None
    denominator_policy: Literal["include_failed", "exclude_failed"] = "include_failed"
    owner: str | None = None
    server_context: ServerContext | None = None
    # Quick-compare tool tier confirmations, frozen into the plan at enqueue
    # (GRO-1238) so the worker judges exactly what was admitted, not whatever
    # the workspace files say later. ``None`` for every ordinary plan.
    tool_permissions: ToolPermissionsProvenance | None = None
    # Argv derived by the harness catalog, one entry per component-style
    # column (never for argv-style or custom columns); redacted at plan time.
    derived_argv: dict[str, list[str]] = Field(default_factory=dict)

    @field_validator("evaluation_contract", mode="before")
    @classmethod
    def read_contract_tolerantly(cls, value: object) -> object:
        return tolerant_evaluation_contract(value)


class AdapterResult(BaseModel):
    """Facts returned by the Agent Adapter."""

    schema_version: str = SCHEMA_VERSION
    status: CellStatus
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    output: str = ""
    output_artifacts: list[str] = Field(default_factory=list)
    latency_s: float = 0.0
    failure_mode: str | None = None
    timed_out: bool = False
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    output_truncated: bool = False
    trace_id: str = ""
    # Redacted raw JSON of a harness with structured output (claude-code);
    # persisted as its own artifact, never shown as the cell output.
    structured_output: str | None = None
    # Cost read from the harness's structured output (claude-code
    # ``total_cost_usd``); None when absent, invalid, or the cell was killed.
    reported_cost_usd: float | None = None
    # Fixed code (never harness text) explaining why no cost was read.
    cost_warning: str | None = None


class CellResult(BaseModel):
    """Persisted canonical cell result."""

    schema_version: str = SCHEMA_VERSION
    cell_id: str
    run_id: str
    task_id: str
    configuration_id: str
    configuration_name: str
    repetition: int
    status: CellStatus
    score: float | None = None
    pass_fail: str | None = None
    output_summary: str = ""
    stdout_summary: str = ""
    stderr_summary: str = ""
    exit_code: int | None = None
    latency_s: float = 0.0
    failure_mode: str | None = None
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    output_truncated: bool = False
    artifact_refs: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    evaluation_refs: list[str] = Field(default_factory=list)
    trace_refs: list[str] = Field(default_factory=list)
    cell_snapshot: CellSnapshot | None = None
    snapshot_gate_result: SnapshotGateResult | None = None
    # Subject mount evidence for this cell; null when nothing was mounted
    # (or the mount failed before the agent started).
    subject_mount: SubjectMount | None = None
    # Conversational evaluation metadata (backward compatible)
    conversation_turns: int = 0
    conversation_ref: str | None = None


class RunRecord(BaseModel):
    """Canonical run record stored at .micro-eval/runs/{run_id}/run.json."""

    schema_version: str = SCHEMA_VERSION
    id: str
    project_name: str
    status: RunStatus = RunStatus.planned
    created_at: str
    completed_at: str | None = None
    failure_reason: str | None = None
    # Set only when scheduling stopped early on a rule (budget); null for
    # every other run, including runs written before this field existed.
    stop_reason: StopReason | None = None
    output_dir: str
    config_hash: str = ""
    tasks: list[str] = Field(default_factory=list)
    configurations: list[str] = Field(default_factory=list)
    cells: list[str] = Field(default_factory=list)
    results: list[CellResult] = Field(default_factory=list)
    # Order cells were actually dispatched in, plus the seed when randomized, so a
    # run records its own execution order (order-effect provenance / replayable).
    execution_order: list[str] = Field(default_factory=list)
    execution_seed: int | None = None
    migration_warnings: list[str] = Field(default_factory=list)
    same_start_snapshot: SameStartSnapshot | None = None
    replay_canonical: ReplayCanonical | None = None
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    evidence: list[EvidenceItem] = Field(default_factory=list)
    traces: list[TraceRef] = Field(default_factory=list)
    evaluations: list[EvaluationResult] = Field(default_factory=list)
    decision: DecisionReport | None = None
    # Immutable planning inputs for artifact-only comparative recomputation.
    configuration_roles: dict[str, str | None] = Field(default_factory=dict)
    evaluation_contract: EvaluationContract | None = None
    # Copied from project config at plan time; default keeps old run.json files compatible.
    denominator_policy: Literal["include_failed", "exclude_failed"] = "include_failed"
    # Server mode fields (optional, backward compatible)
    owner: str | None = None
    server_context: ServerContext | None = None

    @field_validator("evaluation_contract", mode="before")
    @classmethod
    def read_contract_tolerantly(cls, value: object) -> object:
        return tolerant_evaluation_contract(value)

    @model_validator(mode="after")
    def _mark_legacy_comparability(self) -> "RunRecord":
        return self.mark_legacy_comparability()

    def mark_legacy_comparability(self) -> "RunRecord":
        """Read an old decision back as ``legacy`` (architecture.md section 7).

        A run whose snapshot has no ``dimension_digests`` was planned before
        per-dimension comparability; its stored decision has no
        ``comparability``. Reading it must already say ``legacy`` with the
        explanation, not only after a recompute. The verdict is untouched.
        Also called after a decision is attached from a sibling decision.json,
        since plain attribute assignment does not re-run validators.
        """
        decision = self.decision
        snapshot = self.same_start_snapshot
        if decision is None or decision.comparability is not None:
            return self
        if snapshot is not None and snapshot.dimension_digests:
            return self
        decision.comparability = Comparability(status="legacy")
        if LEGACY_COMPARABILITY_CAVEAT not in decision.caveats:
            decision.caveats.append(LEGACY_COMPARABILITY_CAVEAT)
        return self
