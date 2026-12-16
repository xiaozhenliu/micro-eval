"""GRO-1286 acceptance: ``matrix:`` through the real CLI.

A matrix file and the hand-written ``configurations:`` file it stands for must
produce the same plan, the same manifest evidence and the same run columns.
A fake ``claude`` on PATH stands in for Claude Code, as in the component tests.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from tests.e2e.test_component_harness import cli, make_fake_claude

TASK = (
    "id: t1\nname: t1\ninput_payload: hello\nworkspace: {type: blank}\n"
    "expectations:\n  - type: contains\n    stream: output\n    value: \"fixed: hello\"\n"
)
SKILL = "---\nname: {name}\ndescription: demo skill\n---\nbody\n"

MATRIX_YAML = """\
project_name: matrix-e2e
matrix:
  harnesses: [claude-code]
  models: [sonnet, opus]
  subjects:
    - null
    - {kind: skill, root: project, path: skills/demo}
  params: [{id: turns4, max_turns: 4}]
  repetitions: 2
tasks:
  - tasks/t1.yaml
"""

HAND_YAML_HEAD = "project_name: matrix-e2e\nconfigurations:\n"
HAND_COLUMN = """\
  - id: {id}
    role: {role}
    harness: claude-code
    model: {model}
{subject}    params: {{max_turns: 4}}
    repetitions: 2
"""
HAND_TAIL = "tasks:\n  - tasks/t1.yaml\n"
SUBJECT = "    subject: {kind: skill, root: project, path: skills/demo}\n"


def _hand_yaml() -> str:
    columns = []
    for index, (model, with_subject) in enumerate(
        [("sonnet", False), ("sonnet", True), ("opus", False), ("opus", True)]
    ):
        columns.append(HAND_COLUMN.format(
            id=f"{model}-{'demo' if with_subject else 'none'}",
            role="baseline" if index == 0 else "candidate",
            model=model,
            subject=SUBJECT if with_subject else "",
        ))
    return HAND_YAML_HEAD + "".join(columns) + HAND_TAIL


def _seed(root: Path, eval_yaml: str) -> None:
    (root / "tasks").mkdir(parents=True)
    (root / "tasks" / "t1.yaml").write_text(TASK, encoding="utf-8")
    (root / "skills" / "demo").mkdir(parents=True)
    (root / "skills" / "demo" / "SKILL.md").write_text(SKILL.format(name="demo"), encoding="utf-8")
    (root / "eval.yaml").write_text(eval_yaml, encoding="utf-8")


def _normalize(value: Any) -> Any:
    """Drop the fields that legitimately differ between two runs of one project."""
    return json.loads(re.sub(r"run-\d{8}T\d{6}Z-[0-9a-f]+", "RUN", json.dumps(_drop_volatile(value))))


def _drop_volatile(value: Any) -> Any:
    volatile = {"id", "run_id", "created_at", "completed_at", "output_dir", "path", "timestamp"}
    if isinstance(value, dict):
        return {k: _drop_volatile(v) for k, v in value.items() if k not in volatile and not k.endswith("_at")}
    if isinstance(value, list):
        return [_drop_volatile(v) for v in value]
    return value


def test_matrix_and_hand_written_configurations_are_identical(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    make_fake_claude(bin_dir)
    matrix_dir, hand_dir = tmp_path / "matrix", tmp_path / "hand"
    _seed(matrix_dir, MATRIX_YAML)
    _seed(hand_dir, _hand_yaml())

    # validate lists the expanded columns with their derived argv.
    validated = json.loads(cli(matrix_dir, "validate", "--format", "json", bin_dir=bin_dir).stdout)
    hand_validated = json.loads(cli(hand_dir, "validate", "--format", "json", bin_dir=bin_dir).stdout)
    assert [c["id"] for c in validated["columns"]] == [
        "sonnet-none", "sonnet-demo", "opus-none", "opus-demo",
    ]
    assert validated["columns"] == hand_validated["columns"]
    assert "Argv: sonnet-demo" in cli(matrix_dir, "validate", bin_dir=bin_dir).stdout

    # Same plan: column ids, order, argv, digests.
    plans = []
    for project in (matrix_dir, hand_dir):
        raw = cli(project, "build-plan", "--workspace", str(project), bin_dir=bin_dir).stdout
        plans.append(json.loads(raw))
    assert plans[0]["derived_argv"] == plans[1]["derived_argv"]
    assert list(plans[0]["configuration_roles"].items()) == list(plans[1]["configuration_roles"].items())
    assert plans[0]["configuration_roles"]["sonnet-none"] == "baseline"
    assert plans[0]["configuration_roles"]["opus-demo"] == "candidate"
    assert _normalize(plans[0]) == _normalize(plans[1])

    # Same run: columns, baseline, manifest evidence and config hash.
    records, manifests = [], []
    for project in (matrix_dir, hand_dir):
        record = json.loads(cli(project, "run", "--format", "json", bin_dir=bin_dir).stdout)
        records.append(record)
        run_dir = project / ".micro-eval" / "runs" / record["id"]
        manifests.append(json.loads((run_dir / "manifest.json").read_text(encoding="utf-8")))
    assert records[0]["config_hash"] == records[1]["config_hash"]
    assert records[0]["configurations"] == records[1]["configurations"]
    assert manifests[0]["derived_argv"] == manifests[1]["derived_argv"]
    assert sorted(r["configuration_id"] for r in records[0]["results"]) == sorted(
        r["configuration_id"] for r in records[1]["results"]
    )
    assert [r["status"] for r in records[0]["results"]] == ["pass"] * 8
    first = manifests[0]
    assert first["derived_argv"].keys() == {"sonnet-none", "sonnet-demo", "opus-none", "opus-demo"}


def test_matrix_errors_exit_one_with_a_pointed_message(tmp_path: Path) -> None:
    project = tmp_path / "project"
    _seed(project, MATRIX_YAML.replace("models: [sonnet, opus]", "models: [sonnet, sonnet]"))
    result = cli(project, "validate", "--format", "json", check=False)
    assert result.returncode == 1
    assert "matrix.models[1] has the same id as matrix.models[0]" in json.loads(result.stderr)["error"]["message"]

    (project / "eval.yaml").write_text(
        MATRIX_YAML.replace("repetitions: 2", "environments: [{id: local}]"), encoding="utf-8"
    )
    result = cli(project, "validate", "--format", "json", check=False)
    assert result.returncode == 1
    assert "not supported yet" in json.loads(result.stderr)["error"]["message"]
