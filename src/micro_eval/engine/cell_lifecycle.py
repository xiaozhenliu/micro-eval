"""Normal cell lifecycle shared by single and conversational invocations."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from micro_eval.engine.adapter import AdapterError, AgentAdapter, Redactor
from micro_eval.engine.change_manifest import (
    ManifestUnavailable,
    WorkspaceChanges,
    WorkspaceChangesResult,
    WorkspaceManifest,
    compute_changes,
    scan_workspace,
    task_needs_change_manifest,
)
from micro_eval.engine.claude_tool_tiers import TIER_TOOLS, tier_from_argv
from micro_eval.engine.codex_home import ISOLATION_CAVEAT, IsolatedCodexHomes
from micro_eval.engine.providers.base import IsolationLevel
from micro_eval.harness.catalog import is_derived
from micro_eval.engine.providers.os_policy import SHELL_PROFILE_CODEX_CLI, enable_shell_profile
from micro_eval.engine.providers.git_worktree import WorkspaceProviderError
from micro_eval.engine.providers.remote_files import TRANSFER_LIMIT
from micro_eval.engine.subjects import (
    SubjectError, SubjectMount, SubjectRoot, build_subject_redactor, mount_subject,
)
from micro_eval.engine.workspace import (
    PreparedWorkspace,
    SetupFailedError,
    WorkspaceError,
    WorkspaceManager,
    evaluate_snapshot_gate,
)
from micro_eval.evaluation.conversational_judge import score_conversation, simulate_conversation
from micro_eval.evaluation.llm_judge import JudgeClient, JudgeUnavailable, evaluate_cell_with_judge
from micro_eval.evaluation.validator import validate_cell
from micro_eval.models.artifact import EvidenceItem
from micro_eval.models.configuration import SubjectKind
from micro_eval.models.evaluation import EvaluationResult
from micro_eval.models.environment import CellSnapshot, SnapshotGateResult
from micro_eval.models.run import AdapterResult, CellResult, CellStatus, RunCell, RunPlan, RunRecord
from micro_eval.models.task import FILE_SCOPE_EXPECTATION_TYPES
from micro_eval.store.artifact_store import ArtifactStore
from micro_eval.trace.cost import agent_reported_cost, merge_cell_cost
from micro_eval.trace.provider import TraceProvider, collect_trace_with_fallback


@dataclass
class InvocationOutcome:
    """Facts returned by either invocation mode before common finalization."""

    adapter_result: AdapterResult
    redactor: Redactor
    conversation_test_case: object | None = None
    conversation_log: list[dict[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class FinalizedCell:
    """Stable result and evaluations after normal cleanup has completed."""

    result: CellResult
    evaluations: tuple[EvaluationResult, ...]
    # Engine-internal, never serialized: the before/after change list for
    # file-scope expectations, or None when the task declares none. Carries
    # no digests or file content.
    workspace_changes: WorkspaceChangesResult | None = None
    # Engine-internal: the effective known cost of this cell (highest-priority
    # source, as merged on its trace), or None when unknown. Judge cost is
    # never included. Only the budget check reads it.
    known_cost_usd: float | None = None


class CellLifecycle:
    """Deep normal-path module for one cell's prepare-to-commit facts.

    The scheduler sees only ``execute``. Single-turn and conversational
    invocation differ only in how they produce InvocationOutcome; all
    terminal observation, evidence, validation, judgment, and cleanup rules
    live in the shared finalization path below.
    """

    SUMMARY_LIMIT = 500

    def __init__(
        self,
        *,
        project_root: Path,
        record: RunRecord,
        plan: RunPlan,
        adapter: AgentAdapter,
        artifact_store: ArtifactStore,
        workspace_manager: WorkspaceManager,
        trace_providers: list[TraceProvider],
        judge_client: JudgeClient | None,
        judge_unavailable: JudgeUnavailable | None = None,
        validator: Callable = validate_cell,
        subject_roots: Sequence[SubjectRoot] | None = None,
    ) -> None:
        self.project_root = project_root
        self.record = record
        self.plan = plan
        self.adapter = adapter
        self.artifact_store = artifact_store
        self.workspace_manager = workspace_manager
        self.trace_providers = trace_providers
        self.judge_client = judge_client
        self.judge_unavailable = judge_unavailable
        self.validator = validator
        self.subject_roots = subject_roots
        # Isolated codex homes per cell id, kept so every redactor built for
        # that cell (including the kernel's failure path) can mask their paths
        # and token values (GRO-1295).
        self._cell_homes: dict[str, IsolatedCodexHomes] = {}
        # Setup outcomes seen so far per (configuration, task) column:
        # cell_id -> setup failed. Only the snapshot gate reads it, to tell a
        # setup difference between columns (declared) from one inside a column.
        self._column_setup_outcomes: dict[tuple[str, str], dict[str, bool]] = {}

    async def execute(self, cell: RunCell) -> FinalizedCell:
        """Run one cell through the normal lifecycle in its required order."""
        prepared: PreparedWorkspace | None = None
        finalized: FinalizedCell | None = None
        outcome: InvocationOutcome | None = None
        agent_invoked = False
        workspace_caveats: list[str] = []
        snapshot_gate: SnapshotGateResult | None = None
        subject_mount: SubjectMount | None = None
        start_manifest: WorkspaceManifest | ManifestUnavailable | None = None
        byte_limit = min(self.plan.guardrails.artifact_cap_bytes, TRANSFER_LIMIT)
        # This column's own environment for this task: never the task fields
        # alone and never another column's.
        workspace = cell.effective_workspace()
        try:
            try:
                if self._uses_conversation(cell) and workspace.isolation_level != IsolationLevel.logical:
                    raise WorkspaceError("conversational execution is supported only by logical workspaces")
                prepared = await self.workspace_manager.prepare_async(
                    cell_id=cell.cell_id,
                    workspace=workspace,
                    resource_limits=cell.environment.resource_limits if cell.environment else None,
                    output_dir=self.artifact_store.cell_dir(cell.cell_id),
                    caveats=workspace_caveats,
                )
                self._apply_claude_tool_sandbox(cell, prepared)
                await self._isolate_codex_homes(cell, prepared, workspace_caveats)
                snapshot_gate = self._snapshot_gate(cell, prepared, workspace_caveats)
                # Subject mounting is the last workspace mutation before the
                # agent starts; both invocation paths see the same mount.
                subject_mount = await self._mount_subject(cell, prepared, snapshot_gate, byte_limit)
                # Start manifest: after setup and subject mount, immediately
                # before the agent runs (no-op unless file-scope expectations).
                start_manifest = await self._capture_manifest(cell, prepared)
                if self._uses_conversation(cell):
                    outcome = await self._invoke_conversation(cell, prepared)
                    agent_invoked = True
                else:
                    adapter_result, redactor = await self.adapter.invoke(
                        agent=cell.configuration.agent,
                        input_payload=cell.task.input_payload,
                        cwd=prepared.path,
                        output_dir=self.artifact_store.cell_dir(cell.cell_id),
                        trace_id=cell.cell_id,
                        execution_context=prepared.execution_context,
                        result_format=cell.configuration.result_format,
                    )
                    outcome = InvocationOutcome(adapter_result=adapter_result, redactor=redactor)
                    # The executable was missing: no agent process ever ran.
                    agent_invoked = adapter_result.failure_mode != "command_not_found"
            except (WorkspaceError, WorkspaceProviderError, AdapterError, SubjectError) as exc:
                # Same redaction scope as the normal path: process secrets
                # merged with EVERY column's agent.env declarations (same
                # name with different values: all registered), so an error
                # message cannot echo any declared secret value (review
                # round 7 — the old update() here silently dropped the
                # process value for a redeclared name).
                redactor = self._cell_redactor(cell)
                outcome = InvocationOutcome(
                    adapter_result=AdapterResult(
                        status=CellStatus.error,
                        stderr=redactor.redact(str(exc)),
                        failure_mode="setup_failed" if isinstance(exc, SetupFailedError) else exc.__class__.__name__,
                        trace_id=cell.cell_id,
                        timed_out=bool(prepared and prepared.handle and prepared.handle.metadata.get("execution_timed_out") == "true"),
                    ),
                    redactor=redactor,
                )
                prepared = prepared or getattr(exc, "prepared_workspace", None)
                if prepared is None:
                    prepared = PreparedWorkspace(
                        path=self.project_root,
                        snapshot=CellSnapshot(
                            workspace_path=str(self.project_root), timestamp=self.record.created_at,
                        ),
                        cleanup_kind="none",
                    )
            if snapshot_gate is None:
                snapshot_gate = self._snapshot_gate(cell, prepared, workspace_caveats)
            self._note_codex_login_refresh(prepared, snapshot_gate, agent_invoked)
            finalized = await self._finalize_live(
                cell, prepared, outcome, snapshot_gate, subject_mount, start_manifest,
                agent_invoked=agent_invoked,
            )
            return finalized
        except BaseException as exc:
            if prepared is not None:
                exc.prepared_workspace = prepared
            raise
        finally:
            # Re-read the isolated login copy while it still exists, so the
            # kernel's failure path keeps masking refreshed tokens (GRO-1295).
            self.cell_redaction_values(cell.cell_id)
            if prepared is not None and prepared.cleanup_kind != "none":
                snapshot = await self.workspace_manager.cleanup_workspace_async(prepared)
                if outcome is not None and snapshot.cleanup_error:
                    snapshot.cleanup_error = outcome.redactor.redact(snapshot.cleanup_error)
                if finalized is not None:
                    finalized.result.cell_snapshot = snapshot
                    if snapshot.cleanup_status == "cleanup_failed":
                        gate = finalized.result.snapshot_gate_result
                        gate.status = "warn"
                        gate.caveats.append("workspace cleanup failed; inspect cleanup_error")

    def _cell_redactor(self, cell: RunCell) -> Redactor:
        """Plan-wide secret table plus this cell's isolated values (GRO-1295)."""
        redactor = build_subject_redactor(
            plan_cell.configuration for plan_cell in self.plan.cells
        )
        for name, value in self.cell_redaction_values(cell.cell_id):
            redactor.register(name, value)
        return redactor

    def cell_redaction_values(self, cell_id: str) -> list[tuple[str, str]]:
        """Isolated homes' paths and token values for one cell (empty if none).

        Re-reads the login copy when it is still readable, so the kernel's
        failure path masks refreshed tokens as well.
        """
        homes = self._cell_homes.get(cell_id)
        return homes.refresh_redaction_values() if homes is not None else []

    async def _capture_manifest(
        self, cell: RunCell, prepared: PreparedWorkspace
    ) -> WorkspaceManifest | ManifestUnavailable | None:
        """Scan the live local workspace; None when the task needs no manifest."""
        if not task_needs_change_manifest(cell.task.expectations):
            return None
        context = prepared.execution_context
        if prepared.cleanup_kind == "none" or prepared.handle is None or context is None:
            return ManifestUnavailable("workspace_not_ready")
        if context.is_remote:
            return ManifestUnavailable("remote_provider_unsupported")
        exclude = [prepared.handle.metadata.get("subject_mount_path", "")]
        try:
            return await asyncio.to_thread(scan_workspace, prepared.path, exclude=exclude)
        except Exception as exc:  # noqa: BLE001 - unavailable, never partial.
            return ManifestUnavailable(f"scan_failed:{exc.__class__.__name__}")

    async def _workspace_changes(
        self,
        cell: RunCell,
        prepared: PreparedWorkspace,
        start_manifest: WorkspaceManifest | ManifestUnavailable | None,
    ) -> WorkspaceChangesResult | None:
        """End scan plus diff; None when the task needs no manifest."""
        if not task_needs_change_manifest(cell.task.expectations):
            return None
        if start_manifest is None:
            # Enabled but the agent never started (workspace/mount failure).
            return ManifestUnavailable("workspace_not_ready")
        if isinstance(start_manifest, ManifestUnavailable):
            return compute_changes(start_manifest, start_manifest)
        end_manifest = await self._capture_manifest(cell, prepared)
        assert end_manifest is not None
        # Off the event loop: the diff and link analysis are CPU-bound.
        return await asyncio.to_thread(compute_changes, start_manifest, end_manifest)

    async def _isolate_codex_homes(
        self, cell: RunCell, prepared: PreparedWorkspace, workspace_caveats: list[str]
    ) -> None:
        """Give a codex-cli cell its own ``CODEX_HOME`` and empty ``HOME`` (GRO-1295).

        Blocks user-level skills (``$CODEX_HOME/skills``, ``$HOME/.agents/skills``)
        for every column. Only codex-cli cells with a local workspace are
        touched; a remote cell runs in a fresh sandbox with no operator home.
        The fixed isolation caveat, plus a fixed warning when no login could be
        copied, goes into the cell's gate caveats; nothing about the login
        file's content or location is recorded.
        """
        context = prepared.execution_context
        if cell.configuration.harness != "codex-cli" or context is None or context.is_remote:
            return
        await context.prepare_output(self.artifact_store.cell_dir(cell.cell_id))
        homes = await context.prepare_isolated_codex_homes(os.environ)
        self._cell_homes[cell.cell_id] = homes
        workspace_caveats.extend([ISOLATION_CAVEAT, *homes.warnings])
        handle = prepared.handle
        if handle is not None and handle.isolation_level == IsolationLevel.os_policy:
            # Adds only the read-only preference-service IPC codex needs to
            # start; the writable paths stay the workspace and the staging
            # area that already holds the isolated homes.
            enable_shell_profile(handle, SHELL_PROFILE_CODEX_CLI)

    @staticmethod
    def _note_codex_login_refresh(
        prepared: PreparedWorkspace, snapshot_gate: SnapshotGateResult, agent_invoked: bool
    ) -> None:
        """Warn (never write back) when Codex refreshed the isolated login copy."""
        context = prepared.execution_context
        homes = context.isolated_homes if context is not None else None
        if homes is None or not agent_invoked:
            return
        warning = homes.refresh_warning()
        if warning is not None:
            snapshot_gate.caveats.append(warning)
            if snapshot_gate.status == "pass":
                snapshot_gate.status = "warn"

    @staticmethod
    def _apply_claude_tool_sandbox(cell: RunCell, prepared: PreparedWorkspace) -> None:
        """Hold a quick-compare Claude column to the sandbox its task asked for.

        A column whose argv is a recognised quick-compare tier and whose task
        requests ``os_policy`` must really run under it. WorkspaceManager
        degrades to ``logical`` when no OS sandbox exists at run time; for
        these columns that is a failure (the member confirmed a sandboxed
        run), never a silent unsandboxed one. The columns of one task all get
        the ``claude_code_shell`` profile so the sandbox is not a second
        difference between them. The profile only redirects Claude Code's
        scratch directory into the cell's private output staging area; it
        widens no host path.
        """
        if tier_from_argv(cell.configuration.agent.command) is None:
            return
        if cell.effective_workspace().isolation_level != IsolationLevel.os_policy:
            return
        handle = prepared.handle
        if handle is None or handle.isolation_level != IsolationLevel.os_policy:
            raise WorkspaceError(
                "tool permission tier requires the os_policy sandbox, which was "
                "unavailable when the cell started; the agent was not run"
            )
        enable_shell_profile(handle)

    def _snapshot_gate(
        self,
        cell: RunCell,
        prepared: PreparedWorkspace,
        workspace_caveats: list[str],
    ) -> SnapshotGateResult:
        """Evaluate the prepared start before invoking the agent."""
        column = self._column_setup_outcomes.setdefault((cell.configuration.id, cell.task.id), {})
        siblings = [failed for cell_id, failed in column.items() if cell_id != cell.cell_id]
        snapshot_gate = evaluate_snapshot_gate(
            self.record.same_start_snapshot,
            prepared.snapshot,
            task_id=cell.task.id,
            configuration_id=cell.configuration.id,
            sibling_setup_failed=siblings,
        )
        if prepared.snapshot.setup_exit_code is not None:
            column[cell.cell_id] = prepared.snapshot.setup_exit_code != 0
        if workspace_caveats:
            snapshot_gate.caveats.extend(dict.fromkeys(workspace_caveats))
            if snapshot_gate.status == "pass":
                snapshot_gate.status = "warn"
        return snapshot_gate

    def _uses_conversation(self, cell: RunCell) -> bool:
        return bool(
            self.plan.judge.enabled
            and self.plan.judge.provider == "deepeval_conversational"
            and cell.task.scenario is not None
        )

    async def _mount_subject(
        self,
        cell: RunCell,
        prepared: PreparedWorkspace,
        snapshot_gate: SnapshotGateResult,
        byte_limit: int,
    ) -> SubjectMount | None:
        """Mount the cell's declared subject between setup and the agent.

        A configuration without a subject performs no filesystem work. A
        digest drift between plan and mount downgrades the gate to ``warn``
        with ``subject_digest`` in ``mismatch_fields`` (R6); the cell still
        runs. Hard failures propagate as :class:`SubjectError` so the cell
        ends in error with the agent never started.
        """
        spec = cell.configuration.subject
        if spec is None:
            return None
        if prepared.execution_context is None:
            raise WorkspaceError("subject mount has no provider execution context")
        if spec.kind != SubjectKind.skill:
            # Defence in depth behind the plan-time check: prompt is mounted
            # for claude-code only, instructions for claude-code and codex-cli.
            allowed = (
                {"claude-code", "codex-cli"} if spec.kind == SubjectKind.instructions
                else {"claude-code"}
            )
            # A custom column mounts the kinds its own ``mount`` declares.
            declared = (
                not is_derived(cell.configuration.harness)
                and cell.configuration.mount is not None
                and cell.configuration.mount.has_rule(spec.kind.value)
            )
            if cell.configuration.harness not in allowed and not declared:
                raise SubjectError(
                    f"configuration {cell.configuration.id}: subject kind "
                    f"'{spec.kind.value}' is not supported by this column's harness",
                    reason="subject_kind_unsupported",
                )
            if spec.kind == SubjectKind.prompt and not prepared.execution_context.is_remote:
                # Staging must exist before the prompt file is written; the
                # adapter's later prepare_output call returns the same dir.
                await prepared.execution_context.prepare_output(
                    self.artifact_store.cell_dir(cell.cell_id)
                )
        mounted = await mount_subject(
            spec, self.subject_roots or (), prepared.execution_context,
            byte_limit=byte_limit,
            harness=cell.configuration.harness,
            mount=cell.configuration.mount,
            # Plan-wide scope: a secret declared in ANY column's agent.env is
            # a secret value for every column's mount evidence, matching the
            # plan-time snapshot redaction (review round 6, finding 3).
            redactor=self._cell_redactor(cell),
        )
        intended = (self.record.same_start_snapshot.subjects or {}).get(cell.configuration.id)
        if intended is not None and intended.digest != mounted.digest:
            snapshot_gate.mismatch_fields.append("subject_digest")
            snapshot_gate.caveats.append("subject content changed between plan and cell start")
            if snapshot_gate.status == "pass":
                snapshot_gate.status = "warn"
        return mounted

    def _tool_permissions_evidence(
        self, cell: RunCell, prepared: PreparedWorkspace, evidence_prefix: str,
        *, agent_invoked: bool = True,
    ) -> EvidenceItem | None:
        """Per-cell ``tool_permissions`` evidence (GRO-1238).

        Written for columns above ``edit`` and for every column of a run whose
        quick compare recorded confirmations; an edit/edit run gets none.
        Metadata holds only constants, enum values and booleans, never user
        text, so it needs no redaction.
        """
        tier = tier_from_argv(cell.configuration.agent.command)
        confirmations = (
            self.plan.server_context.tool_permissions if self.plan.server_context else None
        )
        if tier is None or (tier == "edit" and confirmations is None):
            return None
        handle = prepared.handle
        workspace = cell.effective_workspace()
        requested = workspace.isolation_level.value
        effective = handle.isolation_level.value if handle is not None else None
        network_requested = workspace.network_policy.value if workspace.network_policy else None
        # The agent never ran when the cell failed before invocation (sandbox
        # unavailable at run time, subject mount failure, workspace error);
        # the evidence must not describe such a cell as an unsandboxed run.
        blocked = not agent_invoked
        profile = handle.metadata.get("sandbox_profile") if handle is not None else None
        extra_paths = (
            handle.metadata.get("sandbox_extra_writable_paths", "[]") if handle is not None else "[]"
        )
        metadata: dict[str, str | int | float | bool | None] = {
            "tier": tier,
            "allowed_tools": ",".join(TIER_TOOLS[tier]),
            "isolation_requested": requested,
            "isolation_effective": effective,
            "network_requested": network_requested,
            "network_effective": handle.metadata.get("network_policy") if handle is not None else None,
            "sandbox_provider": handle.provider_name if handle is not None else None,
            "sandbox_profile": profile,
            "extra_writable_paths": extra_paths,
            "agent_started": not blocked,
            "unsandboxed": tier == "shell" and not blocked and effective != IsolationLevel.os_policy.value,
            "confirmed_tools": None if confirmations is None else confirmations.confirmed_tools,
            "confirmed_unsandboxed": (
                None if confirmations is None else confirmations.confirmed_unsandboxed
            ),
        }
        return EvidenceItem(
            evidence_id=f"{evidence_prefix}::tool-permissions",
            kind="tool_permissions",
            cell_id=cell.cell_id,
            status="error" if blocked else "passed",
            severity="warning" if blocked else "info",
            summary=(
                f"{'blocked, agent not started: cell failed before the agent ran; ' if blocked else ''}"
                f"tool tier {tier}; allowed tools: {','.join(TIER_TOOLS[tier]) or 'edit only'}; "
                f"isolation requested={requested} effective={effective}"
            ),
            metadata=metadata,
        )

    async def _invoke_conversation(
        self, cell: RunCell, prepared: PreparedWorkspace
    ) -> InvocationOutcome:
        """Run the conversational adapter only; scoring stays in finalization."""
        cell_dir = self.artifact_store.cell_dir(cell.cell_id)
        if prepared.execution_context is None:
            raise WorkspaceError("conversation has no provider execution context")
        execution_output = await prepared.execution_context.prepare_output(cell_dir)
        env, redactor = self.adapter.build_env(
            cell.configuration.agent,
            execution_output,
            execution_output / "output.txt",
            cell.cell_id,
        )
        # Same isolated codex homes as the single-turn path (GRO-1295): every
        # turn must run without the operator's user-level skills.
        for name, value in prepared.execution_context.agent_env.items():
            env[name] = value
        homes = prepared.execution_context.isolated_homes
        if homes is not None:
            for name, value in homes.redaction_values():
                redactor.register(name, value)

        def register_refreshed_values() -> None:
            # The bridge has stopped: register the login copy's current token
            # values before any captured text is redacted, logged or persisted.
            if homes is not None:
                for name, value in homes.refresh_redaction_values():
                    redactor.register(name, value)

        started = time.monotonic()
        bridge = prepared.execution_context.create_conversation_bridge(
            agent=cell.configuration.agent, env=env,
            turn_timeout_s=self.plan.judge.turn_timeout_s,
        )
        simulation = await simulate_conversation(
            cell=cell,
            config=self.plan.judge,
            agent=cell.configuration.agent,
            cwd=prepared.path,
            env=env,
            redactor=redactor,
            bridge=bridge,
            after_bridge_stop=register_refreshed_values,
        )
        if simulation is None:
            return InvocationOutcome(
                adapter_result=AdapterResult(
                    status=CellStatus.error,
                    stderr="conversation simulation failed",
                    failure_mode="conversation_simulation_failed",
                    trace_id=cell.cell_id,
                    latency_s=time.monotonic() - started,
                ),
                redactor=redactor,
            )
        test_case, adapter_result, conversation_log = simulation
        adapter_result.latency_s = time.monotonic() - started
        adapter_result.stderr = redactor.redact(adapter_result.stderr)
        if homes is not None:
            # Turns were redacted before the re-read; mask refreshed values in
            # every copy that is persisted or sent to the judge.
            adapter_result.output = redactor.redact(adapter_result.output)
            if conversation_log:
                conversation_log = json.loads(redactor.redact(json.dumps(conversation_log)))
            for turn in getattr(test_case, "turns", None) or []:
                content = getattr(turn, "content", None)
                if isinstance(content, str):
                    turn.content = redactor.redact(content)
        return InvocationOutcome(
            adapter_result=adapter_result,
            redactor=redactor,
            conversation_test_case=test_case,
            conversation_log=conversation_log,
        )

    async def _finalize_live(
        self,
        cell: RunCell,
        prepared: PreparedWorkspace,
        outcome: InvocationOutcome,
        snapshot_gate: SnapshotGateResult,
        subject_mount: SubjectMount | None = None,
        start_manifest: WorkspaceManifest | ManifestUnavailable | None = None,
        agent_invoked: bool = True,
    ) -> FinalizedCell:
        """Observe, persist, validate, judge, clean, and return stable facts."""
        cell_dir = self.artifact_store.cell_dir(cell.cell_id)
        adapter_result = outcome.adapter_result
        redactor = outcome.redactor

        # This is intentionally the first post-invocation workspace operation.
        # Validators may mutate the workspace, so their side effects must not
        # contaminate the validation-before-state diff.
        observation = self.workspace_manager.observe_final(
            prepared,
            byte_limit=self.plan.guardrails.artifact_cap_bytes,
        )
        # Same position as observe_final: before any validator command can
        # mutate the workspace. S3 consumes ``workspace_changes``.
        workspace_changes = await self._workspace_changes(cell, prepared, start_manifest)
        all_caveats = list(observation.warnings)
        if observation.diff_truncated:
            all_caveats.append("diff_truncated")
        if all_caveats:
            snapshot_gate.caveats.extend(dict.fromkeys(all_caveats))
            if snapshot_gate.status == "pass":
                snapshot_gate.status = "warn"

        workspace_artifacts = list(
            self.artifact_store.persist_workspace_observation(
                cell.cell_id, observation, redactor
            )
        )
        artifacts = list(workspace_artifacts)
        changes_artifact = None
        if isinstance(workspace_changes, WorkspaceChanges):
            changes_artifact = self.artifact_store.persist_workspace_changes(
                cell.cell_id, workspace_changes, redactor
            )
            artifacts.append(changes_artifact)
        if outcome.conversation_log:
            conversation_artifact = self.artifact_store.write_text(
                cell.cell_id,
                "conversation",
                "conversation.json",
                json.dumps(outcome.conversation_log, indent=2, ensure_ascii=False),
            )
            artifacts.append(conversation_artifact)
        else:
            conversation_artifact = None

        artifacts.extend(
            [
                self.artifact_store.write_text(
                    cell.cell_id, "stdout", "stdout.txt", adapter_result.stdout
                ),
                self.artifact_store.write_text(
                    cell.cell_id, "stderr", "stderr.txt", adapter_result.stderr
                ),
            ]
        )
        if adapter_result.output:
            artifacts.append(
                self.artifact_store.write_text(
                    cell.cell_id, "output", "output.txt", adapter_result.output
                )
            )
        if adapter_result.structured_output is not None:
            # Already redacted by the adapter; the store records an over-cap
            # document as skipped_oversized instead of keeping a cut-off one.
            artifacts.append(
                self.artifact_store.persist_harness_output(
                    cell.cell_id, adapter_result.structured_output
                )
            )
        if adapter_result.output_artifacts:
            artifacts.extend(
                self.artifact_store.index_existing_outputs(
                    cell.cell_id,
                    exclude_names={"input.txt", "stdout.txt", "stderr.txt", "output.txt"},
                    include_paths=adapter_result.output_artifacts,
                )
            )

        evidence_prefix = f"{cell.cell_id}::evidence"
        process_evidence = EvidenceItem(
            evidence_id=f"{evidence_prefix}::process",
            kind="process",
            source_kind="artifact_ref",
            source_ref=next(
                (artifact.artifact_id for artifact in artifacts if artifact.kind == "stdout"),
                artifacts[0].artifact_id if artifacts else None,
            ),
            cell_id=cell.cell_id,
            status="passed" if adapter_result.status == CellStatus.passed else "error",
            severity="info" if adapter_result.status == CellStatus.passed else "warning",
            summary=f"status={adapter_result.status.value} exit_code={adapter_result.exit_code}",
            artifact_refs=[artifact.artifact_id for artifact in artifacts],
            metadata={
                "exit_code": adapter_result.exit_code,
                "latency_s": adapter_result.latency_s,
                "timed_out": adapter_result.timed_out,
                "trace_id": adapter_result.trace_id,
            },
        )
        self.artifact_store.add_evidence(process_evidence)

        workspace_evidence = EvidenceItem(
            evidence_id=f"{evidence_prefix}::workspace",
            kind="workspace_observation",
            source_kind="artifact_ref",
            source_ref=workspace_artifacts[0].artifact_id if workspace_artifacts else None,
            cell_id=cell.cell_id,
            status="passed" if not observation.warnings else "warning",
            severity="info" if not observation.warnings else "warning",
            summary=redactor.redact(
                "workspace observation "
                f"type={observation.workspace_type.value}; "
                f"diff={'present' if observation.diff_text else 'none'}; "
                f"warnings={','.join(observation.warnings) or 'none'}"
            )[: self.SUMMARY_LIMIT],
            artifact_refs=[artifact.artifact_id for artifact in workspace_artifacts],
            metadata={
                "workspace_type": observation.workspace_type.value,
                "diff_truncated": observation.diff_truncated,
                "warning_count": len(observation.warnings),
                "provider": prepared.handle.provider_name if prepared.handle else None,
                "isolation_requested": cell.effective_workspace().isolation_level.value,
                "isolation_effective": prepared.handle.isolation_level.value if prepared.handle else None,
                "network_requested": (
                    cell.effective_workspace().network_policy.value if cell.effective_workspace().network_policy else None
                ),
                "network_effective": prepared.handle.metadata.get("network_policy") if prepared.handle else None,
            },
        )
        self.artifact_store.add_evidence(workspace_evidence)

        trace_refs: list[str] = []
        trace = collect_trace_with_fallback(
            self.trace_providers,
            cell=cell,
            result=adapter_result,
            redactor=redactor,
        )
        trace = merge_cell_cost(
            trace,
            agent_reported_cost(cell.configuration.harness, adapter_result),
            trace_id=adapter_result.trace_id or cell.cell_id,
            cost_warning=adapter_result.cost_warning,
        )
        if trace is not None:
            self.artifact_store.add_trace(trace)
            trace_refs.append(f"{trace.provider}:{trace.trace_id}")

        snapshot_evidence = EvidenceItem(
            evidence_id=f"{evidence_prefix}::snapshot-gate",
            kind="snapshot",
            cell_id=cell.cell_id,
            status="passed" if snapshot_gate.status == "pass" else "failed",
            severity="info" if snapshot_gate.status == "pass" else "critical",
            summary=redactor.redact(
                "snapshot gate "
                f"{snapshot_gate.status}; "
                f"mismatches={','.join(snapshot_gate.mismatch_fields) or 'none'}"
            )[: self.SUMMARY_LIMIT],
            metadata={
                "gate_status": snapshot_gate.status,
                "mismatch_count": len(snapshot_gate.mismatch_fields),
                "caveat_count": len(snapshot_gate.caveats),
            },
        )
        self.artifact_store.add_evidence(snapshot_evidence)

        subject_mount_evidence: EvidenceItem | None = None
        if subject_mount is not None:
            # Strings pass through this cell's redactor; lengths match the
            # evidence field limits so the item stays a faithful copy.
            subject_mount_evidence = EvidenceItem(
                evidence_id=f"{evidence_prefix}::subject-mount",
                kind="subject_mount",
                cell_id=cell.cell_id,
                status="passed",
                severity="info",
                summary=redactor.redact(
                    f"subject {subject_mount.kind} {subject_mount.root_alias}:"
                    f"{subject_mount.relative_path} mounted at {subject_mount.mount_path} "
                    f"({subject_mount.file_count} files, {subject_mount.total_bytes} bytes, "
                    f"digest {subject_mount.digest[:8]})"
                )[: self.SUMMARY_LIMIT],
                metadata={
                    "kind": subject_mount.kind,
                    "root_alias": subject_mount.root_alias,
                    "relative_path": redactor.redact(subject_mount.relative_path),
                    "name": redactor.redact(subject_mount.name),
                    "version": (
                        None if subject_mount.version is None
                        else redactor.redact(subject_mount.version)
                    ),
                    "digest": subject_mount.digest,
                    "file_count": subject_mount.file_count,
                    "total_bytes": subject_mount.total_bytes,
                    "mount_path": subject_mount.mount_path,
                    # instructions only; digest of the replaced content, never the content
                    **(
                        {} if subject_mount.replaced is None else {
                            "replaced": subject_mount.replaced,
                            "replaced_sha256": subject_mount.replaced_sha256,
                        }
                    ),
                },
            )
            self.artifact_store.add_evidence(subject_mount_evidence)

        # Validation must run against the same live workspace that was
        # observed above. Cleanup is deliberately below all evaluation work.
        # Only passed when collected, so validators without this kwarg keep working.
        validator_extra = (
            {} if workspace_changes is None else {"workspace_changes": workspace_changes}
        )
        validation, validation_evidence = await self.validator(
            cell=cell,
            adapter_result=adapter_result,
            cell_dir=cell_dir,
            evidence_prefix=evidence_prefix,
            redactor=redactor,
            workspace_dir=prepared.path,
            execution_context=prepared.execution_context,
            **validator_extra,
            execution_available=(
                prepared.cleanup_kind != "none" and prepared.snapshot.cleanup_status is None
                and (prepared.handle is None or (
                    prepared.handle.metadata.get("sandbox_cleanup") not in {"confirmed", "failed"}
                    and prepared.handle.metadata.get("execution_unavailable") != "true"
                    and prepared.handle.metadata.get("execution_timed_out") != "true"
                ))
            ),
        )
        for evidence in validation_evidence:
            if (
                changes_artifact is not None
                and evidence.metadata.get("expectation_type") in FILE_SCOPE_EXPECTATION_TYPES
            ):
                evidence.source_kind = "artifact_ref"
                evidence.source_ref = changes_artifact.artifact_id
                evidence.artifact_refs = [changes_artifact.artifact_id]
            self.artifact_store.add_evidence(evidence)

        evaluations = [validation]
        judge_evidence: EvidenceItem | None = None
        if outcome.conversation_test_case is not None:
            if validation.pass_fail != "fail" and adapter_result.status not in {CellStatus.error, CellStatus.timeout}:
                scored = await score_conversation(
                    cell=cell,
                    config=self.plan.judge,
                    test_case=outcome.conversation_test_case,
                    turn_count=len(outcome.conversation_log) // 2,
                    redactor=redactor,
                    evidence_prefix=evidence_prefix,
                )
                if scored is not None:
                    judge_evaluation, judge_evidence = scored
                    evaluations.append(judge_evaluation)
        else:
            judged = evaluate_cell_with_judge(
                cell=cell,
                adapter_result=adapter_result,
                validation=validation,
                validation_evidence=validation_evidence,
                config=self.plan.judge,
                redactor=redactor,
                evidence_prefix=evidence_prefix,
                client=self.judge_client,
                unavailable=self.judge_unavailable,
            )
            if judged is not None:
                judge_evaluation, judge_evidence = judged
                if judge_evaluation is not None:
                    evaluations.append(judge_evaluation)
        if judge_evidence is not None:
            self.artifact_store.add_evidence(judge_evidence)

        evidence_items = [process_evidence, workspace_evidence, snapshot_evidence]
        if subject_mount_evidence is not None:
            evidence_items.append(subject_mount_evidence)
        tool_permissions_evidence = self._tool_permissions_evidence(
            cell, prepared, evidence_prefix, agent_invoked=agent_invoked,
        )
        if tool_permissions_evidence is not None:
            self.artifact_store.add_evidence(tool_permissions_evidence)
            evidence_items.append(tool_permissions_evidence)
        evidence_items.extend(validation_evidence)
        if judge_evidence is not None:
            evidence_items.append(judge_evidence)

        final_evaluation = evaluations[-1]
        if outcome.conversation_test_case is not None:
            if adapter_result.status in {CellStatus.error, CellStatus.timeout}:
                cell_status = adapter_result.status
                cell_pass_fail = None
                cell_score = None
            else:
                cell_status = (
                    CellStatus.failed
                    if final_evaluation.pass_fail == "fail"
                    else adapter_result.status
                )
                cell_pass_fail = final_evaluation.pass_fail
                cell_score = final_evaluation.score
        else:
            cell_status = adapter_result.status
            if cell_status == CellStatus.passed and validation.pass_fail == "fail":
                cell_status = CellStatus.failed
            cell_pass_fail = validation.pass_fail
            cell_score = validation.score

        result = CellResult(
            cell_id=cell.cell_id,
            run_id=self.record.id,
            task_id=cell.task.id,
            configuration_id=cell.configuration.id,
            configuration_name=cell.configuration.name,
            repetition=cell.repetition,
            status=cell_status,
            score=cell_score,
            pass_fail=cell_pass_fail,
            output_summary=adapter_result.output[: self.SUMMARY_LIMIT],
            stdout_summary=adapter_result.stdout[: self.SUMMARY_LIMIT],
            stderr_summary=adapter_result.stderr[: self.SUMMARY_LIMIT],
            exit_code=adapter_result.exit_code,
            latency_s=adapter_result.latency_s,
            failure_mode=adapter_result.failure_mode,
            stdout_truncated=adapter_result.stdout_truncated,
            stderr_truncated=adapter_result.stderr_truncated,
            output_truncated=adapter_result.output_truncated,
            artifact_refs=[artifact.artifact_id for artifact in artifacts],
            evidence_refs=[item.evidence_id for item in evidence_items],
            evaluation_refs=[item.evaluation_id for item in evaluations],
            trace_refs=trace_refs,
            cell_snapshot=prepared.snapshot,
            snapshot_gate_result=snapshot_gate,
            subject_mount=None if subject_mount is None else subject_mount.model_copy(update={
                "relative_path": redactor.redact(subject_mount.relative_path),
                "name": redactor.redact(subject_mount.name),
                "version": (
                    None if subject_mount.version is None
                    else redactor.redact(subject_mount.version)
                ),
                "mount_path": redactor.redact(subject_mount.mount_path),
            }),
            conversation_turns=len(outcome.conversation_log) // 2,
            conversation_ref=conversation_artifact.artifact_id if conversation_artifact else None,
        )
        return FinalizedCell(
            result=result,
            evaluations=tuple(evaluations),
            workspace_changes=workspace_changes,
            known_cost_usd=(
                trace.cost.amount if trace is not None and trace.cost is not None else None
            ),
        )
