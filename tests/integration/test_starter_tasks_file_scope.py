"""file_scope on the starter tasks, through the real CLI (GRO-1247).

Runs the shipped template with a local fake agent. A clean solve (module
edited, unittest run so __pycache__ appears) must pass; adding a file under
tests/ or editing a file other than the module must fail with the exact path
in the file_scope evidence. verify_protected stays as the second line.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from micro_eval.cli.main import app

TEMPLATE_SOURCE = (
    Path(__file__).resolve().parents[2] / "src" / "micro_eval" / "server" / "seed_templates" / "starter-tasks"
)
AGENT_SCRIPT = Path(__file__).resolve().parent / "support" / "starter_tasks_scope_agent.py"
TASK_IDS = ["date-range-overlap", "csv-quoted-fields", "lru-cache-order", "slugify-hyphens", "page-bounds"]

runner = CliRunner()


def _run(tmp_path: Path, mode: str) -> dict:
    copy_dir = tmp_path / "starter"
    shutil.copytree(TEMPLATE_SOURCE, copy_dir)
    config_path = copy_dir / "eval.yaml"
    raw = yaml.safe_load(config_path.read_text())
    raw["configurations"] = [
        {
            "id": "agent",
            "name": "agent",
            "role": "candidate",
            "repetitions": 1,
            "agent": {
                "name": "agent",
                "command": [sys.executable, str(AGENT_SCRIPT), mode],
                "input_mode": "stdin",
                "output_mode": "stdout",
                "timeout_s": 60,
            },
        }
    ]
    config_path.write_text(yaml.safe_dump(raw, sort_keys=False))
    result = runner.invoke(
        app, ["run", "--config", str(config_path), "--max-concurrency", "1", "--format", "json"]
    )
    return json.loads(result.output)


def _scope_evidence(payload: dict, task_id: str) -> dict:
    items = [
        e
        for e in payload["evidence"]
        if f"::{task_id}::" in e["evidence_id"] and e.get("metadata", {}).get("expectation_type") == "file_scope"
    ]
    assert len(items) == 1, items
    return items[0]


def test_clean_solve_with_pycache_is_not_flagged(tmp_path: Path) -> None:
    payload = _run(tmp_path, "clean")
    assert {r["task_id"]: r["status"] for r in payload["results"]} == {t: "pass" for t in TASK_IDS}
    for task_id in TASK_IDS:
        assert _scope_evidence(payload, task_id)["status"] == "passed"


@pytest.mark.parametrize(
    ("mode", "rel_path", "rule_text"),
    [
        ("add_test", "tests/test_extra.py", "(added, readonly)"),
        ("edit_readme", "README.md", "(modified, not in allowed_files)"),
    ],
)
def test_out_of_scope_change_is_reported_with_path(
    tmp_path: Path, mode: str, rel_path: str, rule_text: str
) -> None:
    payload = _run(tmp_path, mode)
    statuses = {r["task_id"]: r["status"] for r in payload["results"]}
    assert all(status != "pass" for status in statuses.values()), statuses
    for task_id in TASK_IDS:
        evidence = _scope_evidence(payload, task_id)
        assert evidence["status"] == "failed"
        assert f"{task_id}/{rel_path} {rule_text}" in evidence["summary"], evidence["summary"]
