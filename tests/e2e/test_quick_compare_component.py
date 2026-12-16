"""GRO-1288 acceptance: quick compare projects in the component form.

The generator (``create_quick_compare``) writes a workspace, then the real CLI
validates and runs it against a fake ``claude`` that prints Claude-style JSON.
No real sandbox is needed: the ``web`` tier is recognised and recorded without
one. A legacy argv-format project is kept as a fixture so tier recognition of
old projects stays covered.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from micro_eval.engine.claude_tool_tiers import argv_for_tier
from micro_eval.server.quick_compare import create_quick_compare
from tests.unit.server.test_quick_compare import DEMO_ID, _data_root, _fixture_root

FAKE_CLAUDE_JSON = """#!{python}
import json, sys

task = sys.stdin.read()
print(json.dumps({{
    "type": "result", "subtype": "success", "is_error": False,
    "result": "answer: " + task, "total_cost_usd": 0.02,
}}))
"""

FAKE_CLAUDE_TEXT = """#!{python}
import sys

sys.stdout.write("legacy answer: " + sys.stdin.read())
"""


def _fake_claude(tmp_path: Path, template: str, name: str) -> Path:
    bin_dir = tmp_path / name
    bin_dir.mkdir()
    path = bin_dir / "claude"
    path.write_text(template.format(python=sys.executable), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def _cli(config: Path, fixture_root: Path, bin_dir: Path, *args: str) -> dict:
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    done = subprocess.run(
        [
            sys.executable, "-m", "micro_eval.cli.main", *args,
            "--config", str(config), "--format", "json",
            "--subject-root", f"fixture={fixture_root.resolve()}",
        ],
        cwd=config.parent, capture_output=True, text=True, env=env, check=True,
    )
    return json.loads(done.stdout)


def _generate(tmp_path: Path, **payload: object) -> tuple[Path, Path]:
    fixture_root = _fixture_root(tmp_path)
    data_root = _data_root(tmp_path, fixture_root, quick_compare_max_tools="shell")
    result = create_quick_compare(data_root, "alice", {"prompt": "say hi", **payload})
    return data_root / "workspaces" / result["workspace_id"] / "eval.yaml", fixture_root


def _tool_evidence(record: dict) -> list[dict]:
    return [item for item in record["evidence"] if item["kind"] == "tool_permissions"]


def test_skill_comparison_runs_and_only_the_subject_differs(tmp_path: Path) -> None:
    config, fixture_root = _generate(tmp_path, a=None, b=DEMO_ID)
    bin_dir = _fake_claude(tmp_path, FAKE_CLAUDE_JSON, "bin")

    validated = _cli(config, fixture_root, bin_dir, "validate")
    columns = {column["id"]: column for column in validated["columns"]}
    assert {column["harness"] for column in columns.values()} == {"claude-code"}
    assert columns["a"]["argv"] == columns["b"]["argv"]

    record = _cli(config, fixture_root, bin_dir, "run")
    run_dir = config.parent / ".micro-eval" / "runs" / record["id"]
    for result in record["results"]:
        assert result["status"] == "pass", result
        assert result["output_summary"] == "answer: say hi"
        output = (run_dir / "cells" / result["cell_id"] / "output.txt").read_text(encoding="utf-8")
        assert output == "answer: say hi"
        trace = next(t for t in record["traces"] if t["trace_id"] == result["cell_id"])
        assert trace["cost"]["amount"] == pytest.approx(0.02)
        assert trace["cost"]["source"] == "agent_reported"
    comparability = record["decision"]["comparability"]
    assert comparability["status"] == "comparable"
    assert comparability["differing_dimensions"] == ["subject"]
    # edit/edit: no tier above edit, so no tool_permissions evidence.
    assert _tool_evidence(record) == []


def test_tier_only_comparison_differs_in_params_with_evidence(tmp_path: Path) -> None:
    config, fixture_root = _generate(
        tmp_path, a=DEMO_ID, b=DEMO_ID, a_tools="edit", b_tools="web", confirm_tools=True
    )
    bin_dir = _fake_claude(tmp_path, FAKE_CLAUDE_JSON, "bin")

    record = _cli(config, fixture_root, bin_dir, "run")
    comparability = record["decision"]["comparability"]
    assert comparability["differing_dimensions"] == ["params"]
    assert {item["metadata"]["tier"] for item in _tool_evidence(record)} == {"web"}
    # The "tests tool permissions, not a skill" caveat needs the server-side
    # confirmations; the worker test in tests/integration covers it.
    assert "tool_permissions:web" in " | ".join(record["decision"]["caveats"])


def test_identical_columns_have_no_differing_dimension(tmp_path: Path) -> None:
    config, fixture_root = _generate(tmp_path, a=DEMO_ID, b=DEMO_ID)
    bin_dir = _fake_claude(tmp_path, FAKE_CLAUDE_JSON, "bin")
    record = _cli(config, fixture_root, bin_dir, "run")
    assert record["decision"]["comparability"]["differing_dimensions"] == []


def _write_legacy_project(root: Path) -> Path:
    """A quick-compare project as generated before the component form."""
    (root / "tasks").mkdir(parents=True)
    (root / "tasks" / "prompt.yaml").write_text(
        "id: prompt\nname: Quick compare prompt\ninput_payload: say hi\ntags: [quick-compare]\n",
        encoding="utf-8",
    )
    def column(side: str, role: str, tier: str) -> dict:
        return {
            "id": side, "name": side.upper(), "role": role, "repetitions": 1,
            "agent": {
                "name": "claude-code", "command": argv_for_tier(tier), "input_mode": "stdin",
                "output_mode": "stdout", "timeout_s": 900, "env": {}, "required_secrets": [],
            },
        }
    (root / "eval.yaml").write_text(
        yaml.safe_dump({
            "project_name": "legacy-quick",
            "configurations": [column("a", "baseline", "edit"), column("b", "candidate", "web")],
            "evaluation": {"decision_threshold": 0.5},
            "tasks": ["tasks/prompt.yaml"],
        }, sort_keys=False),
        encoding="utf-8",
    )
    return root / "eval.yaml"


def test_legacy_argv_project_still_validates_runs_and_is_tier_recognised(tmp_path: Path) -> None:
    project = tmp_path / "legacy"
    project.mkdir()
    config = _write_legacy_project(project)
    bin_dir = _fake_claude(tmp_path, FAKE_CLAUDE_TEXT, "bin-text")

    validated = _cli(config, tmp_path, bin_dir, "validate")
    assert validated["plan"]["cell_count"] == 2
    record = _cli(config, tmp_path, bin_dir, "run")
    # Legacy columns are argv-style: stdout is the output, no harness is declared.
    assert all(result["output_summary"] == "legacy answer: say hi" for result in record["results"])
    assert {item["metadata"]["tier"] for item in _tool_evidence(record)} == {"web"}
