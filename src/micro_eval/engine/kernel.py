"""Canonical execution kernel over RunPlan."""

from __future__ import annotations

import asyncio
import logging
import math
import random
from fractions import Fraction
from collections.abc import Callable, Sequence
from pathlib import Path

from micro_eval.engine.adapter import AgentAdapter
from micro_eval.engine.cell_lifecycle import CellLifecycle, FinalizedCell
from micro_eval.engine.subjects import (
    SubjectRoot, build_subject_redactor, default_subject_roots,
)
from micro_eval.engine.workspace import WorkspaceManager
from micro_eval.evaluation.llm_judge import resolve_judge, resolve_judge_client
from micro_eval.evaluation.validator import validate_cell
from micro_eval.models.run import CellResult, CellStatus, RunCell, RunPlan, RunRecord, StopReason
from micro_eval.store.artifact_store import ArtifactStore
from micro_eval.store.run_store import RunStore
from micro_eval.trace.process_provider import ProcessTraceProvider
from micro_eval.trace.provider import TraceProvider

logger = logging.getLogger(__name__)


def _decimal_usd(amount: float | None) -> Fraction:
    """A known cost as the exact decimal it was reported as; unknown or non-finite is 0.

    Costs and budgets are decimal amounts carried as floats. Summing the floats
    can land just below a budget the decimals reach (0.03 * 11 vs 0.33), and a
    fixed-precision Decimal sum rounds when magnitudes differ widely. The
    budget check sums the shortest decimal form of each float as a Fraction:
    exact, no rounding and no overflow.
    """
    if amount is None or not math.isfinite(amount) or amount < 0:
        return Fraction(0)
    return Fraction(repr(float(amount)))


