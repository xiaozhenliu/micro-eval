"""Per-cell cost source selection (architecture.md Part II section 5.4.2).

Priority: ``agent_reported`` (harness structured output) > Langfuse
(``langfuse_cost`` / ``langfuse_tokens``) > ``unavailable``. Nothing is ever
estimated, and text a custom agent prints on stdout is never a source.
"""

from __future__ import annotations

from micro_eval.harness.catalog import CUSTOM_HARNESS, get_harness
from micro_eval.models.artifact import TraceRef
from micro_eval.models.decision import CostMetric
from micro_eval.models.run import AdapterResult

AGENT_REPORTED = "agent_reported"


def agent_reported_cost(harness: str | None, result: AdapterResult) -> CostMetric | None:
    """Self-reported cost of one cell, only for harnesses that declare support."""
    harness_id = harness or CUSTOM_HARNESS
    if not get_harness(harness_id).cost_self_report:
        return None
    if result.reported_cost_usd is None:
        return None
    return CostMetric(
        amount=result.reported_cost_usd,
        currency="USD",
        source=AGENT_REPORTED,
        reporter=harness_id,
    )


def merge_cell_cost(
    trace: TraceRef | None,
    reported: CostMetric | None,
    *,
    trace_id: str,
    cost_warning: str | None = None,
) -> TraceRef | None:
    """Record every cost source on the trace and select the effective one."""
    if trace is None:
        if reported is None and cost_warning is None:
            return None
        trace = TraceRef(trace_id=trace_id, provider="process", cost=CostMetric())
    available: list[CostMetric] = []
    if reported is not None:
        available.append(reported)
    if trace.cost is not None and trace.cost.amount is not None:
        available.append(trace.cost)
    trace.cost_sources = available
    if available:
        trace.cost = available[0]
    elif trace.cost is None:
        trace.cost = CostMetric()
    if cost_warning is not None:
        summary = dict(trace.summary or {})
        summary["cost_warning"] = cost_warning
        trace.summary = summary
    return trace
