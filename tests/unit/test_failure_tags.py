"""Failure tags on human review results (GRO-1283, architecture spec Part I 5.7)."""

from __future__ import annotations

import asyncio
import json
import random
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from micro_eval.cli.main import app
from micro_eval.config.planner import build_run_plan
from micro_eval.engine.kernel import ExecutionKernel
from micro_eval.evaluation.human import build_human_evaluation
from micro_eval.evaluation.pairwise import apply_vote, load_or_create_session
from micro_eval.models.configuration import AgentSpec, ConfigurationSpec, EvaluationContract, ProjectConfigV2
from micro_eval.models.evaluation import EvaluationResult, normalize_failure_tags
from micro_eval.models.pairwise import PairwiseVoteRequest
from micro_eval.models.task import TaskSpec
from micro_eval.store.run_store import RunStore

runner = CliRunner()
GOLDEN = Path(__file__).resolve().parent.parent / "contract" / "golden"


def _base(**overrides):
    data = {"evaluation_id": "e1", "cell_id": "c1", "evaluator": "someone"}
    data.update(overrides)
    return data


# ---------------------------------------------------------------------------
# Model and normalization
# ---------------------------------------------------------------------------


def test_default_is_empty_and_omitted_from_serialization() -> None:
    evaluation = EvaluationResult.model_validate(_base())
    assert evaluation.failure_tags == []
    assert "failure_tags" not in evaluation.model_dump(mode="json")
    assert "failure_tags" not in evaluation.model_dump_json()


def test_old_golden_results_still_parse_and_round_trip_unchanged() -> None:
    for name in ("evaluation-result.json", "evaluation-result-pairwise.json"):
        raw = json.loads((GOLDEN / name).read_text())
        parsed = EvaluationResult.model_validate(raw)
        assert parsed.failure_tags == []
        assert parsed.model_dump(mode="json") == raw


def test_failure_tags_golden_fixture() -> None:
    raw = json.loads((GOLDEN / "evaluation-result-failure-tags.json").read_text())
    parsed = EvaluationResult.model_validate(raw)
    assert parsed.failure_tags == ["wrong-format", "missing_section"]
    assert parsed.model_dump(mode="json") == raw


def test_tags_are_deduplicated_in_input_order() -> None:
    assert normalize_failure_tags(["b", "a", "b", "a", "c"]) == ["b", "a", "c"]
    evaluation = EvaluationResult.model_validate(_base(evaluator_type="human", failure_tags=["x", "x"]))
    assert evaluation.failure_tags == ["x"]


@pytest.mark.parametrize(
    "bad",
    ["", "Upper", "-lead", "_lead", "has space", "a" * 41, "<b>", "ünï", "a.b", "tag\n"],
)
def test_invalid_tag_is_rejected_without_echoing_it(bad: str) -> None:
    with pytest.raises(ValueError) as info:
        normalize_failure_tags(["ok", bad])
    assert "#2" in str(info.value)
    if bad.strip():
        assert bad not in str(info.value)


def test_boundary_lengths_and_count() -> None:
    assert normalize_failure_tags(["a" * 40, "0", "a_b-c"]) == ["a" * 40, "0", "a_b-c"]
    ten = [f"t{i}" for i in range(10)]
    assert normalize_failure_tags(ten) == ten
    with pytest.raises(ValueError):
        normalize_failure_tags([*ten, "t10"])
    # Duplicates do not count toward the limit.
    assert len(normalize_failure_tags([*ten, *ten])) == 10


def test_model_rejects_invalid_and_non_list_values() -> None:
    with pytest.raises(ValidationError):
        EvaluationResult.model_validate(_base(evaluator_type="human", failure_tags=["BAD"]))
    with pytest.raises(ValidationError):
        EvaluationResult.model_validate(_base(evaluator_type="human", failure_tags="abc"))


@pytest.mark.parametrize("kind", ["validator", "llm_judge", "conversational_judge"])
def test_non_human_results_must_not_carry_tags(kind: str) -> None:
    with pytest.raises(ValidationError):
        EvaluationResult.model_validate(_base(evaluator_type=kind, failure_tags=["x"]))


# ---------------------------------------------------------------------------
# build_human_evaluation
# ---------------------------------------------------------------------------


def test_builder_keeps_untagged_ids_stable_and_tags_change_the_id() -> None:
    kwargs = dict(cell_id="c1", pass_fail="fail", score=0.0, comment="x", evaluator="m", created_at="20260101T000000Z")
    plain, _ = build_human_evaluation(**kwargs)
    again, _ = build_human_evaluation(**kwargs, failure_tags=[])
    tagged, _ = build_human_evaluation(**kwargs, failure_tags=["a"])
    assert plain.evaluation_id == again.evaluation_id
    assert plain.evaluation_id != tagged.evaluation_id
    assert tagged.failure_tags == ["a"]