class ExecutionKernel:
    """Execute RunPlan cells with bounded concurrency."""

    SUMMARY_LIMIT = 500

    def __init__(
        self,
        project_root: Path | str,
        on_cell_complete: Callable | None = None,
        cancel_requested: Callable[[], bool] | None = None,
        subject_roots: Sequence[SubjectRoot] | None = None,
    ):
        self.project_root = Path(project_root)
        self.run_store = RunStore(self.project_root)
        self._on_cell_complete = on_cell_complete
        self._cancel_requested = cancel_requested
        self._active_plan: RunPlan | None = None
        # None means "compute from the plan": default roots read the
        # operator's home, so a plan without subjects never touches it.
        self._declared_subject_roots = (
            None if subject_roots is None else list(subject_roots)
        )
        self.subject_roots: list[SubjectRoot] = []

    def _resolve_subject_roots(self, plan: RunPlan) -> list[SubjectRoot]:
        if self._declared_subject_roots is not None:
            return self._declared_subject_roots
        if any(cell.configuration.subject is not None for cell in plan.cells):
            return default_subject_roots(self.project_root)
        return []

    async def run(self, plan: RunPlan) -> RunRecord:
        """Execute all cells in a plan and persist canonical run artifacts."""
        # Kept for the per-cell isolation path so its failure results can
        # redact with the same plan-wide secret table as the lifecycle.
        self._active_plan = plan
        record = self.run_store.init_run(plan)
        run_dir = self.run_store.run_dir(plan.run_id, plan.output_dir)
        artifact_store = ArtifactStore(run_dir, artifact_cap_bytes=plan.guardrails.artifact_cap_bytes)
        snapshot_environments = plan.same_start_snapshot.environments if plan.same_start_snapshot else {}
        if plan.derived_argv or snapshot_environments:
            artifact_store.manifest.derived_argv = dict(plan.derived_argv)
            artifact_store.manifest.environments = {
                configuration_id: dict(per_task) for configuration_id, per_task in snapshot_environments.items()
            }
            artifact_store.save()
        adapter = AgentAdapter(
            output_cap_bytes=plan.guardrails.output_cap_bytes,
            artifact_cap_bytes=plan.guardrails.artifact_cap_bytes,
        )
        workspace_manager = WorkspaceManager(self.project_root, run_id=plan.run_id)
        trace_providers = self._trace_providers(plan)
        judge_client = resolve_judge_client(plan.judge)
        # Only explain the missing client; a resolved client needs no reason.
        judge_unavailable = resolve_judge(plan.judge)[1] if judge_client is None else None
        self.subject_roots = self._resolve_subject_roots(plan)
        lifecycle = CellLifecycle(
            project_root=self.project_root.resolve(),
            record=record,
            plan=plan,
            adapter=adapter,
            artifact_store=artifact_store,
            workspace_manager=workspace_manager,
            trace_providers=trace_providers,
            judge_client=judge_client,
            judge_unavailable=judge_unavailable,
            validator=validate_cell,
            subject_roots=self.subject_roots,
        )
        # Determine dispatch order. Randomization (opt-in) avoids order-effect bias
        # in serial / >2-way comparisons; the order (and seed) are recorded so the
        # run stays reproducible. Default off keeps deterministic plan order.
        cells = list(plan.cells)
        if plan.guardrails.randomize_execution_order:
            seed = random.randrange(2**32)
            random.Random(seed).shuffle(cells)
            record.execution_seed = seed
        pending = iter(cells)
        # Budget bookkeeping (architecture.md section 5.4.2). The total counts
        # only committed cells with a known cost; running cells are never
        # interrupted, so the run can overshoot by about max_concurrency - 1
        # cells. ``budget_stopped`` is set only when a cell was left unrun.
        budget_usd = plan.evaluation_contract.budget_limit_usd if plan.evaluation_contract else None
        budget = None if budget_usd is None else _decimal_usd(budget_usd)
        known_total = Fraction(0)
        budget_stopped = False

        async def dispatch_cells() -> None:
            nonlocal record, known_total, budget_stopped
            while True:
                # Only active workers take the next cell. Checking before each
                # dispatch lets in-flight cells finish without starting queued ones.
                if self._cancel_requested and self._cancel_requested():
                    return
                try:
                    cell = next(pending)
                except StopIteration:
                    return
                if budget is not None and known_total >= budget:
                    budget_stopped = True
                    return
                record.execution_order.append(cell.cell_id)
                finalized = await self._run_cell(cell, lifecycle, record)
                record = self.run_store.commit_cell(record, finalized)
                known_total += _decimal_usd(finalized.known_cost_usd)
                if self._on_cell_complete:
                    self._on_cell_complete(len(record.results), len(cells), finalized.result)

        tasks = [
            asyncio.create_task(dispatch_cells())
            for _ in range(min(plan.guardrails.max_concurrency, len(cells)))
        ]
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

        record.artifacts = artifact_store.manifest.artifacts
        record.evidence = artifact_store.manifest.evidence
        record.traces = artifact_store.manifest.traces
        # Cross-run comparability: warn when a configuration id was reused with
        # changed content vs a prior run (#2). Surfaced via snapshot caveats
        # so build_decision folds it into the decision's comparability caveats.
        if record.same_start_snapshot is not None:
            record.same_start_snapshot.caveats.extend(
                self.run_store.configuration_drift_caveats(record)
            )
        return self.run_store.finalize_run(
            record,
            cancelled=bool(self._cancel_requested and self._cancel_requested()),
            stop_reason=StopReason.budget_exceeded if budget_stopped else None,
        )

    async def _run_cell(
        self,
        cell: RunCell,
        lifecycle: CellLifecycle,
        record: RunRecord,
    ) -> FinalizedCell:
        """Isolate one cell so an unexpected error cannot abort sibling cells."""
        try:
            # CellLifecycle delegates process execution to adapter.invoke().
            return await lifecycle.execute(cell)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - per-cell isolation boundary.
            logger.error("Unexpected %s in cell %s; isolating as error result", type(exc).__name__, cell.cell_id)
            return FinalizedCell(
                result=self._isolated_failure_result(cell, record, exc, lifecycle),
                evaluations=(),
            )

    def _isolated_failure_result(
        self, cell: RunCell, record: RunRecord, exc: Exception,
        lifecycle: CellLifecycle | None = None,
    ) -> CellResult:
        """Build an error CellResult for an unexpected per-cell failure."""
        # str(exc) may carry secrets (paths, args); redact before persisting/
        # exposing with the same merged, plan-wide secret table the normal
        # lifecycle path uses (review round 7).
        redactor = build_subject_redactor(
            plan_cell.configuration
            for plan_cell in (self._active_plan.cells if self._active_plan else [])
        )
        if lifecycle is not None:
            # The cell's isolated codex paths and token values (GRO-1295).
            for name, value in lifecycle.cell_redaction_values(cell.cell_id):
                redactor.register(name, value)
        return CellResult(
            cell_id=cell.cell_id,
            run_id=record.id,
            task_id=cell.task.id,
            configuration_id=cell.configuration.id,
            configuration_name=cell.configuration.name,
            repetition=cell.repetition,
            status=CellStatus.error,
            score=0.0,
            pass_fail="fail",
            stderr_summary=redactor.redact(str(exc))[: self.SUMMARY_LIMIT],
            failure_mode=f"kernel_error:{exc.__class__.__name__}",
            cell_snapshot=getattr(getattr(exc, "prepared_workspace", None), "snapshot", None),
        )

    def _trace_providers(self, plan: RunPlan) -> list[TraceProvider]:
        """Resolve optional trace providers with process fallback."""
        providers: list[TraceProvider] = []
        if plan.trace.enabled and plan.trace.provider == "langfuse":
            try:
                from micro_eval.trace.langfuse_provider import LangfuseProvider

                langfuse = LangfuseProvider.from_env()
                if langfuse is not None:
                    providers.append(langfuse)
            except Exception:
                pass
        providers.append(ProcessTraceProvider())
        return providers
