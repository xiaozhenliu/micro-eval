"""GRO-1282 acceptance: per-dimension comparability through the CLI.

Real ``micro-eval run`` subprocesses over a deterministic echo harness decide
from run.json alone: which dimensions differ between the baseline and the
candidate column, and whether a conclusion may be drawn. Old runs (no
dimension digests) keep their conclusion and report ``legacy``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
MARKER = "MARKER: gro-1062-marker-a"
ECHO_SOURCE = (FIXTURES / "echo-subject-agent.py").read_text(encoding="utf-8")

EVAL_TEMPLATE = """project_name: dimension-comparability
configurations:
  - id: base
    name: baseline
    role: baseline
    agent:
      name: echo
      command: {command}
      env:
        MICRO_EVAL_TEST_HARNESS: echo-subject{base_env}
{base_subject}
  - id: cand
    name: candidate
    role: candidate
    agent:
      name: echo
      command: {command}
      env:
        MICRO_EVAL_TEST_HARNESS: echo-subject{cand_env}
{cand_subject}
tasks:
  - tasks/hello.yaml
evaluation:
  decision_threshold: 0.5
  required_evaluators: [validator]
{tested}"""

SUBJECT_BLOCK = """    subject:
      kind: skill
      path: skills/marker-skill
      version: "1.0"
