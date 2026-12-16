"""GRO-1294 acceptance: budget_usd stops scheduling through the real CLI.

A fake ``claude`` reports a fixed cost for every cell, so with
``max_concurrency: 1`` the number of executed cells is deterministic.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from tests.e2e.test_component_harness import cli, seed

FAKE_CLAUDE = """#!{python}
import sys

task = sys.stdin.read()
sys.stdout.write(
    '{{"type":"result","is_error":false,"result":"fixed: ' + task + '","total_cost_usd":{cost}}}'
)
"""

CLAUDE_COLUMNS = (
    "  - id: base\n    role: baseline\n    harness: claude-code\n    repetitions: 3\n"
    "  - id: cand\n    role: candidate\n    harness: claude-code\n    repetitions: 3\n"
)
CUSTOM_COLUMNS = (
    "  - id: base\n    role: baseline\n    agent:\n      name: a\n"
    "      command: [\"{python}\", \"-c\", \"import sys; print('fixed: '+sys.stdin.read())\"]\n"
    "      input_mode: stdin\n      output_mode: stdout\n"
    "  - id: cand\n    role: candidate\n    agent:\n      name: b\n"
    "      command: [\"{python}\", \"-c\", \"import sys; print('fixed: '+sys.stdin.read())\"]\n"
    "      input_mode: stdin\n      output_mode: stdout\n"
)


def _bin(tmp_path: Path, cost: str = "0.4") -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    path = bin_dir / "claude"
    path.write_text(FAKE_CLAUDE.format(python=sys.executable, cost=cost), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def _project(tmp_path: Path, columns: str, budget: str) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    seed(
        project,
        columns,
        tail=f"guardrails:\n  max_concurrency: 1\nevaluation:\n  decision_threshold: 0.1\n  budget:\n    budget_usd: {budget}\n",
    )
    return project


def test_scheduling_stops_after_the_cell_that_reaches_the_budget(tmp_path: Path) -> None:
    project = _project(tmp_path, CLAUDE_COLUMNS, "1.0")
    result = cli(project, "run", "--format", "json", bin_dir=_bin(tmp_path))
    record = json.loads(result.stdout)
    # 0.4 + 0.4 < 1.0, the third cell brings the known total to 1.2 >= 1.0.
    assert len(record["results"]) == 3
    assert record["status"] == "partial"
    assert record["stop_reason"] == "budget_exceeded"
    assert len(record["execution_order"]) == 3
    stored = json.loads(
        (project / ".micro-eval" / "runs" / record["id"] / "run.json").read_text(encoding="utf-8")
    )
    assert (stored["status"], stored["stop_reason"]) == ("partial", "budget_exceeded")
    decision = record["decision"]
    assert decision["verdict"] == "inconclusive"
    missing = [cell for cell in record["cells"] if cell not in record["execution_order"]]
    assert len(missing) == 3
    assert "budget_exceeded: 3/6 cells not executed" in decision["caveats"]
    listing = next(c for c in decision["caveats"] if c.startswith("budget_exceeded: not executed cells:"))
    assert all(cell in listing for cell in missing)
    assert all(cell not in listing for cell in record["execution_order"])


def test_text_run_reports_the_stop_reason(tmp_path: Path) -> None:
    project = _project(tmp_path, CLAUDE_COLUMNS, "1.0")
    out = cli(project, "run", bin_dir=_bin(tmp_path)).stdout
    assert "budget_exceeded" in out and "3/6 cells not executed" in out


def test_budget_reached_exactly_by_the_last_cell_is_a_completed_run(tmp_path: Path) -> None:
    # Six cells at 0.4 each: 2.4 is reached by the last cell, nothing is left.
    project = _project(tmp_path, CLAUDE_COLUMNS, "2.4")
    record = json.loads(cli(project, "run", "--format", "json", bin_dir=_bin(tmp_path)).stdout)
    assert len(record["results"]) == 6
    assert record["status"] == "completed"
    assert record["stop_reason"] is None


def test_no_cost_source_warns_and_the_budget_never_stops_the_run(tmp_path: Path) -> None:
    columns = CUSTOM_COLUMNS.replace("{python}", sys.executable)
    project = _project(tmp_path, columns, "0.01")
    validated = json.loads(cli(project, "validate", "--format", "json").stdout)
    assert any("no column has a cost source" in warning for warning in validated["warnings"])
    run = cli(project, "run", "--format", "json")
    record = json.loads(run.stdout)
    assert record["status"] == "completed"
    assert record["stop_reason"] is None
    assert len(record["results"]) == 2
    assert any("no column has a cost source" in c for c in record["decision"]["caveats"])


def test_invalid_budget_is_a_field_error_without_echoing_the_value(tmp_path: Path) -> None:
    project = _project(tmp_path, CLAUDE_COLUMNS, "secret-looking-text")
    result = cli(project, "validate", "--format", "json", check=False)
    assert result.returncode != 0
    text = result.stdout + result.stderr
    assert "budget_usd must be a finite number greater than 0" in text
    assert "secret-looking-text" not in text


@pytest.mark.parametrize(
    ("cost", "budget", "executed"),
    [
        # Review rounds 1-2: the decimals reach the budget even where a float
        # sum lands just below it; huge finite values do not overflow.
        ("0.1", "1.0", 10),
        ("0.03", "0.33", 11),
        ("1e308", "1.5e+308", 2),
    ],
)
def test_decimal_costs_that_exactly_reach_the_budget_stop_on_time(
    tmp_path: Path, cost: str, budget: str, executed: int
) -> None:
    columns = CLAUDE_COLUMNS.replace("repetitions: 3", "repetitions: 6")
    project = _project(tmp_path, columns, budget)
    result = cli(project, "run", "--format", "json", bin_dir=_bin(tmp_path, cost))
    record = json.loads(result.stdout)
    assert len(record["results"]) == executed
    assert (record["status"], record["stop_reason"]) == ("partial", "budget_exceeded")


SEQUENCE_CLAUDE = """#!{python}
import pathlib
import sys

task = sys.stdin.read()
counter = pathlib.Path({counter!r})
index = int(counter.read_text()) if counter.exists() else 0
counter.write_text(str(index + 1))
costs = {costs!r}
cost = costs[index] if index < len(costs) else "0.01"
sys.stdout.write(
    '{{"type":"result","is_error":false,"result":"fixed: ' + task + '","total_cost_usd":' + cost + '}}'
)
"""


@pytest.mark.parametrize(
    ("costs", "budget", "executed"),
    [
        # Review round 3: widely different magnitudes must not round. The
        # exact sum passes 0.3 after the fourth cell and stays below 0.1 after
        # the second one.
        (["0.2999999999999999", "3.3333333333333316e-17", "3.333333333333334e-17", "3.3333333333333353e-17"], "0.3", 4),
        (["0.09999999999999998", "1.9999999999999998e-17"], "0.1", 3),
    ],
)
def test_mixed_magnitude_costs_are_summed_exactly(
    tmp_path: Path, costs: list[str], budget: str, executed: int
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    path = bin_dir / "claude"
    path.write_text(
        SEQUENCE_CLAUDE.format(python=sys.executable, counter=str(tmp_path / "count"), costs=costs),
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    project = _project(tmp_path, CLAUDE_COLUMNS, budget)
    record = json.loads(cli(project, "run", "--format", "json", bin_dir=bin_dir).stdout)
    assert len(record["results"]) == executed
    assert (record["status"], record["stop_reason"]) == ("partial", "budget_exceeded")
