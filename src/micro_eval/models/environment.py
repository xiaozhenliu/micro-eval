"""Environment, snapshot, and replay models."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from micro_eval.models.column_environment import EffectiveEnvironment
from micro_eval.models.task import WorkspaceType

SCHEMA_VERSION = "1.0"

# Workspace-isolation caveats are recorded on the snapshot gate before the agent
# runs. The decision layer compares them between columns (architecture.md
# section 7), so both sides use these shared prefixes instead of free text.
OS_POLICY_FALLBACK_PREFIX = "requested isolation os_policy unavailable"
ISOLATION_PROVIDER_NOTE_PREFIXES = (
    "seatbelt applies OS policy",
    "bubblewrap applies OS policy",
    "e2b executes in a dedicated remote sandbox",
    "modal executes in a dedicated remote sandbox",
)


def is_isolation_caveat(text: str) -> bool:
    """True for pre-run isolation facts; post-run observation notes are not."""
    return text.startswith((OS_POLICY_FALLBACK_PREFIX, *ISOLATION_PROVIDER_NOTE_PREFIXES))


class SubjectEvidence(BaseModel):
    """Plan-time content evidence for one mounted Subject.

    Contains no absolute host path: the subject is identified by root alias
    plus relative path, plus a content digest computed by the engine's
    subjects module (spec §6, GRO-1060 decision R2).
    """

    schema_version: str = SCHEMA_VERSION
    kind: str
    root_alias: str
    relative_path: str
    name: str
    version: str | None = None
    digest: str
    file_count: int
    total_bytes: int


class SubjectMount(SubjectEvidence):
    """Mount facts recorded on the cell that actually mounted a Subject.

    ``mount_path`` is relative to the cell workspace (e.g.
    ``.claude/skills/frontend-design``), never a host path; a staged
    ``prompt`` subject carries the label ``staging:.tmp/subject/prompt.md``.
    ``replaced`` / ``replaced_sha256`` are set only for ``instructions``:
    whether an existing file was replaced and the sha256 of its previous
    content (never the content itself).
    """

    mount_path: str
    replaced: bool | None = None
    replaced_sha256: str | None = None


class SameStartSnapshot(BaseModel):
    """Run-level intended comparable start state."""

    schema_version: str = SCHEMA_VERSION
    workspace_type: str = "blank"
    git_commit: str | None = None
    dirty: bool | None = None
    config_hash: str = ""
    configuration_digests: dict[str, str] = Field(default_factory=dict)
    task_revisions: dict[str, str] = Field(default_factory=dict)
    python_version: str = ""
    setup_commands_digest: str | None = None
    guardrails_digest: str = ""
    sandbox_resource_limits: dict[str, str | int | float | bool | None] | None = None
    workspace_map: dict[str, str | None] | None = None
    # Run-level summary of the isolation level / network policy: set only when
    # every column and task agrees, ``None`` otherwise (never ``"mixed"``).
    sandbox_policy: str | None = None
    network_policy: str | None = None
    # Declared environment per column and task: ``{configuration_id: {task_id:
    # EffectiveEnvironment}}`` (architecture.md section 3.4.2). Empty on runs
    # planned before column-level environments.
    environments: dict[str, dict[str, EffectiveEnvironment]] = Field(default_factory=dict)
    toolchain_fingerprint: str | None = None
    fixture_digests: dict[str, str] = Field(default_factory=dict)
    # Per-configuration subject content digest evidence; null = nothing
    # mounted. Empty by default so pre-subject run.json files still parse.
    subjects: dict[str, SubjectEvidence | None] = Field(default_factory=dict)
    # Per-configuration, per-dimension digests for per-dimension comparability
    # (architecture.md section 7, GRO-1282). Empty on runs planned before the
    # feature; the decision layer reads an empty mapping as ``legacy``.
    dimension_digests: dict[str, dict[str, str]] = Field(default_factory=dict)
    timestamp: str = ""
    caveats: list[str] = Field(default_factory=list)


class ReplayCanonical(BaseModel):
    """Replay-affecting canonical inputs; excludes observation metadata."""

    schema_version: str = SCHEMA_VERSION
    tool_version: str = ""
    config_hash: str = ""
    task_ids: list[str] = Field(default_factory=list)
    task_revisions: dict[str, str] = Field(default_factory=dict)
    configuration_ids: list[str] = Field(default_factory=list)
    configuration_digests: dict[str, str] = Field(default_factory=dict)
    workspace_type: str = "blank"
    git_commit: str | None = None
    workspace_map: dict[str, str | None] | None = None
    workspace_fingerprint: str = ""
    setup_commands_digest: str | None = None
    guardrails_digest: str = ""
    max_concurrency: int = 1
    digest: str = ""


class CellSnapshot(BaseModel):
    """Observed cell execution start/end facts."""

    schema_version: str = SCHEMA_VERSION
    workspace_path: str = ""
    git_commit: str | None = None
    dirty: bool | None = None
    setup_exit_code: int | None = None
    timestamp: str = ""
    cleanup_status: str | None = None
    cleanup_error: str | None = None


@dataclass(frozen=True)
class WorkspaceObservation:
    """Bounded raw facts collected from a live workspace before validation.

    Environment owns collection and interpretation of provider output, but it
    deliberately does not know about ArtifactRef or run-directory layout.
    ArtifactStore turns this observation into durable, redacted references.
    """

    workspace_type: WorkspaceType
    diff_text: str | None = None
    diff_truncated: bool = False
    warnings: tuple[str, ...] = ()


class SnapshotGateResult(BaseModel):
    """Comparison result between intended and observed start state."""

    schema_version: str = SCHEMA_VERSION
    status: Literal["pass", "warn", "fail"] = "warn"
    mismatch_fields: list[str] = Field(default_factory=list)
    gate_version: str = "1.0"
    caveats: list[str] = Field(default_factory=list)