def test_builder_rejects_a_tag_equal_to_a_secret(monkeypatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_TOKEN", "sekret1234")
    with pytest.raises(ValueError) as info:
        build_human_evaluation(
            cell_id="c1", pass_fail=None, score=None, failure_tags=["sekret1234"]
        )
    assert "sekret1234" not in str(info.value)


# ---------------------------------------------------------------------------
# CLI end to end
# ---------------------------------------------------------------------------


def _config() -> ProjectConfigV2:
    configurations = [
        ConfigurationSpec(
            id=name,
            name=name,
            role=role,
            repetitions=1,
            agent=AgentSpec(name=name, command=[sys.executable, "-c", f"print('{name} output')"]),
        )
        for name, role in (("alpha", "baseline"), ("beta", "candidate"))
    ]
    config = ProjectConfigV2(
        project_name="tags-test",
        configurations=configurations,
        evaluation=EvaluationContract(decision_threshold=0.5),
    )
    config.config_hash = "config-hash-tags"
    return config


def _execute(tmp_path: Path):
    tasks = [TaskSpec(id="task-1", name="Task 1", input_payload="go")]
    plan = build_run_plan(_config(), tasks, project_root=tmp_path)
    record = asyncio.run(ExecutionKernel(tmp_path).run(plan))
    return RunStore(tmp_path), record


def _evaluate(tmp_path: Path, monkeypatch, record, cell_id: str, payload: dict, *tags: str):
    monkeypatch.chdir(tmp_path)
    args = ["apply-evaluation", "--run-id", record.id, "--cell-id", cell_id]
    for tag in tags:
        args += ["--tag", tag]
    return runner.invoke(app, args, input=json.dumps(payload))


def test_cli_tag_option_persists_tags_in_run_json(tmp_path: Path, monkeypatch) -> None:
    store, record = _execute(tmp_path)
    cell = record.results[0].cell_id
    result = _evaluate(
        tmp_path, monkeypatch, record, cell,
        {"pass_fail": "fail", "score": 0.0, "comment": "bad", "evaluator": "xz"},
        "wrong-format", "hallucination", "wrong-format",
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["evaluation"]["failure_tags"] == ["wrong-format", "hallucination"]
    saved = store.read_run(record.id)
    human = [e for e in saved.evaluations if e.evaluator_type == "human"]
    assert [e.failure_tags for e in human] == [["wrong-format", "hallucination"]]
    # Machine results stay untagged and the persisted file omits empty tags.
    on_disk = json.loads((tmp_path / ".micro-eval" / "runs" / record.id / "run.json").read_text())
    for evaluation in on_disk["evaluations"]:
        assert ("failure_tags" in evaluation) == (evaluation["evaluator_type"] == "human")
    cell_file = tmp_path / ".micro-eval" / "runs" / record.id / "cells" / cell / "evaluation.json"
    assert "wrong-format" in cell_file.read_text()


def test_cli_payload_and_option_tags_merge(tmp_path: Path, monkeypatch) -> None:
    store, record = _execute(tmp_path)
    result = _evaluate(
        tmp_path, monkeypatch, record, record.results[0].cell_id,
        {"pass_fail": "pass", "failure_tags": ["from-json"], "evaluator": "xz"}, "from-flag",
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["evaluation"]["failure_tags"] == ["from-json", "from-flag"]


def test_cli_without_tags_is_unchanged(tmp_path: Path, monkeypatch) -> None:
    store, record = _execute(tmp_path)
    result = _evaluate(
        tmp_path, monkeypatch, record, record.results[0].cell_id,
        {"pass_fail": "pass", "evaluator": "xz"},
    )
    assert result.exit_code == 0, result.output
    assert "failure_tags" not in json.loads(result.stdout)["evaluation"]


@pytest.mark.parametrize("bad", ["Bad Tag", "x" * 5000, "<script>"])
def test_cli_invalid_tag_errors_without_echo_or_write(tmp_path: Path, monkeypatch, bad: str) -> None:
    store, record = _execute(tmp_path)
    before = len(store.read_run(record.id).evaluations)
    result = _evaluate(
        tmp_path, monkeypatch, record, record.results[0].cell_id,
        {"pass_fail": "pass", "evaluator": "xz"}, bad,
    )
    assert result.exit_code == 1
    assert bad not in result.output
    assert len(store.read_run(record.id).evaluations) == before


def test_cli_more_than_ten_tags_errors(tmp_path: Path, monkeypatch) -> None:
    store, record = _execute(tmp_path)
    result = _evaluate(
        tmp_path, monkeypatch, record, record.results[0].cell_id,
        {"pass_fail": "pass", "evaluator": "xz"}, *[f"t{i}" for i in range(11)],
    )
    assert result.exit_code == 1
    assert "at most 10" in result.output


def test_tags_never_change_the_verdict(tmp_path: Path, monkeypatch) -> None:
    store, record = _execute(tmp_path)
    cell = record.results[0].cell_id
    payload = {"pass_fail": "fail", "score": 0.0, "evaluator": "xz"}
    plain = json.loads(_evaluate(tmp_path, monkeypatch, record, cell, payload).stdout)["decision"]
    tagged = json.loads(_evaluate(tmp_path, monkeypatch, record, cell, payload, "a", "b").stdout)["decision"]
    for key in ("verdict", "confidence", "caveats", "aggregation", "comparability"):
        assert plain.get(key) == tagged.get(key), key


def test_last_human_review_replaces_earlier_tags(tmp_path: Path, monkeypatch) -> None:
    store, record = _execute(tmp_path)
    cell = record.results[0].cell_id
    _evaluate(tmp_path, monkeypatch, record, cell, {"pass_fail": "fail", "evaluator": "a"}, "first")
    _evaluate(tmp_path, monkeypatch, record, cell, {"pass_fail": "fail", "evaluator": "b"}, "second")
    humans = [e for e in store.read_run(record.id).evaluations if e.evaluator_type == "human"]
    assert [e.failure_tags for e in humans] == [["first"], ["second"]]


# ---------------------------------------------------------------------------
# Blind vote
# ---------------------------------------------------------------------------


def _vote(tmp_path: Path, **tags):
    store, record = _execute(tmp_path)
    session = load_or_create_session(store, record, random.Random(0))
    pair = session.pairs[0]
    request = PairwiseVoteRequest(pair_id=pair.pair_id, winner="left", evaluator="xz", **tags)
    apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    return store, record, pair


def test_vote_tags_land_on_the_matching_slot_only(tmp_path: Path) -> None:
    store, record, pair = _vote(
        tmp_path, left_failure_tags=["fine"], right_failure_tags=["wrong-format", "wrong-format"]
    )
    by_cell = {e.cell_id: e for e in store.read_run(record.id).evaluations if e.evaluator_type == "human"}
    assert by_cell[pair.left_cell_id].failure_tags == ["fine"]
    assert by_cell[pair.right_cell_id].failure_tags == ["wrong-format"]


def test_vote_without_tags_is_unchanged(tmp_path: Path) -> None:
    store, record, _ = _vote(tmp_path)
    humans = [e for e in store.read_run(record.id).evaluations if e.evaluator_type == "human"]
    assert len(humans) == 2 and all(e.failure_tags == [] for e in humans)


def test_vote_rejects_invalid_tags_in_the_model() -> None:
    with pytest.raises(ValidationError):
        PairwiseVoteRequest(pair_id="pair-0", winner="left", evaluator="x", left_failure_tags=["BAD"])
    with pytest.raises(ValidationError):
        PairwiseVoteRequest(
            pair_id="pair-0", winner="left", evaluator="x", right_failure_tags=[f"t{i}" for i in range(11)]
        )


def test_vote_cli_rejects_invalid_tags_without_echo(tmp_path: Path, monkeypatch) -> None:
    store, record = _execute(tmp_path)
    session = load_or_create_session(store, record, random.Random(0))
    monkeypatch.chdir(tmp_path)
    payload = {
        "pair_id": session.pairs[0].pair_id,
        "winner": "left",
        "evaluator": "xz",
        "left_failure_tags": ["<img src=x>"],
    }
    result = runner.invoke(app, ["pairwise", "vote", "--run-id", record.id], input=json.dumps(payload))
    assert result.exit_code == 1
    error = json.loads(result.output.strip().splitlines()[-1])
    assert error["reason"] == "invalid_failure_tags" and error["kind"] == "validation"
    assert "<img" not in result.output
    assert len([e for e in store.read_run(record.id).evaluations if e.evaluator_type == "human"]) == 0


def test_vote_cli_accepts_tags(tmp_path: Path, monkeypatch) -> None:
    store, record = _execute(tmp_path)
    session = load_or_create_session(store, record, random.Random(0))
    monkeypatch.chdir(tmp_path)
    payload = {
        "pair_id": session.pairs[0].pair_id,
        "winner": "right",
        "evaluator": "xz",
        "right_failure_tags": ["ok-tag"],
    }
    result = runner.invoke(app, ["pairwise", "vote", "--run-id", record.id], input=json.dumps(payload))
    assert result.exit_code == 0, result.output
    tagged = [e for e in store.read_run(record.id).evaluations if e.failure_tags]
    assert [e.cell_id for e in tagged] == [session.pairs[0].right_cell_id]



def test_cli_rejects_a_short_secret_tag_without_writing(tmp_path: Path, monkeypatch) -> None:
    # GRO-1283 review round 1: values shorter than four characters slipped
    # through the comment helper's length floor.
    store, record = _execute(tmp_path)
    cell = record.results[0].cell_id
    monkeypatch.setenv("MICRO_EVAL_SECRET_REVIEW_CANARY", "abc")
    before = len(store.read_run(record.id).evaluations)
    result = _evaluate(
        tmp_path, monkeypatch, record, cell,
        {"pass_fail": "fail", "comment": "bad", "evaluator": "xz"},
        "abc",
    )
    assert result.exit_code != 0
    assert '"abc"' not in result.output
    saved = store.read_run(record.id)
    assert len(saved.evaluations) == before
    run_json = (tmp_path / ".micro-eval" / "runs" / record.id / "run.json").read_text()
    assert '"abc"' not in run_json
