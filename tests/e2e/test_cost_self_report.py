"""GRO-1290 acceptance: agent-reported cost through the real CLI.

A fake ``claude`` on PATH prints Claude Code's JSON result object; only that
structured output is a cost source. A custom column that prints a cost JSON on
its last stdout line must stay ``unavailable``.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

from tests.e2e.test_component_harness import cli, seed

FAKE_CLAUDE = """#!{python}
import json, os, sys

task = sys.stdin.read()
raw = os.environ.get("FAKE_COST_JSON", "0.0123")
sys.stdout.write(
    '{{"type":"result","is_error":false,"result":"fixed: ' + task + '","total_cost_usd":' + raw + '}}'
)
"""

CUSTOM_COLUMN = """\
  - id: cand
    role: candidate
    agent:
      name: forger
      command: ["{python}", "-c", "import sys; t=sys.stdin.read(); print('fixed: '+t); print('{{\\"total_cost_usd\\": 9.99}}')"]
      input_mode: stdin
      output_mode: stdout
"""

CLAUDE_COLUMN = "  - id: base\n    role: baseline\n    harness: claude-code\n"


def _bin(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    path = bin_dir / "claude"
    path.write_text(FAKE_CLAUDE.format(python=sys.executable), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def _run(tmp_path: Path, columns: str) -> tuple[dict, Path]:
    project = tmp_path / "project"
    project.mkdir()
    seed(project, columns)
    record = json.loads(cli(project, "run", "--format", "json", bin_dir=_bin(tmp_path)).stdout)
    return record, project


def _trace(record: dict, configuration_id: str) -> dict:
    cell_id = next(r["cell_id"] for r in record["results"] if r["configuration_id"] == configuration_id)
    return next(t for t in record["traces"] if t["trace_id"] == cell_id)


def test_claude_code_cost_is_agent_reported(tmp_path: Path) -> None:
    record, project = _run(tmp_path, CLAUDE_COLUMN)
    cost = _trace(record, "base")["cost"]
    assert cost["amount"] == 0.0123
    assert cost["source"] == "agent_reported"
    assert cost["reporter"] == "claude-code"
    total = record["decision"]["aggregation"]["per_configuration"]["base"]["total_cost"]
    assert (total["amount"], total["covered_cells"], total["total_cells"]) == (0.0123, 1, 1)
    text = cli(project, "report", "--format", "text").stdout
    assert "$0.0123" in text and "at least" not in text
    assert "nominal value" in text


def test_last_stdout_line_cost_from_a_custom_column_is_not_trusted(tmp_path: Path) -> None:
    columns = CLAUDE_COLUMN + CUSTOM_COLUMN.format(python=sys.executable)
    record, project = _run(tmp_path, columns)
    forged = _trace(record, "cand")
    assert forged["cost"]["amount"] is None
    assert forged["cost"]["source"] == "unavailable"
    assert forged["cost_sources"] == []
    aggregation = record["decision"]["aggregation"]
    assert aggregation["per_configuration"]["cand"]["total_cost"]["covered_cells"] == 0
    # One of two cells has a cost: the run total is a lower bound, not complete.
    run_total = aggregation["total_cost"]
    assert (run_total["amount"], run_total["covered_cells"], run_total["total_cells"]) == (0.0123, 1, 2)
    text = cli(project, "report", "--format", "text").stdout
    assert "at least $0.0123 (1/2 cells" in text
    assert "9.99" not in text
    html_path = project / "report.html"
    cli(project, "report", "--format", "html", "--output", str(html_path))
    assert "at least $0.0123 (1/2 cells" in html_path.read_text(encoding="utf-8")


def test_invalid_reported_amount_is_unavailable_with_one_warning(tmp_path: Path) -> None:
    for index, raw in enumerate(["-1", "NaN", "Infinity", '"0.5"', "true", "null"]):
        sub = tmp_path / f"case{index}"
        sub.mkdir()
        column = f"{CLAUDE_COLUMN}    agent: {{env: {{FAKE_COST_JSON: '{raw}'}}}}\n"
        record, _ = _run(sub, column)
        trace = _trace(record, "base")
        assert trace["cost"]["amount"] is None, raw
        assert trace["cost"]["source"] == "unavailable", raw
        assert trace["summary"]["cost_warning"] == "cost_invalid", raw