"""


def seed_project(
    root: Path,
    *,
    base_subject: bool = False,
    cand_subject: bool = True,
    cand_env: str = "",
    tested: list[str] | None = None,
) -> None:
    (root / "tasks").mkdir(parents=True, exist_ok=True)
    (root / "skills").mkdir(parents=True, exist_ok=True)
    if not (root / "skills" / "marker-skill").exists():
        shutil.copytree(FIXTURES / "subjects" / "marker-skill", root / "skills" / "marker-skill")
    (root / "tasks" / "hello.yaml").write_text(
        "id: hello\nname: hello\ninput_payload: say hi\nworkspace:\n  type: blank\n"
        "expectations:\n  - type: contains\n    stream: output\n"
        f"    value: \"{MARKER}\"\n",
        encoding="utf-8",
    )
    tested_yaml = "" if not tested else f"  tested_dimensions: [{', '.join(tested)}]\n"
    (root / "eval.yaml").write_text(
        EVAL_TEMPLATE.format(
            # The harness source is one argv element: no shell, no paths.
            command=json.dumps(["{python}", "-c", ECHO_SOURCE]),
            base_env="",
            cand_env=f"\n        MICRO_EVAL_TEST_EXTRA: {cand_env}" if cand_env else "",
            base_subject=SUBJECT_BLOCK if base_subject else "",
            cand_subject=SUBJECT_BLOCK if cand_subject else "",
            tested=tested_yaml,
        ),
        encoding="utf-8",
    )


def cli(root: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "micro_eval.cli.main", *args],
        cwd=root, capture_output=True, text=True, input=stdin, check=True,
    )


def run_cli(root: Path) -> dict:
    return json.loads(cli(root, "run", "--format", "json").stdout)


def test_subject_only_difference_is_comparable_with_conclusion(tmp_path: Path) -> None:
    seed_project(tmp_path)
    record = run_cli(tmp_path)
    decision = record["decision"]
    assert decision["comparability"] == {
        "schema_version": "1.0",
        "status": "comparable",
        "differing_dimensions": ["subject"],
        "tested_dimensions": None,
    }
    assert decision["verdict"] == "improved"
    digests = record["same_start_snapshot"]["dimension_digests"]
    assert set(digests) == {"base", "cand"}
    for column in digests.values():
        assert set(column) == {"harness", "model", "params", "subject", "environment"}
        assert all(len(value) == 64 and value == value.lower() for value in column.values())
    differing = {k for k in digests["base"] if digests["base"][k] != digests["cand"][k]}
    assert differing == {"subject"}


def test_two_differing_dimensions_block_the_conclusion_until_declared(tmp_path: Path) -> None:
    seed_project(tmp_path, cand_env="1")
    decision = run_cli(tmp_path)["decision"]
    assert decision["verdict"] == "not_comparable"
    assert decision["comparability"]["status"] == "not_comparable"
    assert decision["comparability"]["differing_dimensions"] == ["agent", "subject"]
    assert decision["recommended_action"] == (
        "change one dimension at a time, or declare evaluation.tested_dimensions"
    )

    declared = tmp_path / "declared"
    declared.mkdir()
    seed_project(declared, cand_env="1", tested=["agent", "subject"])
    restored = run_cli(declared)["decision"]
    assert restored["verdict"] == "improved"
    assert restored["comparability"]["status"] == "comparable"
    assert restored["comparability"]["tested_dimensions"] == ["agent", "subject"]
    assert any("intentional multi-dimension comparison" in c for c in restored["caveats"])


def test_identical_columns_carry_the_variance_caveat(tmp_path: Path) -> None:
    seed_project(tmp_path, base_subject=True, cand_subject=True)
    decision = run_cli(tmp_path)["decision"]
    assert decision["comparability"]["status"] == "comparable"
    assert decision["comparability"]["differing_dimensions"] == []
    assert decision["verdict"] != "not_comparable"
    assert any("run-to-run variance" in caveat for caveat in decision["caveats"])


def _base_cell(record: dict) -> str:
    return next(r["cell_id"] for r in record["results"] if r["configuration_id"] == "base")


def _vote(root: Path, record: dict) -> dict:
    """Re-vote the baseline cell as failed (agreeing with the validator)."""
    out = cli(
        root, "apply-evaluation", "--run-id", record["id"], "--cell-id", _base_cell(record),
        stdin=json.dumps({"pass_fail": "fail", "comment": "vote", "evaluator": "human"}),
    )
    return json.loads(out.stdout)["decision"]


def _run_json(root: Path, run_id: str) -> tuple[Path, dict]:
    path = root / ".micro-eval" / "runs" / run_id / "run.json"
    return path, json.loads(path.read_text(encoding="utf-8"))


def test_subject_and_environment_difference_is_not_comparable_after_recompute(tmp_path: Path) -> None:
    """Columns cannot declare their own environment yet, so edit the evidence."""
    seed_project(tmp_path)
    record = run_cli(tmp_path)
    path, data = _run_json(tmp_path, record["id"])
    data["same_start_snapshot"]["dimension_digests"]["cand"]["environment"] = "e" * 64
    path.write_text(json.dumps(data), encoding="utf-8")
    decision = _vote(tmp_path, record)
    assert decision["verdict"] == "not_comparable"
    assert decision["comparability"]["differing_dimensions"] == ["subject", "environment"]

    data["evaluation_contract"]["tested_dimensions"] = ["subject", "environment"]
    path.write_text(json.dumps(data), encoding="utf-8")
    restored = _vote(tmp_path, record)
    assert restored["verdict"] == "improved"
    assert restored["comparability"]["status"] == "comparable"


def test_old_run_without_dimension_digests_keeps_its_conclusion(tmp_path: Path) -> None:
    seed_project(tmp_path)
    record = run_cli(tmp_path)
    assert record["decision"]["verdict"] == "improved"
    path, data = _run_json(tmp_path, record["id"])
    del data["same_start_snapshot"]["dimension_digests"]
    data["decision"].pop("comparability", None)
    (data.get("evaluation_contract") or {}).pop("tested_dimensions", None)
    path.write_text(json.dumps(data), encoding="utf-8")

    # Reading the old run back already reports legacy, before any recompute.
    from micro_eval.store.run_store import RunStore

    read_back = RunStore(tmp_path).read_run(record["id"])
    assert read_back.decision is not None
    assert read_back.decision.verdict.value == "improved"
    assert read_back.decision.comparability is not None
    assert read_back.decision.comparability.status == "legacy"
    assert read_back.decision.caveats.count(
        "run predates per-dimension comparability; only same-start checks applied"
    ) == 1

    decision = _vote(tmp_path, record)
    assert decision["verdict"] == "improved"
    assert decision["comparability"]["status"] == "legacy"
    assert decision["comparability"]["differing_dimensions"] == []
    assert decision["caveats"].count(
        "run predates per-dimension comparability; only same-start checks applied"
    ) == 1


def test_old_run_with_sibling_decision_json_reads_back_as_legacy(tmp_path: Path) -> None:
    """Old runs may keep their decision only in decision.json next to run.json."""
    from micro_eval.store.run_store import RunStore

    seed_project(tmp_path)
    record = run_cli(tmp_path)
    path, data = _run_json(tmp_path, record["id"])
    del data["same_start_snapshot"]["dimension_digests"]
    decision = data.pop("decision")
    decision.pop("comparability", None)
    data["decision"] = None
    path.write_text(json.dumps(data), encoding="utf-8")
    (path.parent / "decision.json").write_text(json.dumps(decision), encoding="utf-8")

    read_back = RunStore(tmp_path).read_run(record["id"])
    assert read_back.decision is not None
    assert read_back.decision.verdict.value == "improved"
    assert read_back.decision.comparability is not None
    assert read_back.decision.comparability.status == "legacy"
    assert read_back.decision.caveats.count(
        "run predates per-dimension comparability; only same-start checks applied"
    ) == 1
