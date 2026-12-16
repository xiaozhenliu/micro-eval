"""GRO-1294 acceptance: typed evaluation.budget, stop reason and decision caveats.

Written after the implementation was verified through the real CLI (no TDD,
per CLAUDE.md); the end-to-end behavior lives in tests/e2e/test_budget_stop.py.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from micro_eval.cli.main import app
from micro_eval.config.loader import ConfigError, parse_config_mapping
from micro_eval.config.planner import NO_COST_SOURCE_WARNING, _budget_warnings
from micro_eval.decision.budget import MAX_LISTED_CELLS
from micro_eval.decision.summary import build_decision
from micro_eval.models.artifact import TraceRef
from micro_eval.models.configuration import BudgetSpec, EvaluationContract
from micro_eval.models.decision import CostMetric, DecisionStatus
from micro_eval.models.run import (
    CellResult, CellStatus, RunPlan, RunRecord, RunStatus, StopReason,
)
from micro_eval.server.quick_compare import build_quick_eval_yaml
from micro_eval.store.run_store import RunStore

runner = CliRunner()


def _doc(budget: Any = ..., **evaluation: Any) -> dict[str, Any]:
    if budget is not ...:
        evaluation["budget"] = budget
    doc: dict[str, Any] = {
        "project_name": "p",
        "configurations": [{"id": "a", "harness": "claude-code"}],
    }
    if evaluation:
        doc["evaluation"] = evaluation
    return doc


@pytest.mark.parametrize("budget", [None, {}, {"budget_usd": None}])
def test_old_no_limit_spellings_keep_loading(budget: Any) -> None:
    project = parse_config_mapping(_doc(budget), "eval.yaml")
    assert project.evaluation.budget_limit_usd is None
    assert project.migration_warnings == []


def test_no_limit_spellings_share_one_config_hash() -> None:
    hashes = {parse_config_mapping(_doc(b), "eval.yaml").config_hash for b in (None, {}, {"budget_usd": None})}
    assert len(hashes) == 1
    limited = parse_config_mapping(_doc({"budget_usd": 5}), "eval.yaml")
    assert limited.config_hash not in hashes
    assert limited.evaluation.budget_limit_usd == 5.0


def test_unknown_budget_keys_become_one_warning_that_names_no_key() -> None:
    project = parse_config_mapping(
        _doc({"budget_usd": 2, "MICRO_EVAL_SECRET_TOKEN": 1, "max_tokens": 3}), "eval.yaml"
    )
    assert project.evaluation.budget_limit_usd == 2.0
    assert len(project.migration_warnings) == 1
    assert "2 unsupported keys" in project.migration_warnings[0]
    assert "SECRET" not in project.migration_warnings[0] and "max_tokens" not in project.migration_warnings[0]


@pytest.mark.parametrize(
    "value",
    ["5", True, False, 0, -1, float("nan"), float("inf"), -float("inf"), [1], {"a": 1}, 10**400],
)
def test_invalid_budget_usd_is_a_field_error_without_the_value(value: Any) -> None:
    with pytest.raises(ConfigError) as caught:
        parse_config_mapping(_doc({"budget_usd": value}), "eval.yaml")
    assert caught.value.field == "evaluation.budget.budget_usd"
    assert "budget_usd must be a finite number greater than 0" in str(caught.value)
    if isinstance(value, (str, list, dict)):
        assert str(value) not in str(caught.value)


def test_budget_must_be_a_mapping() -> None:
    with pytest.raises(ConfigError) as caught:
        parse_config_mapping(_doc("secret-text"), "eval.yaml")
    assert caught.value.field == "evaluation.budget"
    assert "secret-text" not in str(caught.value)


def test_preview_reports_the_budget_field_path() -> None:
    project = Path(".")
    draft = _doc({"budget_usd": "lots"})
    result = runner.invoke(app, ["config", "preview", "--project", str(project)], input=json.dumps(draft))
    payload = json.loads(result.stdout)
    assert any(e["path"] == "evaluation.budget.budget_usd" for e in payload["errors"])
    assert "lots" not in result.stdout


def test_stored_artifacts_with_an_invalid_old_budget_still_parse() -> None:
    record = RunRecord(
        id="r", project_name="p", created_at="t", output_dir=".micro-eval/runs",
        evaluation_contract={"budget": {"budget_usd": 0}},  # type: ignore[arg-type]
    )
    assert record.evaluation_contract is not None
    assert record.evaluation_contract.budget_limit_usd is None
    assert RunRecord.model_validate({
        "id": "r", "project_name": "p", "created_at": "t", "output_dir": "o",
        "evaluation_contract": {"budget": ["junk"]},
    }).evaluation_contract.budget is None  # type: ignore[union-attr]
    # An old plan without any budget key still parses with no limit.
    assert EvaluationContract().budget_limit_usd is None
    assert RunRecord(id="r", project_name="p", created_at="t", output_dir="o").stop_reason is None


def test_plan_carries_the_budget_to_the_kernel() -> None:
    assert "evaluation_contract" in RunPlan.model_fields
    contract = EvaluationContract(budget=BudgetSpec(budget_usd=1.5))
    assert contract.model_copy(deep=True).budget_limit_usd == 1.5


def test_no_cost_source_warning_depends_on_harness_and_langfuse(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    custom = {"project_name": "p", "configurations": [
        {"id": "a", "agent": {"name": "x", "command": ["true"]}},
    ], "evaluation": {"budget": {"budget_usd": 1}}}
    project = parse_config_mapping(custom, "eval.yaml")
    assert _budget_warnings(project) == [NO_COST_SOURCE_WARNING]
    assert _budget_warnings(parse_config_mapping(_doc({"budget_usd": 1}), "eval.yaml")) == []
    no_budget = parse_config_mapping({**custom, "evaluation": {}}, "eval.yaml")
    assert _budget_warnings(no_budget) == []
    # Langfuse counts only when enabled for the run and both keys are present.
    langfuse = parse_config_mapping({**custom, "trace": {"enabled": True, "provider": "langfuse"}}, "eval.yaml")
    assert _budget_warnings(langfuse) == [NO_COST_SOURCE_WARNING]
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")
    assert _budget_warnings(langfuse) == []
    assert _budget_warnings(project) == [NO_COST_SOURCE_WARNING]
    assert "pk" not in NO_COST_SOURCE_WARNING


def test_quick_compare_never_writes_a_budget() -> None:
    from micro_eval.models.configuration import ConfigurationSpec

    spec = ConfigurationSpec(id="a", name="a", harness="claude-code")
    text = build_quick_eval_yaml("quick", "d", [spec])
    assert "budget" not in text


def _record(
    count: int, executed: int, *, costs: list[float | None], stop: StopReason | None = StopReason.budget_exceeded,
    budget: float | None = 1.0, status: RunStatus = RunStatus.partial,
) -> RunRecord:
    cells = [f"cell-{index:03d}" for index in range(count)]
    results = [
        CellResult(
            cell_id=cells[i], run_id="r", task_id="t", configuration_id="base" if i % 2 == 0 else "cand",
            configuration_name="x", repetition=1, status=CellStatus.passed, pass_fail="pass",
            trace_refs=[f"process:{cells[i]}"],
        )
        for i in range(executed)
    ]
    traces = [
        TraceRef(trace_id=cells[i], provider="process", cost=CostMetric(amount=costs[i], source="agent_reported"))
        for i in range(executed)
    ]
    return RunRecord(
        id="r", project_name="p", status=status, created_at="t", output_dir="o",
        tasks=["t"], configurations=["base", "cand"], cells=cells, results=results, traces=traces,
        stop_reason=stop,
        configuration_roles={"base": "baseline", "cand": "candidate"},
        evaluation_contract=EvaluationContract(
            decision_threshold=0.1,
            budget=None if budget is None else BudgetSpec(budget_usd=budget),
        ),
    )


def test_decision_lists_at_most_twenty_not_executed_cells_then_the_count() -> None:
    record = _record(30, 4, costs=[0.5] * 4)
    decision = build_decision(record)
    assert decision.verdict == DecisionStatus.inconclusive
    assert "budget_exceeded: 26/30 cells not executed" in decision.caveats
    listing = next(c for c in decision.caveats if c.startswith("budget_exceeded: not executed cells:"))
    shown = [f"cell-{index:03d}" for index in range(4, 4 + MAX_LISTED_CELLS)]
    assert all(cell in listing for cell in shown)
    assert "cell-024" not in listing
    assert listing.endswith("and 6 more")


def test_decision_lists_every_cell_when_there_are_few() -> None:
    listing = next(
        c for c in build_decision(_record(6, 3, costs=[0.5] * 3)).caveats
        if c.startswith("budget_exceeded: not executed cells:")
    )
    assert listing.endswith("cell-003, cell-004, cell-005")


def test_unknown_cost_cells_are_called_out_when_a_budget_is_set() -> None:
    decision = build_decision(_record(6, 3, costs=[0.5, None, 0.7]))
    assert any(c.startswith("budget_cost_unknown: 1/3 executed cells had unknown cost") for c in decision.caveats)
    unlimited = build_decision(_record(3, 3, costs=[None] * 3, stop=None, budget=None, status=RunStatus.completed))
    assert not any("budget" in c for c in unlimited.caveats)


def test_decision_without_stop_reason_is_unchanged_by_the_budget() -> None:
    decision = build_decision(_record(6, 3, costs=[0.5] * 3, stop=None))
    assert not any(c.startswith("budget_exceeded") for c in decision.caveats)
    assert "run is partial; not all cells completed" in decision.caveats


def _store(tmp_path: Path) -> RunStore:
    return RunStore(tmp_path)


def test_finalize_run_stop_reason_rules(tmp_path: Path) -> None:
    store = _store(tmp_path)
    partial = store.finalize_run(_record(4, 2, costs=[1, 1], stop=None), stop_reason=StopReason.budget_exceeded)
    assert (partial.status, partial.stop_reason) == (RunStatus.partial, StopReason.budget_exceeded)
    # All cells executed: completed, and no reason even when one was passed.
    done = store.finalize_run(_record(2, 2, costs=[1, 1], stop=None), stop_reason=StopReason.budget_exceeded)
    assert (done.status, done.stop_reason) == (RunStatus.completed, None)
    # Cancel wins over the budget.
    cancelled = store.finalize_run(
        _record(4, 2, costs=[1, 1], stop=None), cancelled=True, stop_reason=StopReason.budget_exceeded
    )
    assert (cancelled.status, cancelled.stop_reason) == (RunStatus.cancelled, None)
