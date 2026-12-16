"""Pure aggregation helpers for repetitions and decision statistics."""

from __future__ import annotations

from math import comb
from statistics import mean, median
from typing import Literal

from micro_eval.models.artifact import TraceRef
from micro_eval.models.decision import AggregationResult, ConfigurationStats, CostMetric
from micro_eval.models.run import CellResult, CellStatus

DenominatorPolicy = Literal["include_failed", "exclude_failed"]

# A cell whose workspace setup failed never reached the agent; it is not an
# agent sample under any denominator policy (architecture.md 3.4.2).
SETUP_FAILED = "setup_failed"


def build_aggregation(
    results: list[CellResult],
    *,
    traces: list[TraceRef] | None = None,
    denominator_policy: DenominatorPolicy = "include_failed",
) -> AggregationResult:
    """Aggregate cell results into pass@k/pass^k and honest stats."""
    by_config: dict[str, list[CellResult]] = {}
    for result in results:
        by_config.setdefault(result.configuration_id, []).append(result)

    # Traces are matched to cells by trace_id == cell_id (the adapter always sets
    # trace_id to the cell id). The UI recomputeDecision mirrors this; see #9 (the
    # spec's distinct trace_id format would break this matching, so code is canonical).
    trace_by_id = {trace.trace_id: trace for trace in traces or []}
    per_configuration = {
        config_id: aggregate_configuration(
            results,
            traces=[trace_by_id[result.cell_id] for result in results if result.cell_id in trace_by_id],
            denominator_policy=denominator_policy,
        )
        for config_id, results in by_config.items()
    }
    return AggregationResult(
        per_configuration=per_configuration,
        total_cost=aggregate_run_cost(list(per_configuration.values())),
    )


def aggregate_configuration(
    results: list[CellResult],
    *,
    traces: list[TraceRef] | None = None,
    denominator_policy: DenominatorPolicy = "include_failed",
) -> ConfigurationStats:
    """Aggregate all cells for one configuration."""
    n_cells = len(results)
    successful_results = [result for result in results if result.status in {CellStatus.passed, CellStatus.failed}]
    n_successful = len(successful_results)
    caveats: list[str] = []
    by_task: dict[str, list[CellResult]] = {}
    for result in results:
        by_task.setdefault(result.task_id, []).append(result)
    if any(
        len(_denominator_results(task_results, denominator_policy)) < 3
        for task_results in by_task.values()
    ):
        caveats.append("low_sample")

    denominator_results = _denominator_results(results, denominator_policy)
    denominator = len(denominator_results)
    passed = sum(1 for result in denominator_results if _is_pass(result))
    has_binary_signal = any(_has_binary_outcome(result) for result in denominator_results)
    if any(result.failure_mode == SETUP_FAILED for result in results):
        caveats.append("setup_failed_excluded")
    pass_rate = passed / denominator if has_binary_signal and denominator else None
    pass_at_k = _pass_at_k(denominator, passed) if pass_rate is not None else None
    pass_hat_k = _pass_hat_k(denominator, pass_rate) if pass_rate is not None else None

    latencies = [result.latency_s * 1000.0 for result in results]
    return ConfigurationStats(
        n_cells=n_cells,
        n_successful=n_successful,
        pass_rate=pass_rate,
        pass_at_k=pass_at_k,
        pass_hat_k=pass_hat_k,
        mean_latency_ms=mean(latencies) if latencies else None,
        median_latency_ms=median(latencies) if latencies else None,
        total_cost=_aggregate_cost(traces or [], n_cells),
        denominator_policy=denominator_policy,
        caveats=caveats,
    )


def _has_binary_outcome(result: CellResult) -> bool:
    return result.pass_fail in {"pass", "fail"} or result.status in {CellStatus.passed, CellStatus.failed}


def _denominator_results(
    results: list[CellResult], denominator_policy: DenominatorPolicy
) -> list[CellResult]:
    ran = [result for result in results if result.failure_mode != SETUP_FAILED]
    if denominator_policy == "include_failed":
        return ran
    return [result for result in ran if result.status in {CellStatus.passed, CellStatus.failed}]


def _is_pass(result: CellResult) -> bool:
    if result.pass_fail is not None:
        return result.pass_fail == "pass"
    return result.status == CellStatus.passed


def _pass_at_k(n: int, c: int) -> dict[int, float]:
    """Return unbiased pass@k estimates for k=1..n."""
    if n <= 0:
        return {}
    values: dict[int, float] = {}
    for k in range(1, n + 1):
        if n - c < k:
            values[k] = 1.0
        else:
            values[k] = 1.0 - (comb(n - c, k) / comb(n, k))
    return values


def _pass_hat_k(n: int, pass_rate: float) -> dict[int, float]:
    """Return pass^k estimates for k=1..n."""
    if n <= 0:
        return {}
    return {k: pass_rate**k for k in range(1, n + 1)}


def _aggregate_cost(traces: list[TraceRef], n_cells: int) -> CostMetric:
    """Sum known cell costs and carry coverage (cells with cost / all cells).

    A partial sum is a lower bound; ``covered_cells < total_cells`` tells the
    reader so. LLM judge cost is not a cell cost and is never included.
    """
    costed = [
        trace.cost for trace in traces if trace.cost is not None and trace.cost.amount is not None
    ]
    if not costed:
        source = next((trace.cost.source for trace in traces if trace.cost is not None), "unavailable")
        return CostMetric(
            amount=None, source=source or "unavailable", covered_cells=0, total_cells=n_cells
        )
    sources = sorted({cost.source for cost in costed})
    # A reporter is kept only when every costed cell has that same reporter;
    # a cell without one (Langfuse) makes the total unattributed.
    reporters = {cost.reporter for cost in costed}
    return CostMetric(
        amount=sum(cost.amount for cost in costed if cost.amount is not None),
        source=" + ".join(sources),
        reporter=next(iter(reporters)) if len(reporters) == 1 else None,
        covered_cells=len(costed),
        total_cells=n_cells,
    )


def aggregate_run_cost(stats: list[ConfigurationStats]) -> CostMetric | None:
    """Run-level total over every configuration, with the same coverage rule."""
    totals = [item.total_cost for item in stats if item.total_cost is not None]
    if not totals:
        return None
    n_cells = sum(item.total_cells if item.total_cells is not None else 0 for item in totals)
    covered = [item for item in totals if item.amount is not None]
    if not covered:
        return CostMetric(amount=None, source=totals[0].source, covered_cells=0, total_cells=n_cells)
    reporters = {item.reporter for item in covered}
    return CostMetric(
        amount=sum(item.amount for item in covered if item.amount is not None),
        source=" + ".join(sorted({part for item in covered for part in item.source.split(" + ")})),
        reporter=next(iter(reporters)) if len(reporters) == 1 else None,
        covered_cells=sum(item.covered_cells or 0 for item in covered),
        total_cells=n_cells,
    )
