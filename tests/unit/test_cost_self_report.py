"""GRO-1290: cost source selection, parsing bounds, and coverage totals."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from micro_eval.decision.aggregation import aggregate_configuration, build_aggregation
from micro_eval.engine.adapter import AgentAdapter
from micro_eval.engine.providers.base import CommandResult, ExecutionRequest
from micro_eval.harness.output import read_claude_cost
from micro_eval.models.artifact import TraceRef
from micro_eval.models.configuration import AgentSpec, InputMode, OutputMode
from micro_eval.models.decision import CostMetric
from micro_eval.models.run import AdapterResult, CellResult, CellStatus
from micro_eval.trace.cost import agent_reported_cost, merge_cell_cost


def _doc(**extra: object) -> str:
    return json.dumps({"result": "ok", **extra})


def test_read_cost_accepts_finite_non_negative_numbers() -> None:
    assert read_claude_cost(_doc(total_cost_usd=0.5), cap_bytes=10_000).amount_usd == 0.5
    assert read_claude_cost(_doc(total_cost_usd=0), cap_bytes=10_000).amount_usd == 0.0


@pytest.mark.parametrize(
    ("stdout", "warning"),
    [
        (_doc(total_cost_usd=-0.1), "cost_invalid"),
        (_doc(total_cost_usd="1"), "cost_invalid"),
        (_doc(total_cost_usd=True), "cost_invalid"),
        (_doc(total_cost_usd=None), "cost_invalid"),
        ('{"total_cost_usd": NaN}', "cost_invalid"),
        ('{"total_cost_usd": Infinity}', "cost_invalid"),
        ('{"total_cost_usd": 1e999}', "cost_invalid"),
        (_doc(), "cost_missing"),
        ("plain text\n" + '{"total_cost_usd": 9.99}', "cost_output_not_json"),
        ("[1, 2]", "cost_output_not_json"),
    ],
)
def test_read_cost_rejects_everything_else_with_a_fixed_code(stdout: str, warning: str) -> None:
    reading = read_claude_cost(stdout, cap_bytes=10_000)
    assert reading.amount_usd is None
    assert reading.warning == warning


def test_read_cost_does_not_parse_input_over_the_cap() -> None:
    stdout = _doc(total_cost_usd=1.0, pad="x" * 200)
    assert read_claude_cost(stdout, cap_bytes=100).warning == "cost_output_over_cap"
    # Multi-byte text is measured in bytes, not characters.
    wide = _doc(total_cost_usd=1.0, pad="é" * 60)
    cap = len(wide.encode("utf-8")) - 1
    assert read_claude_cost(wide, cap_bytes=cap).warning == "cost_output_over_cap"


class _TimedOutContext:
    is_remote = False
    workspace_path = Path(".")
    python_executable = "python"

    async def prepare_output(self, host_output_dir: Path) -> Path:
        return host_output_dir

    async def write_file(self, path: Path, data: bytes) -> None:
        path.write_bytes(data)

    async def execute(self, request: ExecutionRequest) -> CommandResult:
        return CommandResult(
            exit_code=-9, stdout=_doc(total_cost_usd=3.0), timed_out=True,
        )

    async def collect_output(self, remote_output: Path, host_output: Path, byte_limit: int) -> bool:
        return False


async def test_timed_out_cell_has_no_reported_cost(tmp_path: Path) -> None:
    result, _ = await AgentAdapter().invoke(
        agent=AgentSpec(name="a", command=["claude"], input_mode=InputMode.stdin, output_mode=OutputMode.stdout),
        input_payload="q", cwd=tmp_path, output_dir=tmp_path / "out",
        execution_context=_TimedOutContext(), result_format="claude_json",
    )
    assert result.timed_out
    assert result.reported_cost_usd is None and result.cost_warning is None


def test_only_self_reporting_harnesses_get_an_agent_reported_source() -> None:
    result = AdapterResult(status=CellStatus.passed, reported_cost_usd=0.2)
    cost = agent_reported_cost("claude-code", result)
    assert cost is not None and (cost.source, cost.reporter, cost.amount) == ("agent_reported", "claude-code", 0.2)
    for harness in ("custom", "echo", None):
        assert agent_reported_cost(harness, result) is None


def test_agent_reported_outranks_langfuse_and_all_sources_are_kept() -> None:
    langfuse = CostMetric(amount=0.9, source="langfuse_cost")
    trace = TraceRef(trace_id="c1", provider="langfuse", cost=langfuse)
    reported = CostMetric(amount=0.2, source="agent_reported", reporter="claude-code")
    merged = merge_cell_cost(trace, reported, trace_id="c1")
    assert merged is not None and merged.cost is not None
    assert merged.cost.source == "agent_reported"
    assert [item.source for item in merged.cost_sources] == ["agent_reported", "langfuse_cost"]


def test_langfuse_is_used_without_a_report_and_unavailable_is_never_estimated() -> None:
    trace = TraceRef(trace_id="c1", provider="langfuse", cost=CostMetric(amount=0.9, source="langfuse_cost"))
    merged = merge_cell_cost(trace, None, trace_id="c1")
    assert merged is not None and merged.cost is not None and merged.cost.amount == 0.9
    bare = merge_cell_cost(
        TraceRef(trace_id="c2", provider="process", cost=CostMetric()), None, trace_id="c2",
        cost_warning="cost_invalid",
    )
    assert bare is not None and bare.cost is not None
    assert bare.cost.amount is None and bare.cost.source == "unavailable"
    assert bare.cost_sources == []
    assert bare.summary == {"cost_warning": "cost_invalid"}


def _cell(cell_id: str, configuration_id: str = "cfg") -> CellResult:
    return CellResult(
        cell_id=cell_id, run_id="r", task_id="t", configuration_id=configuration_id,
        configuration_name=configuration_id, repetition=1, status=CellStatus.passed, pass_fail="pass",
        latency_s=1.0, evidence_refs=["e"], evaluation_refs=["v"],
    )


def _trace(cell_id: str, amount: float | None) -> TraceRef:
    cost = (
        CostMetric(amount=amount, source="agent_reported", reporter="claude-code")
        if amount is not None else CostMetric()
    )
    return TraceRef(trace_id=cell_id, provider="process", cost=cost)


def test_column_total_carries_coverage() -> None:
    stats = aggregate_configuration(
        [_cell("a"), _cell("b"), _cell("c")], traces=[_trace("a", 0.1), _trace("b", None), _trace("c", 0.2)],
    )
    total = stats.total_cost
    assert total is not None
    assert total.amount == pytest.approx(0.3)
    assert (total.covered_cells, total.total_cells, total.reporter) == (2, 3, "claude-code")


def test_cells_without_any_trace_count_in_the_denominator() -> None:
    stats = aggregate_configuration([_cell("a"), _cell("b")], traces=[_trace("a", 0.1)])
    assert stats.total_cost is not None
    assert (stats.total_cost.covered_cells, stats.total_cost.total_cells) == (1, 2)


def test_run_total_sums_columns_and_coverage() -> None:
    results = [_cell("a", "x"), _cell("b", "y"), _cell("c", "y")]
    result = build_aggregation(results, traces=[_trace("a", 0.1), _trace("b", 0.2), _trace("c", None)])
    total = result.total_cost
    assert total is not None
    assert total.amount == pytest.approx(0.3)
    assert (total.covered_cells, total.total_cells) == (2, 3)


def test_all_missing_is_unavailable_with_zero_coverage() -> None:
    result = build_aggregation([_cell("a")], traces=[_trace("a", None)])
    total = result.total_cost
    assert total is not None and total.amount is None
    assert (total.covered_cells, total.total_cells) == (0, 1)


def test_old_cost_metric_without_reporter_still_parses() -> None:
    cost = CostMetric.model_validate({"amount": 1.0, "currency": "USD", "source": "langfuse_cost"})
    assert cost.reporter is None and cost.covered_cells is None
    trace = TraceRef.model_validate({"trace_id": "t", "provider": "process"})
    assert trace.cost_sources == []


def test_report_marks_a_partial_sum_as_a_lower_bound() -> None:
    from micro_eval.cli.report import _format_cost_metric

    complete = {"amount": 0.5, "source": "agent_reported", "covered_cells": 2, "total_cells": 2}
    assert _format_cost_metric(complete) == "$0.5000 (agent_reported)"
    partial = {**complete, "covered_cells": 1}
    assert _format_cost_metric(partial) == "at least $0.5000 (1/2 cells, agent_reported)"
    assert _format_cost_metric({"amount": None, "source": "unavailable"}) == "unavailable (unavailable)"
    # A total written before coverage existed is shown as it always was.
    assert _format_cost_metric({"amount": 0.5, "source": "langfuse_cost"}) == "$0.5000 (langfuse_cost)"


def test_blind_side_cost_carries_the_reporter() -> None:
    from micro_eval.models.pairwise import SideCost

    side = SideCost(amount=0.1, currency="USD", source="agent_reported", reporter="claude-code")
    assert side.model_dump()["reporter"] == "claude-code"
    assert SideCost(amount=0.1, currency="USD", source="langfuse_cost").reporter is None


# ---------------------------------------------------------------------------
# review round 1 (GRO-1290): signal kill, mixed reporters, legacy mappings
# ---------------------------------------------------------------------------


class _SignalledContext(_TimedOutContext):
    async def execute(self, request: ExecutionRequest) -> CommandResult:
        # Flushed a complete result object, then died from SIGTERM.
        return CommandResult(exit_code=-15, stdout=_doc(total_cost_usd=0.2), timed_out=False)


async def test_signal_killed_cell_has_no_reported_cost_but_keeps_its_output(tmp_path: Path) -> None:
    result, _ = await AgentAdapter().invoke(
        agent=AgentSpec(name="a", command=["claude"], input_mode=InputMode.stdin, output_mode=OutputMode.stdout),
        input_payload="q", cwd=tmp_path, output_dir=tmp_path / "out",
        execution_context=_SignalledContext(), result_format="claude_json",
    )
    assert not result.timed_out and result.exit_code == -15
    assert result.reported_cost_usd is None and result.cost_warning is None
    assert result.status == CellStatus.error


def _langfuse_trace(cell_id: str, amount: float) -> TraceRef:
    return TraceRef(
        trace_id=cell_id, provider="langfuse", cost=CostMetric(amount=amount, source="langfuse_cost"),
    )


def test_mixed_sources_leave_column_and_run_totals_unattributed() -> None:
    results = [_cell("a", "x"), _cell("b", "x"), _cell("c", "y")]
    traces = [_trace("a", 0.1), _langfuse_trace("b", 0.2), _trace("c", 0.3)]
    aggregation = build_aggregation(results, traces=traces)
    column = aggregation.per_configuration["x"].total_cost
    assert column is not None and column.amount == pytest.approx(0.3)
    assert column.reporter is None
    assert aggregation.per_configuration["y"].total_cost.reporter == "claude-code"
    assert aggregation.total_cost is not None and aggregation.total_cost.reporter is None


def test_legacy_mapping_keeps_a_configuration_named_total_cost() -> None:
    from micro_eval.models.decision import AggregationResult

    stats = aggregate_configuration([_cell("a", "total_cost")], traces=[]).model_dump(mode="json")
    legacy = AggregationResult.model_validate({"schema_version": "1.0", "total_cost": stats})
    assert list(legacy.per_configuration) == ["total_cost"]
    assert legacy.total_cost is None
