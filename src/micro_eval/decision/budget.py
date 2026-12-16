"""Budget-stop facts derived from a run record (architecture.md section 5.4.2).

Everything here is computed from persisted run data only, so a decision
recomputed from run.json reports the same budget caveats as the live run.
"""

from __future__ import annotations

from micro_eval.models.run import CellResult, RunRecord, StopReason

# Cell ids listed in the caveat before the rest is summarized as a count.
MAX_LISTED_CELLS = 20


def not_executed_cell_ids(record: RunRecord) -> list[str]:
    """Planned cells that have no result, in plan order."""
    executed = {result.cell_id for result in record.results}
    return [cell_id for cell_id in record.cells if cell_id not in executed]


def cell_known_cost(result: CellResult, record: RunRecord) -> float | None:
    """Effective known cost of one executed cell, ``None`` when unknown."""
    refs = set(result.trace_refs)
    for trace in record.traces:
        if f"{trace.provider}:{trace.trace_id}" in refs and trace.cost is not None and trace.cost.amount is not None:
            return trace.cost.amount
    return None


def budget_stop_caveats(record: RunRecord) -> list[str]:
    """Caveats for a run whose scheduling stopped on ``budget_usd``."""
    if record.stop_reason != StopReason.budget_exceeded:
        return []
    missing = not_executed_cell_ids(record)
    total = len(record.cells)
    listed = ", ".join(missing[:MAX_LISTED_CELLS])
    if len(missing) > MAX_LISTED_CELLS:
        listed += f" and {len(missing) - MAX_LISTED_CELLS} more"
    return [
        f"budget_exceeded: {len(missing)}/{total} cells not executed",
        f"budget_exceeded: not executed cells: {listed}" if missing else "budget_exceeded: no cells left",
    ]


def unknown_cost_caveats(record: RunRecord) -> list[str]:
    """Caveat when a budget was set but some executed cells had unknown cost."""
    contract = record.evaluation_contract
    if contract is None or contract.budget_limit_usd is None or not record.results:
        return []
    unknown = sum(1 for result in record.results if cell_known_cost(result, record) is None)
    if unknown == 0:
        return []
    return [
        f"budget_cost_unknown: {unknown}/{len(record.results)} executed cells had unknown cost; "
        "the budget check may be low"
    ]
