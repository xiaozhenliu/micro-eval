"""GRO-1292 review regression: setup outcomes inside one column.

Two echo columns declare different network policies (so the environments
differ), each with two repetitions, run serially. The task setup fails only in
the workspace of ``b`` repetition 2. The difference between the columns is
declared and excused, but a setup that differs between repetitions of the same
column is not: that cell must keep the ``setup_exit_code`` mismatch, and the
setup-failed cell must stay out of the agent pass rate.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from micro_eval.config.loader import load_config, load_task_paths
from micro_eval.config.planner import build_run_plan
from micro_eval.decision.summary import build_decision
from micro_eval.engine.kernel import ExecutionKernel
from micro_eval.models.run import RunRecord


def _seed(root: Path, failing: tuple[str, ...] = ('::b::rep-2', '__b__rep-2')) -> Path:
    (root / "tasks").mkdir(parents=True)
    # The cell id is part of the workspace path; fail only for b / rep-2.
    probe = f"import os, sys; cwd = os.getcwd(); sys.exit(1 if any(m in cwd for m in {list(failing)!r}) else 0)"
    (root / "tasks" / "t.yaml").write_text(
        "id: t\nname: t\ninput_payload: hi\n"
        "expectations:\n  - type: exit_code\n    value: 0\n"
        "workspace:\n  type: blank\n  setup:\n    - [python3, -c, " + json.dumps(probe) + "]\n",
        encoding="utf-8",
    )
    (root / "eval.yaml").write_text(
        "project_name: column-setup-consistency\n"
        "configurations:\n"
        "  - id: a\n    role: baseline\n    harness: echo\n    repetitions: 2\n"
        "    environment: {network_policy: full}\n"
        "  - id: b\n    role: candidate\n    harness: echo\n    repetitions: 2\n"
        "    environment: {network_policy: none}\n"
        "tasks_dir: tasks\n",
        encoding="utf-8",
    )
    return root / "eval.yaml"


def _run(root: Path, *, max_concurrency: int | None = 1, **seed_kwargs) -> RunRecord:
    path = _seed(root, **seed_kwargs)
    config = load_config(path)
    tasks = load_task_paths(path, config)
    # One worker by default: cells are gated in dispatch order (execution_order).
    plan = build_run_plan(config, tasks, project_root=root, max_concurrency=max_concurrency)
    return asyncio.run(ExecutionKernel(root).run(plan))


def test_setup_difference_inside_a_column_is_still_a_mismatch(tmp_path: Path) -> None:
    record = _run(tmp_path)
    by_cell = {result.cell_id.split("::", 1)[1]: result for result in record.results}

    failed = by_cell["t::b::rep-2"]
    assert failed.failure_mode == "setup_failed"
    assert by_cell["t::b::rep-1"].failure_mode is None
    # The two repetitions of column b disagree, which the declared
    # environment difference does not explain. The mismatch lands on
    # whichever repetition was gated second (a failure after a success, or
    # a success after a failure); with one worker that is dispatch order.
    order = [cell_id.split("::", 1)[1] for cell_id in record.execution_order]
    later = max(("t::b::rep-1", "t::b::rep-2"), key=order.index)
    earlier = "t::b::rep-2" if later == "t::b::rep-1" else "t::b::rep-1"
    assert by_cell[later].snapshot_gate_result is not None
    assert "setup_exit_code" in by_cell[later].snapshot_gate_result.mismatch_fields
    assert "setup_exit_code" not in (by_cell[earlier].snapshot_gate_result.mismatch_fields or [])

    decision = build_decision(record)
    assert decision.verdict.value == "not_comparable"


def test_setup_failed_cell_is_excluded_from_the_agent_pass_rate(tmp_path: Path) -> None:
    record = _run(tmp_path)
    decision = record.decision
    assert decision is not None
    stats = decision.aggregation.per_configuration["b"]
    assert stats.pass_rate == 1.0
    assert stats.n_cells == 2
    assert "setup_failed_excluded" in stats.caveats
    assert decision.aggregation.per_configuration["a"].pass_rate == 1.0
    # No regression is reported just because one setup failed.
    if decision.comparison is not None:
        assert all(task.delta in (None, 0.0) for task in decision.comparison.tasks)


def test_column_whose_cells_all_fail_setup_gives_no_confident_verdict(tmp_path: Path) -> None:
    record = _run(tmp_path, failing=("::b::", "__b__"))
    assert {r.failure_mode for r in record.results if r.configuration_id == "b"} == {"setup_failed"}
    decision = record.decision
    assert decision is not None
    # The columns' setup results are consistent inside each column, so the
    # declared environment difference excuses them; there is still no agent
    # sample to compare, so the verdict cannot be improved or regressed.
    assert decision.verdict.value == "inconclusive"
    assert decision.aggregation.per_configuration["b"].pass_rate is None
    assert any(c.startswith("setup_failed:t:b") for c in decision.caveats)


def test_setup_difference_inside_a_column_is_flagged_once_under_concurrency(tmp_path: Path) -> None:
    # Default concurrency: the gate order of the two repetitions varies, but
    # exactly one of them carries the mismatch and the pair is not comparable.
    record = _run(tmp_path, max_concurrency=None)
    flagged = [
        result.cell_id for result in record.results
        if result.configuration_id == "b"
        and "setup_exit_code" in (result.snapshot_gate_result.mismatch_fields if result.snapshot_gate_result else [])
    ]
    assert len(flagged) == 1
    assert build_decision(record).verdict.value == "not_comparable"
