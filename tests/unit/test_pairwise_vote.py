"""Blind pairwise voting coverage (GRO-1065, I9.1 step 5).

Acceptance/regression tests written after the implementation was verified
manually end-to-end against a real mock run (no TDD). Uses the ExecutionKernel
like test_human_evaluation_store.py: two columns executed by `sys.executable
-c` with distinguishable ids/names; one side prints its cwd so identity
masking is observable.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from micro_eval.cli.main import app
from micro_eval.config.planner import build_run_plan
from micro_eval.engine.kernel import ExecutionKernel
from micro_eval.evaluation.pairwise import (
    PairwiseError,
    apply_vote,
    build_pairwise_view,
    build_pairs,
    build_view,
    load_or_create_session,
    mask_identity,
)
from micro_eval.models.configuration import AgentSpec, ConfigurationSpec, EvaluationContract, ProjectConfigV2
from micro_eval.models.evaluation import EvaluationResult, PairwiseVoteMeta
from micro_eval.models.pairwise import BlindPairSession, PairwiseVoteRequest
from micro_eval.models.task import TaskSpec
from micro_eval.store.run_store import RunStore

ALPHA_ID = "cfg-alpha-7f3"
BETA_ID = "cfg-beta-9c1"
ALPHA_NAME = "Alpha Hidden Name"
BETA_NAME = "Beta Hidden Name"

SIDE_KEYS = {"status", "text", "text_source", "truncated", "original_bytes", "cost"}
COST_KEYS = {"amount", "currency", "source"}
PAIR_KEYS = {"pair_id", "index", "task_id", "repetition", "voted", "blocked", "my_vote", "left", "right"}
VIEW_KEYS = {"schema_version", "state", "total_pairs", "voted_pairs", "skipped_pairs", "pairs", "reveal"}
REVEAL_KEYS = {"pair_id", "left", "right"}
REVEAL_SIDE_KEYS = {"configuration_id", "configuration_name", "role"}

VOTE_SCRIPT = """
import json
import sys
from pathlib import Path

from micro_eval.evaluation.pairwise import PairwiseError, apply_vote
from micro_eval.models.pairwise import PairwiseVoteRequest
from micro_eval.store.run_store import RunStore

run_id = sys.argv[1]
payload = json.loads(sys.argv[2])
out = Path(sys.argv[3])
try:
    response = apply_vote(
        RunStore(Path.cwd()), run_id, PairwiseVoteRequest(**payload), payload["evaluator"]
    )
    out.write_text(f"ok {response.state} {response.voted_pairs}/{response.total_pairs}")
except PairwiseError as exc:
    out.write_text(f"err {exc.kind} {exc.reason}")
except Exception as exc:  # noqa: BLE001
    out.write_text(f"crash {type(exc).__name__}")
"""


def _agent_command(print_payload: str) -> list[str]:
    return [sys.executable, "-c", f"print({print_payload!r})"]


def _make_config(
    *,
    repetitions: int,
    tasks: int = 1,
    threshold: float | None = 0.5,
    alpha_repetitions: int | None = None,
) -> ProjectConfigV2:
    configurations = [
        ConfigurationSpec(
            id=ALPHA_ID,
            name=ALPHA_NAME,
            role="baseline",
            repetitions=alpha_repetitions if alpha_repetitions is not None else repetitions,
            agent=AgentSpec(
                name=ALPHA_NAME,
                command=[
                    sys.executable,
                    "-c",
                    "import os; print('alpha says hello from ' + os.getcwd())",
                ],
            ),
        ),
        ConfigurationSpec(
            id=BETA_ID,
            name=BETA_NAME,
            role="candidate",
            repetitions=repetitions,
            agent=AgentSpec(name=BETA_NAME, command=_agent_command("beta output line")),
        ),
    ]
    evaluation = EvaluationContract(decision_threshold=threshold)
    config = ProjectConfigV2(
        project_name="pairwise-test",
        configurations=configurations,
        evaluation=evaluation,
    )
    config.config_hash = "config-hash-pw"
    return config


def _execute(tmp_path: Path, config: ProjectConfigV2, tasks: int = 1) -> tuple[RunStore, object]:
    task_specs = [
        TaskSpec(id=f"task-{index}", name=f"Task {index}", input_payload="go")
        for index in range(1, tasks + 1)
    ]
    plan = build_run_plan(config, task_specs, project_root=tmp_path)
    record = asyncio.run(ExecutionKernel(tmp_path).run(plan))
    store = RunStore(tmp_path)
    return store, record


def _session_of(store: RunStore, record, rng=None) -> BlindPairSession:
    return load_or_create_session(store, record, rng if rng is not None else random.Random(0))


def _vote_for(
    store: RunStore,
    record,
    evaluator: str,
    *,
    winner_config: str | None,
    comment: str = "",
    rng=None,
):
    """Vote on the first unvoted pair, choosing the slot of ``winner_config``."""
    record = store.read_run(record.id)  # latest persisted evaluations
    session = _session_of(store, record, rng)
    view = build_view(store, record, session, evaluator)
    pair = next(item for item in view.pairs if not item.voted)
    persisted = session.pairs[pair.index - 1]
    if winner_config is None:
        winner = "same"
    else:
        results = {result.cell_id: result for result in record.results}
        winner = (
            "left"
            if results[persisted.left_cell_id].configuration_id == winner_config
            else "right"
        )
    # Re-read the record so the vote sees the latest persisted evaluations.
    record = store.read_run(record.id)
    return apply_vote(
        store,
        record.id,
        PairwiseVoteRequest(pair_id=pair.pair_id, winner=winner, comment=comment, evaluator=evaluator),
        evaluator,
        rng=rng,
    )


def _pairwise_evaluations(record) -> list:
    return [
        evaluation
        for evaluation in record.evaluations
        if (evaluation.evaluator_meta or {}).get("pairwise_vote") is not None
    ]


def _identity_strings(record, tmp_path: Path) -> list[str]:
    values = [ALPHA_ID, BETA_ID, ALPHA_NAME, BETA_NAME, str(tmp_path.resolve())]
    for result in record.results:
        values.append(result.cell_id)
    return [value for value in values if value]


# ---------------------------------------------------------------------------
# Pairing
# ---------------------------------------------------------------------------


def test_three_pairs_for_repetitions_three_sorted_by_rep(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=3))
    pairs, skipped = build_pairs(record)
    assert skipped == 0
    assert [pair.repetition for pair in pairs] == [1, 2, 3]
    assert all(pair.left.configuration_id != pair.right.configuration_id for pair in pairs)


def test_mismatched_repetition_counts_skip_missing_side(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1, alpha_repetitions=2))
    pairs, skipped = build_pairs(record)
    assert len(pairs) == 1
    assert skipped == 1
    view = build_view(store, record, _session_of(store, record), "xz")
    assert view.total_pairs == 1
    assert view.skipped_pairs == 1


def test_three_columns_is_not_pairwise(tmp_path: Path) -> None:
    config = _make_config(repetitions=1)
    config.configurations.append(
        ConfigurationSpec(
            id="cfg-gamma",
            name="Gamma",
            agent=AgentSpec(name="Gamma", command=_agent_command("gamma")),
        )
    )
    store, record = _execute(tmp_path, config)
    with pytest.raises(PairwiseError) as excinfo:
        build_pairwise_view(store, record.id, "xz")
    assert excinfo.value.reason == "not_pairwise"
    assert excinfo.value.kind == "validation"


def test_running_run_is_refused(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    run_path = tmp_path / ".micro-eval" / "runs" / record.id / "run.json"
    data = json.loads(run_path.read_text())
    data["status"] = "running"
    run_path.write_text(json.dumps(data))
    with pytest.raises(PairwiseError) as excinfo:
        build_pairwise_view(store, record.id, "xz")
    assert excinfo.value.reason == "run_not_finished"
    assert excinfo.value.kind == "conflict"


def test_zero_pairs_stay_blind(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    run_path = tmp_path / ".micro-eval" / "runs" / record.id / "run.json"
    data = json.loads(run_path.read_text())
    data["results"] = [item for item in data["results"] if ALPHA_ID in item["cell_id"]]
    data["status"] = "partial"
    run_path.write_text(json.dumps(data))
    view = build_pairwise_view(store, record.id, "xz")
    assert view.total_pairs == 0
    assert view.state == "blind"
    assert view.reveal is None
    assert view.skipped_pairs == 1


# ---------------------------------------------------------------------------
# Mapping stability
# ---------------------------------------------------------------------------


def test_session_mapping_is_stable_across_views(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=3))
    first = build_pairwise_view(store, record.id, "xz")
    second = build_pairwise_view(store, record.id, "xz")
    assert [(p.pair_id, p.left.text) for p in first.pairs] == [(p.pair_id, p.left.text) for p in second.pairs]
    # blind-pairs.json exists but is not part of the manifest projection.
    run_dir = tmp_path / ".micro-eval" / "runs" / record.id
    assert (run_dir / "blind-pairs.json").exists()
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert all("blind-pairs" not in artifact["path"] for artifact in manifest["artifacts"])


def test_injected_rng_yields_deterministic_mapping(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=3))
    view = build_pairwise_view(store, record.id, "xz", rng=random.Random(7))
    session_one = load_or_create_session(store, record, random.Random(7))
    assert [pair.pair_id for pair in session_one.pairs] == [p.pair_id for p in view.pairs]
    ids = [pair.pair_id for pair in session_one.pairs]
    assert len(set(ids)) == 3
    fresh = RunStore(tmp_path)
    assert fresh.blind_pairs_path(record).exists()


# ---------------------------------------------------------------------------
# Identity-free payload
# ---------------------------------------------------------------------------


def test_payload_has_no_identity_fields_or_values(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=3))
    view = build_pairwise_view(store, record.id, "xz")
    payload = json.dumps(view.model_dump(mode="json"))

    def check_keys(node, allowed, where) -> None:
        assert set(node.keys()) == allowed, where

    check_keys(view.model_dump(mode="json"), VIEW_KEYS, "view")
    for pair in view.pairs:
        check_keys(pair.model_dump(mode="json"), PAIR_KEYS, "pair")
        for side in (pair.left, pair.right):
            check_keys(side.model_dump(mode="json"), SIDE_KEYS, "side")
            if side.cost is not None:
                check_keys(side.cost.model_dump(mode="json"), COST_KEYS, "cost")
    assert view.reveal is None

    for needle in _identity_strings(record, tmp_path):
        assert needle not in payload, f"identity leaked: {needle}"
    # The cwd-printing side must be masked with [project]/[cell] markers.
    masked = any(
        ("[project]" in side.text or "[cell]" in side.text)
        for pair in view.pairs
        for side in (pair.left, pair.right)
    )
    assert masked


def test_mask_identity_strips_partial_needle_suffix_at_truncation_edge(tmp_path: Path) -> None:
    from micro_eval.models.run import CellResult

    cell_id = "run-x::task-y::cfg-alpha-7f3::rep-1"
    result = CellResult(
        cell_id=cell_id,
        run_id="run-x",
        task_id="task-y",
        configuration_id="cfg-alpha-7f3",
        configuration_name="Alpha",
        repetition=1,
        status="pass",
    )
    record = type("R", (), {"results": [result]})()

    # Tail cut in the middle of the cell path: the remaining prefix still
    # contains the full configuration id and must not reach the payload.
    cut = f"{tmp_path}/cells/run-x::task-y::cfg-alpha-7f3"
    masked = mask_identity(cut, record=record, project_root=tmp_path, truncated=True)
    assert "cfg-alpha-7f3" not in masked
    assert "cfg-al" not in masked
    assert masked.endswith("[cell]")

    # Tail cut in the middle of the project root itself.
    root = str(tmp_path.resolve())
    partial_root = root[: len(root) - 3]
    masked_root = mask_identity(partial_root, record=record, project_root=tmp_path, truncated=True)
    assert not partial_root.endswith(masked_root) or "[project]" in masked_root
    assert masked_root.endswith("[project]")

    # The tail strip is unconditional since round 8 (redaction expansion
    # can cut artifacts without any truncated flag), so the same tail is
    # masked even when the page read itself was not truncated.
    untruncated = mask_identity(cut, record=record, project_root=tmp_path, truncated=False)
    assert "cfg-alpha-7f3" not in untruncated
    assert untruncated.endswith("[cell]")


def test_redaction_expansion_cut_masks_partial_cell_path(tmp_path: Path, monkeypatch) -> None:
    """Round-8 finding 1: a redaction-expansion cut leaks a full column id.

    The adapter replaces a secret with a longer placeholder and re-clips to
    the byte cap without setting any truncated flag; the artifact tail can
    then end mid cell path with the complete configuration id intact. The
    view must not leak it even though every truncation flag is False.
    """
    monkeypatch.setenv("MICRO_EVAL_SECRET_ROUND8", "s3cret")
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    run_path = tmp_path / ".micro-eval" / "runs" / record.id / "run.json"
    data = json.loads(run_path.read_text())

    target = next(item for item in data["results"] if ALPHA_ID in item["cell_id"])
    cell_id = target["cell_id"]
    # Shape the persisted output exactly like the adapter's post-redaction
    # clip: placeholder + padding + a partial cell path whose tail keeps the
    # full configuration id ("run-x::task-y::cfg-alpha-7f3::" shape).
    partial = cell_id[: cell_id.rfind("::rep") + 2]  # keep the trailing "::"
    crafted = f"[REDACTED:MICRO_EVAL_SECRET_ROUND8] {'p' * 12} {partial}"
    assert crafted.endswith(f"{ALPHA_ID}::")
    assert target["output_truncated"] is False
    assert target["stdout_truncated"] is False
    output_path = (
        tmp_path / ".micro-eval" / "runs" / record.id / "cells" / cell_id / "output.txt"
    )
    output_path.write_text(crafted)

    view = build_pairwise_view(store, record.id, "xz")
    sides = [side for pair in view.pairs for side in (pair.left, pair.right)]
    leaking = [side for side in sides if ALPHA_ID in side.text or partial in side.text]
    assert not leaking, f"identity leaked: {leaking[0].text!r}"
    assert any(side.text.endswith("[cell]") for side in sides), [s.text for s in sides]


def test_concurrent_first_get_does_not_report_stale(tmp_path: Path, monkeypatch) -> None:
    """Round-8 finding 2: a concurrent first GET must not see pairs_stale.

    Another request creates a valid session between this request's read
    (file absent) and its occupancy check. The check now happens under the
    lock after a re-read, so the winner's session is returned instead of a
    spurious pairs_stale.
    """
    from micro_eval.evaluation import pairwise as pairwise_module
    from micro_eval.evaluation.pairwise import load_or_create_session

    store, record = _execute(tmp_path, _make_config(repetitions=1))
    real_read = pairwise_module._read_and_validate_session
    state = {"injected": False}

    def racing_read(store_arg, record_arg):
        if not state["injected"]:
            state["injected"] = True
            # The concurrent winner persists a valid session right after our
            # own (absent) read and before any occupancy check.
            winner = pairwise_module.build_session(record_arg, random.Random(9))
            store_arg.atomic_write_text(
                store_arg.blind_pairs_path(record_arg), winner.model_dump_json(indent=2)
            )
            return None  # what this request observed: no session yet
        return real_read(store_arg, record_arg)

    monkeypatch.setattr(pairwise_module, "_read_and_validate_session", racing_read)
    session = load_or_create_session(store, record, random.Random(3))
    assert len(session.pairs) == 1
    # The persisted mapping is the winner's, not ours: our payload was
    # never written over it.
    persisted = real_read(store, store.read_run(record.id))
    assert [pair.pair_id for pair in persisted.pairs] == [pair.pair_id for pair in session.pairs]


def test_source_truncation_masks_partial_cell_path(tmp_path: Path) -> None:
    """Round-7 finding 1: a source-truncated artifact leaks a cell prefix.

    A low output_cap_bytes cuts the stored output in the middle of a cell
    path, keeping the complete configuration id in the tail. The page read
    (64 KiB cap) does not truncate again, so only the source-truncation
    flag can tell mask_identity to strip the partial needle.
    """
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    run_path = tmp_path / ".micro-eval" / "runs" / record.id / "run.json"
    data = json.loads(run_path.read_text())

    target = next(item for item in data["results"] if ALPHA_ID in item["cell_id"])
    cell_id = target["cell_id"]
    # The artifact file ends mid cell path, right after the config id —
    # exactly the reviewer's reproduction shape ("run-123::task::cfg-alpha").
    partial = cell_id[: cell_id.rfind("::rep")]
    assert ALPHA_ID in partial
    output_path = (
        tmp_path / ".micro-eval" / "runs" / record.id / "cells" / cell_id / "output.txt"
    )
    output_path.write_text(partial)
    target["output_truncated"] = True
    run_path.write_text(json.dumps(data))

    view = build_pairwise_view(store, record.id, "xz")
    sides = [side for pair in view.pairs for side in (pair.left, pair.right)]
    leaking = [side for side in sides if ALPHA_ID in side.text or partial in side.text]
    assert not leaking, f"identity leaked: {leaking[0].text!r}"
    masked = [side for side in sides if side.text.endswith("[cell]")]
    assert masked, [side.text for side in sides]
    # The side is also reported as truncated now (stdout-mode misreport of
    # output_truncated=False is compensated by stdout_truncated/合并标志).
    masked_side = next(side for side in sides if side.text.endswith("[cell]"))
    assert masked_side.truncated is True


def test_low_output_cap_reports_truncated(tmp_path: Path) -> None:
    """Round-7 finding 1b: a low output cap must surface truncated=true.

    In stdout mode the truncated stdout is stored as the output artifact
    with output_truncated=False (engine adapter behavior); the view now
    reports truncation via the combined source flags instead of the
    unreliable per-kind field.
    """
    config = _make_config(repetitions=1)
    config.guardrails.output_cap_bytes = 50
    config.configurations[0].agent.command = [
        sys.executable,
        "-c",
        "print('x' * 200)",
    ]
    store, record = _execute(tmp_path, config)
    run_path = tmp_path / ".micro-eval" / "runs" / record.id / "run.json"
    data = json.loads(run_path.read_text())
    alpha = next(item for item in data["results"] if ALPHA_ID in item["cell_id"])
    # Confirm the engine really produced the stdout-mode shape this test
    # relies on (truncated stdout stored as output, output_truncated False).
    assert alpha["stdout_truncated"] is True
    assert alpha["output_truncated"] is False

    view = build_pairwise_view(store, record.id, "xz")
    alpha_side = next(
        side
        for pair in view.pairs
        for side in (pair.left, pair.right)
        if side.text and set(side.text) == {"x"}
    )
    assert alpha_side.truncated is True
    assert len(alpha_side.text) <= 50


def test_mask_identity_reviewer_shape_longest_suffix_wins(tmp_path: Path) -> None:
    """Round-3 review finding 1, reviewer's exact reproduction shape.

    Two cell ids share the ``run-123::`` head; the longer one diverges early.
    The display cap cuts inside the shorter id right after
    ``...secret-run-123::``. The old code matched the longer needle's short
    prefix ``run-123::`` first and returned, leaking
    ``run-123::t::secret-[cell]``.
    """
    from micro_eval.models.run import CellResult

    cell_a = "run-123::t::secret-run-123::rep-1"
    cell_b = "run-123::zzzzzzzzzzzzzzzzzzzzzz::rep-99"
    assert len(cell_b) > len(cell_a)
    results = [
        CellResult(
            cell_id=cell_a,
            run_id="run-123",
            task_id="t",
            configuration_id="cfg-secret",
            configuration_name="Secret",
            repetition=1,
            status="pass",
        ),
        CellResult(
            cell_id=cell_b,
            run_id="run-123",
            task_id="t2",
            configuration_id="cfg-b",
            configuration_name="B",
            repetition=1,
            status="pass",
        ),
    ]
    record = type("R", (), {"results": results})()
    truncated_tail = f"noise before {cell_a[: len(cell_a) - len('rep-1')]}"

    out = mask_identity(truncated_tail, record=record, project_root=tmp_path, truncated=True)
    assert "run-123" not in out, f"leaked column identity: {out}"
    assert "secret" not in out, f"leaked column identity: {out}"
    assert out.endswith("[cell]")


def test_mask_identity_replaces_cells_project_and_home(tmp_path: Path) -> None:
    from micro_eval.models.run import CellResult

    result = CellResult(
        cell_id="run-x::task-y::cfg-alpha-7f3::rep-1",
        run_id="run-x",
        task_id="task-y",
        configuration_id="cfg-alpha-7f3",
        configuration_name="Alpha",
        repetition=1,
        status="pass",
    )
    record = type("R", (), {"results": [result]})()
    text = (
        f"path={tmp_path}/.micro-eval/runs/run-x::task-y::cfg-alpha-7f3::rep-1/stdout.txt "
        f"home={Path.home()}/x"
    )
    masked = mask_identity(text, record=record, project_root=tmp_path, truncated=False)
    assert "cfg-alpha-7f3" not in masked
    assert "[cell]" in masked and "[project]" in masked and "[home]" in masked


# ---------------------------------------------------------------------------
# Vote persistence and decision
# ---------------------------------------------------------------------------


def test_vote_decision_by_candidate_and_baseline(tmp_path: Path) -> None:
    for winner_config, expected in ((BETA_ID, "improved"), (ALPHA_ID, "regressed"), (None, "inconclusive")):
        project = tmp_path / f"case-{expected}"
        project.mkdir()
        store, record = _execute(project, _make_config(repetitions=1))
        _vote_for(store, record, "xz", winner_config=winner_config)
        updated = store.read_run(record.id)
        assert updated.decision is not None
        assert updated.decision.verdict == expected, (
            f"winner={winner_config}: {updated.decision.verdict} (caveats: {updated.decision.caveats})"
        )


@pytest.mark.parametrize(
    "votes,expected",
    [
        ([BETA_ID, BETA_ID, BETA_ID], "improved"),
        ([BETA_ID, BETA_ID, None], "improved"),
        ([BETA_ID, BETA_ID, ALPHA_ID], "inconclusive"),
        ([None, None, None], "inconclusive"),
        ([ALPHA_ID, ALPHA_ID, ALPHA_ID], "regressed"),
    ],
)
def test_repetition_three_decision_table(tmp_path: Path, votes, expected) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=3))
    for winner_config in votes:
        _vote_for(store, record, "xz", winner_config=winner_config)
    updated = store.read_run(record.id)
    assert updated.decision is not None
    assert updated.decision.verdict == expected, (
        f"votes={votes}: {updated.decision.verdict} (caveats: {updated.decision.caveats})"
    )
    decision_path = tmp_path / ".micro-eval" / "runs" / record.id / "decision.json"
    persisted = json.loads(decision_path.read_text())
    assert persisted["verdict"] == expected


def test_vote_writes_two_human_evaluations_with_pairwise_meta(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session = _session_of(store, record)
    pair = session.pairs[0]
    results = {result.cell_id: result for result in record.results}
    left_config = results[pair.left_cell_id].configuration_id

    apply_vote(
        store,
        record.id,
        PairwiseVoteRequest(pair_id=pair.pair_id, winner="left", comment="left wins", evaluator="xz"),
        "xz",
        rng=random.Random(0),
    )
    updated = store.read_run(record.id)
    pairwise = _pairwise_evaluations(updated)
    assert len(pairwise) == 2
    by_cell = {evaluation.cell_id: evaluation for evaluation in pairwise}
    assert set(by_cell) == {pair.left_cell_id, pair.right_cell_id}

    left_eval = by_cell[pair.left_cell_id]
    right_eval = by_cell[pair.right_cell_id]
    assert left_eval.evaluator_type == "human"
    assert left_eval.evaluator == "xz"
    assert left_eval.pass_fail == "pass" and left_eval.score == 1.0
    assert right_eval.pass_fail == "fail" and right_eval.score == 0.0
    assert left_eval.comment == right_eval.comment == "left wins"
    assert left_eval.evidence_refs and right_eval.evidence_refs

    expected_fields = {
        "schema_version",
        "pair_id",
        "winner_configuration_id",
        "same",
        "left_configuration_id",
        "right_configuration_id",
        "winner_slot",
        "slot",
    }
    for evaluation in (left_eval, right_eval):
        meta = evaluation.evaluator_meta["pairwise_vote"]
        assert set(meta) == expected_fields
        assert meta["pair_id"] == pair.pair_id
        assert meta["winner_slot"] == "left"
        assert meta["winner_configuration_id"] == left_config
        assert meta["same"] is False
    assert by_cell[pair.left_cell_id].evaluator_meta["pairwise_vote"]["slot"] == "left"
    assert by_cell[pair.right_cell_id].evaluator_meta["pairwise_vote"]["slot"] == "right"

    # results' pass_fail is overridden by the human evaluation
    updated_results = {result.cell_id: result for result in updated.results}
    assert updated_results[pair.left_cell_id].pass_fail == "pass"
    assert updated_results[pair.right_cell_id].pass_fail == "fail"

    # per-cell evaluation.json projections carry the new records
    run_dir = tmp_path / ".micro-eval" / "runs" / record.id
    for cell_id in (pair.left_cell_id, pair.right_cell_id):
        cell_evals = json.loads(
            (run_dir / "cells" / cell_id / "evaluation.json").read_text()
        )
        assert any(
            "pairwise_vote" in (item.get("evaluator_meta") or {}) for item in cell_evals
        )


def test_same_vote_passes_both_sides(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session = _session_of(store, record)
    apply_vote(
        store,
        record.id,
        PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="same", comment="", evaluator="xz"),
        "xz",
        rng=random.Random(0),
    )
    updated = store.read_run(record.id)
    for evaluation in _pairwise_evaluations(updated):
        assert evaluation.pass_fail == "pass"
        assert evaluation.score == 1.0
        assert evaluation.evaluator_meta["pairwise_vote"]["same"] is True
        assert evaluation.evaluator_meta["pairwise_vote"]["winner_configuration_id"] is None


def test_reveal_only_after_all_pairs_and_per_member(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=3))
    session = _session_of(store, record)

    for index in range(2):
        apply_vote(
            store,
            record.id,
            PairwiseVoteRequest(pair_id=session.pairs[index].pair_id, winner="left", comment="", evaluator="xz"),
            "xz",
            rng=random.Random(0),
        )
        view = build_pairwise_view(store, record.id, "xz")
        assert view.state == "blind"
        assert view.reveal is None
        assert view.voted_pairs == index + 1

    apply_vote(
        store,
        record.id,
        PairwiseVoteRequest(pair_id=session.pairs[2].pair_id, winner="same", comment="", evaluator="xz"),
        "xz",
        rng=random.Random(0),
    )
    view = build_pairwise_view(store, record.id, "xz")
    assert view.state == "revealed"
    assert view.reveal is not None
    assert len(view.reveal.pairs) == 3
    reveal_ids = {entry.pair_id for entry in view.reveal.pairs}
    assert reveal_ids == {pair.pair_id for pair in view.pairs}
    for entry in view.reveal.pairs:
        assert set(entry.left.model_dump().keys()) == REVEAL_SIDE_KEYS
        assert entry.left.configuration_id != entry.right.configuration_id

    # Another member is still blind and sees no identity.
    other = build_pairwise_view(store, record.id, "other-member")
    assert other.state == "blind"
    assert other.reveal is None


def test_duplicate_vote_pair_not_found_and_invalid_winner(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session = _session_of(store, record)
    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")
    apply_vote(store, record.id, request, "xz", rng=random.Random(0))

    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "already_voted"
    assert excinfo.value.kind == "conflict"

    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(
            store,
            record.id,
            PairwiseVoteRequest(pair_id="pair-0000000000000000", winner="left", comment="", evaluator="xz"),
            "xz",
            rng=random.Random(0),
        )
    assert excinfo.value.reason == "pair_not_found"
    assert excinfo.value.kind == "not_found"

    with pytest.raises(ValidationError):
        PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="up", comment="", evaluator="xz")


def test_member_identity_is_required(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    with pytest.raises(PairwiseError) as excinfo:
        build_pairwise_view(store, record.id, "")
    assert excinfo.value.reason == "member_required"
    with pytest.raises(PairwiseError) as excinfo:
        build_pairwise_view(store, record.id, "bad name!")
    assert excinfo.value.reason == "member_required"


# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------


def test_vote_comment_secrets_are_redacted(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_REVIEW", "super-secret-value")
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session = _session_of(store, record)
    apply_vote(
        store,
        record.id,
        PairwiseVoteRequest(
            pair_id=session.pairs[0].pair_id, winner="left", comment="leaking super-secret-value", evaluator="xz"
        ),
        "xz",
        rng=random.Random(0),
    )
    updated = store.read_run(record.id)
    for evaluation in _pairwise_evaluations(updated):
        assert "super-secret-value" not in evaluation.comment
        assert "[REDACTED:MICRO_EVAL_SECRET_REVIEW]" in evaluation.comment


def test_swapped_symlink_artifact_shows_placeholder(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    run_dir = tmp_path / ".micro-eval" / "runs" / record.id
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("outside confidential content")
    target = next(
        path
        for path in run_dir.glob("cells/*/output.txt")
    )
    target.unlink()
    target.symlink_to(outside)
    view = build_pairwise_view(store, record.id, "xz")
    texts = [side.text for pair in view.pairs for side in (pair.left, pair.right)]
    assert any(text == "Artifact not available for blind display." for text in texts)
    payload = json.dumps(view.model_dump(mode="json"))
    assert "outside confidential content" not in payload


def test_hardlinked_artifact_is_refused(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    run_dir = tmp_path / ".micro-eval" / "runs" / record.id
    target = next(iter(run_dir.glob("cells/*/output.txt")))
    link = target.with_name("hardlink-copy.txt")
    os.link(target, link)
    try:
        # The hard link raises that file's st_nlink to 2, so the nlink == 1
        # guard refuses the linked side; the untouched side still shows text.
        view = build_pairwise_view(store, record.id, "xz")
        texts = [side.text for pair in view.pairs for side in (pair.left, pair.right)]
        assert sum(text == "Artifact not available for blind display." for text in texts) == 1
        assert any(text and text != "Artifact not available for blind display." for text in texts)
    finally:
        link.unlink(missing_ok=True)


def test_oversized_output_is_truncated(tmp_path: Path) -> None:
    config = _make_config(repetitions=1)
    config.configurations[0].agent.command = [
        sys.executable,
        "-c",
        "print('x' * 200000)",
    ]
    store, record = _execute(tmp_path, config)
    view = build_pairwise_view(store, record.id, "xz")
    side = next(
        side
        for pair in view.pairs
        for side in (pair.left, pair.right)
        if side.original_bytes >= 200000
    )
    assert side.truncated is True
    assert len(side.text.encode("utf-8")) <= 64 * 1024


def test_missing_cost_renders_none_and_real_cost_shows(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    view = build_pairwise_view(store, record.id, "xz")
    for pair in view.pairs:
        for side in (pair.left, pair.right):
            assert side.cost is None  # process trace has no amount => "Cost unavailable"

    # Attach a real cost to one trace and verify it surfaces.
    run_path = tmp_path / ".micro-eval" / "runs" / record.id / "run.json"
    data = json.loads(run_path.read_text())
    cell_id = data["results"][0]["cell_id"]
    for trace in data["traces"]:
        if trace["trace_id"] == cell_id:
            trace["cost"] = {"schema_version": "1.0", "amount": 0.0123, "currency": "USD", "source": "langfuse"}
    run_path.write_text(json.dumps(data))
    view = build_pairwise_view(store, record.id, "xz")
    costs = [
        side.cost
        for pair in view.pairs
        for side in (pair.left, pair.right)
        if side.cost is not None
    ]
    assert costs and costs[0].amount == 0.0123
    assert costs[0].source == "langfuse"


def test_multibyte_payload_precheck_matches_actual_output(tmp_path: Path, monkeypatch) -> None:
    """Round-6 finding 1: multibyte output must not trip response_too_large.

    The precheck previously measured json.dumps (which escapes every
    multibyte character into \\uXXXX) while the CLI emits model_dump_json
    (transparent UTF-8), so an emoji-heavy view within the cap was rejected.
    The precheck now uses the emitted serialization, byte for byte.
    """
    from micro_eval.evaluation import pairwise as pairwise_module

    emoji = "\U0001f600"
    config = _make_config(repetitions=1)
    config.configurations[0].agent.command = [
        sys.executable,
        "-c",
        f"print('{emoji}' * 300)",
    ]
    config.configurations[1].agent.command = [
        sys.executable,
        "-c",
        f"print('{emoji}' * 200)",
    ]
    store, record = _execute(tmp_path, config)

    # Reference view built through the same path build_pairwise_view uses.
    session = _session_of(store, record)
    reference = build_view(store, store.read_run(record.id), session, "xz")
    emitted = len(reference.model_dump_json(indent=2).encode("utf-8"))
    escaped = len(json.dumps(reference.model_dump(mode="json")))
    # The old measurement over-counts this multibyte payload...
    assert escaped > emitted * 2

    # ...so a cap placed between the two (old code: 422; real payload fits)
    # must let the view through now.
    monkeypatch.setattr(pairwise_module, "PAIRWISE_RESPONSE_CAP_BYTES", emitted)
    view = build_pairwise_view(store, record.id, "xz")
    assert view.total_pairs == 1
    texts = [side.text for pair in view.pairs for side in (pair.left, pair.right)]
    assert any(emoji in text for text in texts)

    # A payload that genuinely exceeds the cap is still refused.
    monkeypatch.setattr(pairwise_module, "PAIRWISE_RESPONSE_CAP_BYTES", emitted - 1)
    with pytest.raises(PairwiseError) as excinfo:
        build_pairwise_view(store, record.id, "xz")
    assert excinfo.value.reason == "response_too_large"


def test_response_size_cap_rejects_oversized_payloads(tmp_path: Path, monkeypatch) -> None:
    from micro_eval.evaluation import pairwise as pairwise_module

    config = _make_config(repetitions=1)
    store, record = _execute(tmp_path, config)
    monkeypatch.setattr(pairwise_module, "PAIRWISE_RESPONSE_CAP_BYTES", 64)
    with pytest.raises(PairwiseError) as excinfo:
        build_pairwise_view(store, record.id, "xz")
    assert excinfo.value.reason == "response_too_large"


# ---------------------------------------------------------------------------
# Corrupted state
# ---------------------------------------------------------------------------


def _rewrite_run_json(tmp_path: Path, record, mutate) -> None:
    run_path = tmp_path / ".micro-eval" / "runs" / record.id / "run.json"
    data = json.loads(run_path.read_text())
    mutate(data)
    run_path.write_text(json.dumps(data))


def test_member_pair_vote_rejects_records_on_wrong_cells(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=3))
    session = _session_of(store, record)
    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")
    apply_vote(store, record.id, request, "xz", rng=random.Random(0))

    def swap_cells(data: dict) -> None:
        pairwise = [
            item for item in data["evaluations"] if "pairwise_vote" in (item.get("evaluator_meta") or {})
        ]
        # Relocate both records onto the cells of another pair: slots differ
        # and shared fields agree, but the records no longer cover this pair.
        pairwise[0]["cell_id"] = session.pairs[1].left_cell_id
        pairwise[1]["cell_id"] = session.pairs[1].right_cell_id

    _rewrite_run_json(tmp_path, record, swap_cells)
    view = build_pairwise_view(store, record.id, "xz")
    assert view.pairs[0].voted is False
    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "vote_incomplete"


def test_missing_pair_id_records_refuse_revote(tmp_path: Path) -> None:
    """Round-3 review finding 2, reviewer's reproduction.

    Two persisted pairwise records for this member that both lost their
    pair_id used to fall through the pair_id filter and return
    voted=False / incomplete=False, letting a new POST overwrite the
    corruption. They must now be fail-closed.
    """
    from micro_eval.evaluation.pairwise import member_pair_vote

    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session = _session_of(store, record)
    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")
    apply_vote(store, record.id, request, "xz", rng=random.Random(0))

    def strip_pair_ids(data: dict) -> None:
        for item in data["evaluations"]:
            meta = item.get("evaluator_meta") or {}
            if "pairwise_vote" in meta:
                del meta["pairwise_vote"]["pair_id"]

    _rewrite_run_json(tmp_path, record, strip_pair_ids)

    reloaded = store.read_run(record.id)
    detected = member_pair_vote(reloaded, "xz", session.pairs[0])
    assert detected.voted is False
    assert detected.incomplete is True  # the pre-fix code returned False here

    view = build_pairwise_view(store, record.id, "xz")
    assert view.pairs[0].voted is False
    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "vote_incomplete"
    after = store.read_run(record.id)
    assert len(_pairwise_evaluations(after)) == 2  # nothing was overwritten


def test_member_pair_vote_requires_all_eight_meta_fields(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=3))
    session = _session_of(store, record)
    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")
    apply_vote(store, record.id, request, "xz", rng=random.Random(0))

    def drop_field(data: dict) -> None:
        for item in data["evaluations"]:
            meta = item.get("evaluator_meta") or {}
            if "pairwise_vote" in meta:
                del meta["pairwise_vote"]["same"]
                break

    _rewrite_run_json(tmp_path, record, drop_field)
    view = build_pairwise_view(store, record.id, "xz")
    assert view.pairs[0].voted is False
    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "vote_incomplete"


def test_session_file_symlink_is_refused_not_followed(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    _session_of(store, record)
    session_path = tmp_path / ".micro-eval" / "runs" / record.id / "blind-pairs.json"
    outside = tmp_path / "outside-session.json"
    outside.write_text(session_path.read_text())
    session_path.unlink()
    session_path.symlink_to(outside)
    with pytest.raises(PairwiseError) as excinfo:
        build_pairwise_view(store, record.id, "xz")
    assert excinfo.value.reason == "pairs_stale"


def test_session_file_hardlink_is_refused(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    _session_of(store, record)
    session_path = tmp_path / ".micro-eval" / "runs" / record.id / "blind-pairs.json"
    link = session_path.with_name("blind-pairs-link.json")
    os.link(session_path, link)
    try:
        with pytest.raises(PairwiseError) as excinfo:
            build_pairwise_view(store, record.id, "xz")
        assert excinfo.value.reason == "pairs_stale"
    finally:
        link.unlink(missing_ok=True)


def test_session_file_oversized_is_refused(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session_path = tmp_path / ".micro-eval" / "runs" / record.id / "blind-pairs.json"
    session_path.write_text("x" * (1024 * 1024 + 1))
    with pytest.raises(PairwiseError) as excinfo:
        build_pairwise_view(store, record.id, "xz")
    assert excinfo.value.reason == "pairs_stale"


def test_stale_session_is_refused(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=3))
    _session_of(store, record)
    path = tmp_path / ".micro-eval" / "runs" / record.id / "blind-pairs.json"
    data = json.loads(path.read_text())
    data["pairs"][1]["pair_id"] = data["pairs"][0]["pair_id"]  # duplicate id
    path.write_text(json.dumps(data))
    with pytest.raises(PairwiseError) as excinfo:
        build_pairwise_view(store, record.id, "xz")
    assert excinfo.value.reason == "pairs_stale"


def test_task_repetition_mismatch_in_session_is_refused(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=3))
    _session_of(store, record)
    path = tmp_path / ".micro-eval" / "runs" / record.id / "blind-pairs.json"
    data = json.loads(path.read_text())
    data["pairs"][0]["repetition"] = 9
    path.write_text(json.dumps(data))
    with pytest.raises(PairwiseError) as excinfo:
        build_pairwise_view(store, record.id, "xz")
    assert excinfo.value.reason == "pairs_stale"


def test_incomplete_vote_records_refuse_revote(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session = _session_of(store, record)
    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")
    apply_vote(store, record.id, request, "xz", rng=random.Random(0))

    run_path = tmp_path / ".micro-eval" / "runs" / record.id / "run.json"
    data = json.loads(run_path.read_text())
    pairwise_records = [
        item for item in data["evaluations"] if "pairwise_vote" in (item.get("evaluator_meta") or {})
    ]
    data["evaluations"].remove(pairwise_records[0])  # simulate a torn write
    run_path.write_text(json.dumps(data))

    view = build_pairwise_view(store, record.id, "xz")
    assert view.pairs[0].voted is False
    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "vote_incomplete"


# ---------------------------------------------------------------------------
# Concurrency and crash recovery
# ---------------------------------------------------------------------------


def _spawn_votes(project: Path, run_id: str, payloads: list[dict]) -> list[str]:
    script = project / "_vote_script.py"
    script.write_text(VOTE_SCRIPT)
    processes = []
    results = []
    try:
        for index, payload in enumerate(payloads):
            out = project / f"_vote_result_{index}.txt"
            processes.append(
                (
                    subprocess.Popen(
                        [sys.executable, str(script), run_id, json.dumps(payload), str(out)],
                        cwd=project,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    ),
                    out,
                )
            )
        for process, out in processes:
            process.wait(timeout=60)
            results.append(out.read_text() if out.exists() else "missing")
    finally:
        script.unlink(missing_ok=True)
        for _, out in processes:
            out.unlink(missing_ok=True)
    return results


ANNOTATION_SCRIPT = """
import sys
from pathlib import Path

from micro_eval.evaluation.human import build_human_evaluation
from micro_eval.store.run_store import RunStore

run_id = sys.argv[1]
cell_id = sys.argv[2]
out = Path(sys.argv[3])
try:
    evaluation, evidence = build_human_evaluation(
        cell_id=cell_id,
        pass_fail="pass",
        score=1.0,
        comment="plain annotation",
        evaluator="carol",
    )
    RunStore(Path.cwd()).append_evaluation(
        run_id=run_id, cell_id=cell_id, evaluation=evaluation, evidence=evidence
    )
    out.write_text("ok")
except Exception as exc:  # noqa: BLE001
    out.write_text(f"crash {type(exc).__name__}")
"""


def test_concurrent_annotation_and_pairwise_share_the_lock(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=3))
    session = _session_of(store, record)
    # Two pairwise votes plus one plain annotation on a cell no vote touches;
    # all three take the same cross-process project lock (plan 3.12.1).
    vote_one = {"pair_id": session.pairs[0].pair_id, "winner": "left", "comment": "", "evaluator": "alice"}
    vote_two = {"pair_id": session.pairs[1].pair_id, "winner": "same", "comment": "", "evaluator": "bob"}
    annotation_cell = session.pairs[2].left_cell_id

    vote_script = tmp_path / "_vote_script.py"
    vote_script.write_text(VOTE_SCRIPT)
    annotation_script = tmp_path / "_annotation_script.py"
    annotation_script.write_text(ANNOTATION_SCRIPT)
    processes = []
    results = []
    try:
        specs = [
            ([sys.executable, str(vote_script), record.id, json.dumps(vote_one), str(tmp_path / "_r0.txt")]),
            ([sys.executable, str(vote_script), record.id, json.dumps(vote_two), str(tmp_path / "_r1.txt")]),
            ([sys.executable, str(annotation_script), record.id, annotation_cell, str(tmp_path / "_r2.txt")]),
        ]
        for args in specs:
            processes.append(
                subprocess.Popen(args, cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            )
        for process in processes:
            process.wait(timeout=60)
        for index in range(len(specs)):
            out = tmp_path / f"_r{index}.txt"
            results.append(out.read_text() if out.exists() else "missing")
    finally:
        vote_script.unlink(missing_ok=True)
        annotation_script.unlink(missing_ok=True)
        for index in range(3):
            (tmp_path / f"_r{index}.txt").unlink(missing_ok=True)

    assert all(result.startswith("ok") for result in results), results

    updated = store.read_run(record.id)
    # No lost updates: both votes (2 records each) and the plain annotation
    # are all present in the canonical record.
    pairwise_by_pair: dict[str, int] = {}
    for evaluation in updated.evaluations:
        meta = (evaluation.evaluator_meta or {}).get("pairwise_vote")
        if isinstance(meta, dict):
            pairwise_by_pair[meta["pair_id"]] = pairwise_by_pair.get(meta["pair_id"], 0) + 1
    assert pairwise_by_pair.get(vote_one["pair_id"]) == 2
    assert pairwise_by_pair.get(vote_two["pair_id"]) == 2
    plain = [
        evaluation
        for evaluation in updated.evaluations
        if evaluation.evaluator == "carol"
        and evaluation.evaluation_id.startswith(annotation_cell)
        and not (evaluation.evaluator_meta or {}).get("pairwise_vote")
    ]
    assert len(plain) == 1
    # Projections agree with the canonical record for all three writers.
    run_dir = tmp_path / ".micro-eval" / "runs" / record.id
    projected = json.loads((run_dir / "cells" / annotation_cell / "evaluation.json").read_text())
    assert any(item["evaluator"] == "carol" for item in projected)
    assert updated.decision is not None


def test_concurrent_votes_from_separate_processes(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=3))
    session = _session_of(store, record)
    payloads = [
        {"pair_id": session.pairs[0].pair_id, "winner": "left", "comment": "", "evaluator": "alice"},
        {"pair_id": session.pairs[1].pair_id, "winner": "right", "comment": "", "evaluator": "alice"},
        {"pair_id": session.pairs[0].pair_id, "winner": "same", "comment": "", "evaluator": "alice"},
        {"pair_id": session.pairs[2].pair_id, "winner": "same", "comment": "", "evaluator": "bob"},
    ]
    results = _spawn_votes(tmp_path, record.id, payloads)
    assert all(result.startswith(("ok", "err")) for result in results), results
    # The duplicate vote on pair 0 must be refused exactly once.
    assert sorted(result.startswith("ok") for result in results).count(True) == 3
    assert any("already_voted" in result for result in results)

    updated = store.read_run(record.id)
    for pair in session.pairs:
        matches = [
            evaluation
            for evaluation in updated.evaluations
            if (evaluation.evaluator_meta or {}).get("pairwise_vote", {}).get("pair_id") == pair.pair_id
        ]
        assert len(matches) == 2, f"pair {pair.pair_id} has {len(matches)} records"
    # alice has voted 2 of 3; bob has voted 1 of 3 — both still blind.
    assert build_pairwise_view(store, record.id, "alice").voted_pairs == 2
    assert build_pairwise_view(store, record.id, "bob").voted_pairs == 1


def test_crash_before_commit_leaves_no_half_vote(tmp_path: Path, monkeypatch) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session = _session_of(store, record)
    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")

    def boom(self, rec) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(RunStore, "write_run", boom)
    with pytest.raises(OSError):
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    monkeypatch.undo()
    reloaded = store.read_run(record.id)
    assert _pairwise_evaluations(reloaded) == []
    # The vote still succeeds after recovery.
    response = apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert response.voted_pairs == 1


def test_crash_after_commit_repairs_projections_idempotently(tmp_path: Path, monkeypatch) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=3))
    session = _session_of(store, record)
    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")

    def boom(self, rec, cell_ids) -> None:
        raise OSError("projection failure")

    monkeypatch.setattr(RunStore, "_rebuild_evaluation_projections", boom)
    with pytest.raises(OSError):
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    monkeypatch.undo()

    # The vote is committed in run.json (atomic boundary) even though the
    # projection rebuild crashed.
    committed = store.read_run(record.id)
    assert len(_pairwise_evaluations(committed)) == 2
    # Retrying does not duplicate the vote.
    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "already_voted"

    # A later annotation repairs the drifted projection.
    second = PairwiseVoteRequest(pair_id=session.pairs[1].pair_id, winner="same", comment="", evaluator="xz")
    apply_vote(store, record.id, second, "xz", rng=random.Random(0))
    run_dir = tmp_path / ".micro-eval" / "runs" / record.id
    for cell_id in (session.pairs[0].left_cell_id, session.pairs[0].right_cell_id):
        cell_evals = json.loads((run_dir / "cells" / cell_id / "evaluation.json").read_text())
        assert any("pairwise_vote" in (item.get("evaluator_meta") or {}) for item in cell_evals)
    final = store.read_run(record.id)
    assert final.decision is not None


def test_crash_between_projection_writes_repairs_result_json(tmp_path: Path, monkeypatch) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=3))
    session = _session_of(store, record)
    first = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")
    run_dir = tmp_path / ".micro-eval" / "runs" / record.id

    original = RunStore._atomic_write_text

    def fail_on_result_json(self, path: Path, content: str) -> None:
        if path.name == "result.json":
            raise OSError("projection failure between writes")
        return original(self, path, content)

    monkeypatch.setattr(RunStore, "_atomic_write_text", fail_on_result_json)
    with pytest.raises(OSError):
        apply_vote(store, record.id, first, "xz", rng=random.Random(0))
    monkeypatch.undo()

    # The vote is committed in run.json. The rebuild processed the
    # alphabetically-first voted cell: its evaluation.json landed, then the
    # result.json write raised, so that cell's result.json is stale and the
    # second voted cell got neither projection.
    committed = store.read_run(record.id)
    assert len(_pairwise_evaluations(committed)) == 2
    expected_pass_fail = {result.cell_id: result.pass_fail for result in committed.results}
    voted_cells = sorted((session.pairs[0].left_cell_id, session.pairs[0].right_cell_id))
    first_cell, second_cell = voted_cells[0], voted_cells[1]

    first_evals = json.loads((run_dir / "cells" / first_cell / "evaluation.json").read_text())
    assert any("pairwise_vote" in (item.get("evaluator_meta") or {}) for item in first_evals)
    stale = json.loads((run_dir / "cells" / first_cell / "result.json").read_text())
    assert stale["pass_fail"] != expected_pass_fail[first_cell]

    second_eval_path = run_dir / "cells" / second_cell / "evaluation.json"
    second_evals = (
        json.loads(second_eval_path.read_text()) if second_eval_path.exists() else []
    )
    assert not any(
        "pairwise_vote" in (item.get("evaluator_meta") or {}) for item in second_evals
    )

    # Retrying the same vote is refused; a later vote repairs both files.
    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, first, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "already_voted"
    apply_vote(
        store,
        record.id,
        PairwiseVoteRequest(pair_id=session.pairs[1].pair_id, winner="same", comment="", evaluator="xz"),
        "xz",
        rng=random.Random(0),
    )
    for cell_id in voted_cells:
        repaired_result = json.loads((run_dir / "cells" / cell_id / "result.json").read_text())
        assert repaired_result["pass_fail"] == expected_pass_fail[cell_id]
        repaired_evals = json.loads(
            (run_dir / "cells" / cell_id / "evaluation.json").read_text()
        )
        assert any(
            "pairwise_vote" in (item.get("evaluator_meta") or {}) for item in repaired_evals
        )


def test_same_vote_retry_repairs_stale_projections(tmp_path: Path, monkeypatch) -> None:
    """Round-3 review finding 3: the already_voted refusal must repair.

    The last vote committed run.json but its projection rebuild failed; a
    same-vote retry used to return already_voted before any rebuild, leaving
    evaluation.json/result.json/manifest stale until an unrelated annotation
    succeeded. The refusal path now performs the idempotent repair itself.
    """
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session = _session_of(store, record)
    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")
    run_dir = tmp_path / ".micro-eval" / "runs" / record.id

    original = RunStore._atomic_write_text

    def fail_on_result_json(self, path: Path, content: str) -> None:
        if path.name == "result.json":
            raise OSError("projection failure")
        return original(self, path, content)

    monkeypatch.setattr(RunStore, "_atomic_write_text", fail_on_result_json)
    with pytest.raises(OSError):
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    monkeypatch.undo()

    committed = store.read_run(record.id)
    assert len(_pairwise_evaluations(committed)) == 2
    expected_pass_fail = {result.cell_id: result.pass_fail for result in committed.results}

    # Same-vote retry: refused with already_voted, but the projection repair
    # happens inside the refused transaction.
    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "already_voted"

    for cell_id in (session.pairs[0].left_cell_id, session.pairs[0].right_cell_id):
        repaired_evals = json.loads((run_dir / "cells" / cell_id / "evaluation.json").read_text())
        assert any("pairwise_vote" in (item.get("evaluator_meta") or {}) for item in repaired_evals)
        repaired_result = json.loads((run_dir / "cells" / cell_id / "result.json").read_text())
        assert repaired_result["pass_fail"] == expected_pass_fail[cell_id]
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert any(
        item["kind"] == "annotation"
        and "pairwise" in (item.get("metadata") or {}).get("pairwise_pair_id", "")
        or (item.get("metadata") or {}).get("pairwise_pair_id")
        for item in manifest["evidence"]
    )


def test_projection_write_refuses_symlinked_cell_directory(tmp_path: Path) -> None:
    """Round-3 review finding 4: anchored writes must not follow parent links.

    A ``cells/<cell>`` directory swapped for a symlink to an outside
    directory must not receive evaluation.json/result.json writes.
    """
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session = _session_of(store, record)
    run_dir = tmp_path / ".micro-eval" / "runs" / record.id
    outside = tmp_path / "outside-cell-dir"
    outside.mkdir()
    target = run_dir / "cells" / session.pairs[0].left_cell_id.rsplit("::", 1)[0]  # placeholder, replaced below

    # Swap the actual left cell directory for a symlink.
    left_cell_dir = run_dir / "cells" / session.pairs[0].left_cell_id
    target.unlink(missing_ok=True)
    left_cell_dir.rename(target)
    left_cell_dir.symlink_to(outside)

    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")
    with pytest.raises(OSError):
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))

    # The vote is committed in run.json but nothing was written through the
    # symlink into the outside directory.
    committed = store.read_run(record.id)
    assert len(_pairwise_evaluations(committed)) == 2
    assert list(outside.iterdir()) == []
    # The renamed real directory is untouched by this transaction.
    assert (target / "result.json").exists()


def test_cost_contract_alignment_degrades_instead_of_502(tmp_path: Path) -> None:
    """Round-3 review finding 6: over-long trace source must not fail the view.

    The Python side and the zod mirror now share limits; a trace outside them
    renders as "Cost unavailable" instead of making the whole GET 502.
    """
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    run_path = tmp_path / ".micro-eval" / "runs" / record.id / "run.json"
    data = json.loads(run_path.read_text())
    cell_id = data["results"][0]["cell_id"]
    other_cell = data["results"][1]["cell_id"]
    for trace in data["traces"]:
        if trace["trace_id"] == cell_id:
            trace["cost"] = {
                "schema_version": "1.0",
                "amount": 0.0123,
                "currency": "USD",
                "source": "s" * 121,  # one char over the shared limit
            }
        if trace["trace_id"] == other_cell:
            trace["cost"] = {
                "schema_version": "1.0",
                "amount": 0.5,
                "currency": "EUR",
                "source": "langfuse",
            }
    run_path.write_text(json.dumps(data))

    view = build_pairwise_view(store, record.id, "xz")
    costs = [pair.left.cost for pair in view.pairs] + [pair.right.cost for pair in view.pairs]
    assert None in costs  # the 121-char source degrades to Cost unavailable
    kept = [cost for cost in costs if cost is not None]
    assert kept and kept[0].currency == "EUR"


def test_session_unknown_version_and_extra_fields_are_stale(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    _session_of(store, record)
    path = tmp_path / ".micro-eval" / "runs" / record.id / "blind-pairs.json"

    data = json.loads(path.read_text())
    data["schema_version"] = "2.0"
    path.write_text(json.dumps(data))
    with pytest.raises(PairwiseError) as excinfo:
        build_pairwise_view(store, record.id, "xz")
    assert excinfo.value.reason == "pairs_stale"

    data = json.loads(path.read_text())
    data["schema_version"] = "1.0"
    data["extra_field"] = "tampered"
    path.write_text(json.dumps(data))
    with pytest.raises(PairwiseError) as excinfo:
        build_pairwise_view(store, record.id, "xz")
    assert excinfo.value.reason == "pairs_stale"


def test_decision_projection_repaired_by_same_vote_retry(tmp_path: Path, monkeypatch) -> None:
    """Round-4 finding 1: crash between run.json and decision.json.

    The vote commits in run.json, then decision.json fails to write. A
    same-vote retry returns already_voted but must also rewrite the decision
    projection from the committed record.
    """
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session = _session_of(store, record)
    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")
    decision_path = tmp_path / ".micro-eval" / "runs" / record.id / "decision.json"

    original = RunStore._atomic_write_text

    def fail_on_decision_json(self, path: Path, content: str) -> None:
        if path.name == "decision.json":
            raise OSError("decision projection failure")
        return original(self, path, content)

    monkeypatch.setattr(RunStore, "_atomic_write_text", fail_on_decision_json)
    with pytest.raises(OSError):
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    monkeypatch.undo()

    committed = store.read_run(record.id)
    assert committed.decision is not None
    expected_verdict = committed.decision.verdict

    # The sibling decision.json is missing or stale; the retry must repair it
    # even though it refuses with already_voted.
    if decision_path.exists():
        stale = json.loads(decision_path.read_text())
        stale["verdict"] = "not_comparable"
        decision_path.write_text(json.dumps(stale))
    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "already_voted"
    repaired = json.loads(decision_path.read_text())
    assert repaired["verdict"] == expected_verdict


def test_non_finite_amount_degrades_and_emoji_source_survives(tmp_path: Path) -> None:
    """Round-4 finding 2: inf amounts and code-point length parity.

    +inf must degrade to "Cost unavailable" (it would serialize into a value
    the zod mirror rejects, failing the whole view); a 61-code-point emoji
    source is within the shared 120-code-point limit on both sides.
    """
    import math

    store, record = _execute(tmp_path, _make_config(repetitions=1))
    run_path = tmp_path / ".micro-eval" / "runs" / record.id / "run.json"
    data = json.loads(run_path.read_text())
    cells = [item["cell_id"] for item in data["results"]]
    for trace in data["traces"]:
        if trace["trace_id"] == cells[0]:
            trace["cost"] = {
                "schema_version": "1.0",
                "amount": math.inf,
                "currency": "USD",
                "source": "langfuse",
            }
        if trace["trace_id"] == cells[1]:
            trace["cost"] = {
                "schema_version": "1.0",
                "amount": 0.5,
                "currency": "USD",
                "source": "\U0001f600" * 61,  # 61 code points, 122 UTF-16 units
            }
    run_path.write_text(json.dumps(data))

    view = build_pairwise_view(store, record.id, "xz")
    all_costs = [pair.left.cost for pair in view.pairs] + [pair.right.cost for pair in view.pairs]
    assert None in all_costs  # the +inf side degrades instead of 502-ing
    kept = [cost for cost in all_costs if cost is not None]
    assert kept and kept[0].source == "\U0001f600" * 61


def test_manifest_swapped_for_symlink_fails_closed(tmp_path: Path) -> None:
    """Round-4 finding 3: a symlinked manifest must not cross-contaminate runs."""
    from micro_eval.store.run_store import RunStoreError

    victim = tmp_path / "victim-project"
    other = tmp_path / "other-project"
    victim.mkdir()
    other.mkdir()
    store_v, record_v = _execute(victim, _make_config(repetitions=1))
    store_o, record_o = _execute(other, _make_config(repetitions=1))

    victim_manifest = victim / ".micro-eval" / "runs" / record_v.id / "manifest.json"
    other_manifest = other / ".micro-eval" / "runs" / record_o.id / "manifest.json"
    before = other_manifest.read_text()
    backup = victim_manifest.read_text()
    victim_manifest.unlink()
    victim_manifest.symlink_to(other_manifest)

    session = _session_of(store_v, record_v)
    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")
    with pytest.raises((RunStoreError, OSError)):
        apply_vote(store_v, record_v.id, request, "xz", rng=random.Random(0))

    # The other run's manifest was never read into the victim, and the victim
    # manifest entry is still the symlink (nothing merged through it).
    assert other_manifest.read_text() == before
    assert victim_manifest.is_symlink()
    # Restore for cleanup clarity.
    victim_manifest.unlink()
    victim_manifest.write_text(backup)


def test_run_directory_symlink_cannot_alias_another_run(tmp_path: Path) -> None:
    """Round-4 finding 4: read-side probe and vote under a swapped run id.

    A run directory replaced by a symlink to another run inside the project
    must be neither readable (view) nor writable (vote) under the swapped
    id, and the target run must stay untouched.
    """
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    runs_dir = tmp_path / ".micro-eval" / "runs"
    alias_id = "run-symlink-alias"
    (runs_dir / alias_id).symlink_to(runs_dir / record.id)

    target_run_json = (runs_dir / record.id / "run.json").read_text()
    target_session_before = (runs_dir / record.id / "blind-pairs.json").exists()

    # Read probe: the alias id cannot read the target's record anymore.
    with pytest.raises(PairwiseError) as excinfo:
        build_pairwise_view(store, alias_id, "xz")
    assert excinfo.value.reason == "run_not_found"

    # Vote under the alias id is refused and the target is untouched.
    with pytest.raises(PairwiseError):
        apply_vote(
            store,
            alias_id,
            PairwiseVoteRequest(pair_id="pair-0000000000000000", winner="left", comment="", evaluator="xz"),
            "xz",
            rng=random.Random(0),
        )
    assert (runs_dir / record.id / "run.json").read_text() == target_run_json
    assert (runs_dir / record.id / "blind-pairs.json").exists() == target_session_before

    # The store still lists only the real run.
    listed = {run.id for run in store.list_runs()}
    assert record.id in listed
    assert alias_id not in listed


def test_session_missing_schema_version_is_stale(tmp_path: Path) -> None:
    """Round-4 finding 5: a persisted session without schema_version is stale."""
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    _session_of(store, record)
    path = tmp_path / ".micro-eval" / "runs" / record.id / "blind-pairs.json"
    data = json.loads(path.read_text())
    del data["schema_version"]
    path.write_text(json.dumps(data))
    with pytest.raises(PairwiseError) as excinfo:
        build_pairwise_view(store, record.id, "xz")
    assert excinfo.value.reason == "pairs_stale"


def test_vote_meta_version_must_be_current(tmp_path: Path) -> None:
    """Round-4 finding 5: two records agreeing on "2.0" are still incomplete."""
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session = _session_of(store, record)
    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")
    apply_vote(store, record.id, request, "xz", rng=random.Random(0))

    def bump_version(data: dict) -> None:
        for item in data["evaluations"]:
            meta = item.get("evaluator_meta") or {}
            if "pairwise_vote" in meta:
                meta["pairwise_vote"]["schema_version"] = "2.0"

    _rewrite_run_json(tmp_path, record, bump_version)
    view = build_pairwise_view(store, record.id, "xz")
    assert view.pairs[0].voted is False
    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "vote_incomplete"


def test_retargeted_pair_id_records_refuse_revote(tmp_path: Path) -> None:
    """Round-4 finding 6: records retargeted onto another pair's id.

    Both records of a vote on P are repointed at Q. P must not become a
    clean unvoted pair (allowing a masking re-vote): the corrupt group for Q
    poisons the member's vote state.
    """
    store, record = _execute(tmp_path, _make_config(repetitions=3))
    session = _session_of(store, record)
    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")
    apply_vote(store, record.id, request, "xz", rng=random.Random(0))

    def retarget(data: dict) -> None:
        for item in data["evaluations"]:
            meta = item.get("evaluator_meta") or {}
            if "pairwise_vote" in meta:
                meta["pairwise_vote"]["pair_id"] = session.pairs[1].pair_id

    _rewrite_run_json(tmp_path, record, retarget)
    view = build_pairwise_view(store, record.id, "xz")
    assert view.pairs[0].voted is False
    assert view.pairs[1].voted is False
    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "vote_incomplete"
    after = store.read_run(record.id)
    assert len(_pairwise_evaluations(after)) == 2  # no masking re-vote


def test_run_directory_copy_cannot_impersonate_another_run(tmp_path: Path) -> None:
    """Round-5 finding 1: a plain directory copy of run B renamed to A.

    No symlink is involved; the embedded record id is B's. Reading A must be
    refused (no session built from B), voting under A must not write to B.
    """
    import shutil

    store, record = _execute(tmp_path, _make_config(repetitions=1))
    runs_dir = tmp_path / ".micro-eval" / "runs"
    alias_id = "run-directory-copy"
    shutil.copytree(runs_dir / record.id, runs_dir / alias_id)

    target_run_json = (runs_dir / record.id / "run.json").read_text()
    with pytest.raises(PairwiseError) as excinfo:
        build_pairwise_view(store, alias_id, "xz")
    assert excinfo.value.reason == "run_not_found"
    with pytest.raises(PairwiseError):
        apply_vote(
            store,
            alias_id,
            PairwiseVoteRequest(pair_id="pair-0000000000000000", winner="left", comment="", evaluator="xz"),
            "xz",
            rng=random.Random(0),
        )
    assert (runs_dir / record.id / "run.json").read_text() == target_run_json
    # The copy is not listed as if it were its own run either.
    assert alias_id not in {run.id for run in store.list_runs()}


def test_non_dict_pairwise_vote_meta_is_incomplete(tmp_path: Path) -> None:
    """Round-5 finding 2: {"pairwise_vote": null} must not read as "no vote"."""
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session = _session_of(store, record)
    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")
    apply_vote(store, record.id, request, "xz", rng=random.Random(0))

    def null_out(data: dict) -> None:
        nulled = 0
        for item in data["evaluations"]:
            meta = item.get("evaluator_meta") or {}
            if "pairwise_vote" in meta:
                meta["pairwise_vote"] = None
                nulled += 1
        assert nulled == 2

    _rewrite_run_json(tmp_path, record, null_out)
    view = build_pairwise_view(store, record.id, "xz")
    assert view.pairs[0].voted is False
    assert view.pairs[0].blocked is True
    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "vote_incomplete"
    after = store.read_run(record.id)
    # The nulled records survive: no fresh pair of records was written over
    # the corruption.
    xz_records = [
        item
        for item in after.evaluations
        if item.evaluator == "xz" and item.evaluator_type == "human"
    ]
    assert len(xz_records) == 2
    assert all((item.evaluator_meta or {}).get("pairwise_vote") is None for item in xz_records)


def test_flipped_pass_fail_marks_vote_incomplete(tmp_path: Path) -> None:
    """Round-5 finding 3: verdicts contradicting the recorded winner."""
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session = _session_of(store, record)
    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")
    apply_vote(store, record.id, request, "xz", rng=random.Random(0))

    def flip_verdicts(data: dict) -> None:
        for item in data["evaluations"]:
            meta = item.get("evaluator_meta") or {}
            if "pairwise_vote" in meta:
                item["pass_fail"] = "fail" if item["pass_fail"] == "pass" else "pass"
                item["score"] = 0.0 if item["score"] == 1.0 else 1.0

    _rewrite_run_json(tmp_path, record, flip_verdicts)
    view = build_pairwise_view(store, record.id, "xz")
    assert view.pairs[0].voted is False
    assert view.pairs[0].blocked is True
    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "vote_incomplete"


def test_projection_desync_detects_corrupt_content_and_shapes(tmp_path: Path) -> None:
    """Round-5 finding 4: same-id wrong content, duplicates and `{}` shapes.

    The repair must recognize all of them and — crucially — must not crash
    on the non-list JSON shape, so a same-vote retry can still repair the
    projections and decision.json.
    """
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session = _session_of(store, record)
    request = PairwiseVoteRequest(pair_id=session.pairs[0].pair_id, winner="left", comment="", evaluator="xz")
    apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    run_dir = tmp_path / ".micro-eval" / "runs" / record.id
    committed = store.read_run(record.id)
    expected_payload = [
        item.model_dump(mode="json")
        for item in committed.evaluations
        if item.cell_id == session.pairs[0].left_cell_id
    ]

    cell_seg = session.pairs[0].left_cell_id
    eval_path = run_dir / "cells" / cell_seg / "evaluation.json"

    # Shape 1: a bare {} (valid JSON, not a list) must be repaired, not crash.
    eval_path.write_text("{}")
    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "already_voted"
    assert json.loads(eval_path.read_text()) == expected_payload

    # Shape 2: same ids, wrong content (comment tampered).
    tampered = json.loads(json.dumps(expected_payload))
    tampered[0]["comment"] = "tampered"
    eval_path.write_text(json.dumps(tampered))
    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "already_voted"
    assert json.loads(eval_path.read_text()) == expected_payload

    # Shape 3: duplicated records with identical ids.
    eval_path.write_text(json.dumps(expected_payload + expected_payload))
    with pytest.raises(PairwiseError) as excinfo:
        apply_vote(store, record.id, request, "xz", rng=random.Random(0))
    assert excinfo.value.reason == "already_voted"
    assert json.loads(eval_path.read_text()) == expected_payload


def test_cost_scan_skips_invalid_traces(tmp_path: Path) -> None:
    """Round-5 finding 5: a later valid trace must not be shadowed."""
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    run_path = tmp_path / ".micro-eval" / "runs" / record.id / "run.json"
    data = json.loads(run_path.read_text())
    cell_id = data["results"][0]["cell_id"]
    empty = {
        "schema_version": "1.0",
        "trace_id": cell_id,
        "provider": "process",
        "external_url": None,
        "cost": {"schema_version": "1.0", "amount": None, "currency": "USD", "source": "unavailable"},
        "summary": None,
    }
    good = {
        "schema_version": "1.0",
        "trace_id": cell_id,
        "provider": "langfuse",
        "external_url": None,
        "cost": {"schema_version": "1.0", "amount": 0.25, "currency": "USD", "source": "langfuse"},
        "summary": None,
    }
    # Put the amount-less trace first for the cell.
    data["traces"] = [empty, *data["traces"], good]
    run_path.write_text(json.dumps(data))

    view = build_pairwise_view(store, record.id, "xz")
    costs = [
        side.cost
        for pair in view.pairs
        for side in (pair.left, pair.right)
        if side.cost is not None
    ]
    assert costs and costs[0].amount == 0.25
    assert costs[0].source == "langfuse"


def test_report_and_sqlite_prefer_embedded_decision(tmp_path: Path) -> None:
    from micro_eval.cli.report import _normalize_run_data
    from micro_eval.models.decision import DecisionReport, DecisionStatus
    from micro_eval.store.sqlite_store import SqliteStore

    store, record = _execute(tmp_path, _make_config(repetitions=1))
    _vote_for(store, record, "xz", winner_config=BETA_ID)
    run_dir = tmp_path / ".micro-eval" / "runs" / record.id
    run_file = run_dir / "run.json"

    # A stale sibling decision.json must not override the embedded decision.
    stale = DecisionReport(
        decision_report_id="stale",
        verdict=DecisionStatus.not_comparable,
        confidence="low",
        timestamp="20260612T000000Z",
    )
    (run_dir / "decision.json").write_text(stale.model_dump_json(indent=2))

    normalized = _normalize_run_data(json.loads(run_file.read_text()), run_file)
    assert normalized["decision"]["verdict"] != "not_comparable"

    sqlite = SqliteStore(tmp_path)
    try:
        sqlite.import_json_runs()
        verdicts = sqlite._conn.execute(  # noqa: SLF001 - white-box check of the import path
            "SELECT verdict FROM runs WHERE run_id = ?", (record.id,)
        ).fetchall()
    finally:
        sqlite.close()
    assert verdicts and verdicts[0][0] != "not_comparable"

    # Old runs without an embedded decision still fall back to the sibling.
    data = json.loads(run_file.read_text())
    data["decision"] = None
    run_file.write_text(json.dumps(data))
    fallback = _normalize_run_data(json.loads(run_file.read_text()), run_file)
    assert fallback["decision"]["verdict"] == "not_comparable"


def test_stale_decision_projection_does_not_override_embedded(tmp_path: Path) -> None:
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    _vote_for(store, record, "xz", winner_config=BETA_ID)
    updated = store.read_run(record.id)
    assert updated.decision is not None
    new_verdict = updated.decision.verdict

    decision_path = tmp_path / ".micro-eval" / "runs" / record.id / "decision.json"
    stale = json.loads(decision_path.read_text())
    stale["verdict"] = "not_comparable"
    decision_path.write_text(json.dumps(stale))

    reread = store.read_run(record.id)
    assert reread.decision.verdict == new_verdict
    assert new_verdict != "not_comparable"
    listed = [run for run in store.list_runs() if run.id == record.id]
    assert listed and listed[0].decision.verdict == new_verdict


# ---------------------------------------------------------------------------
# CLI contract
# ---------------------------------------------------------------------------


def test_cli_view_and_vote_roundtrip(tmp_path: Path, monkeypatch) -> None:
    from typer.testing import CliRunner

    monkeypatch.chdir(tmp_path)
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    session = _session_of(store, record)
    runner = CliRunner()

    result = runner.invoke(
        app,
        ["pairwise", "view", "--run-id", record.id],
        input=json.dumps({"evaluator": "xz"}),
    )
    assert result.exit_code == 0, result.output
    view = json.loads(result.output)
    assert view["state"] == "blind"
    assert view["total_pairs"] == 1

    vote = runner.invoke(
        app,
        ["pairwise", "vote", "--run-id", record.id],
        input=json.dumps(
            {
                "pair_id": session.pairs[0].pair_id,
                "winner": "same",
                "comment": "",
                "evaluator": "xz",
            }
        ),
    )
    assert vote.exit_code == 0, vote.output
    assert json.loads(vote.output)["state"] == "revealed"

    duplicate = runner.invoke(
        app,
        ["pairwise", "vote", "--run-id", record.id],
        input=json.dumps(
            {
                "pair_id": session.pairs[0].pair_id,
                "winner": "left",
                "comment": "",
                "evaluator": "xz",
            }
        ),
    )
    assert duplicate.exit_code == 1
    payload = json.loads(duplicate.output.strip().splitlines()[-1])
    assert payload["kind"] == "conflict"
    assert payload["reason"] == "already_voted"


def test_cli_requires_evaluator_member(tmp_path: Path, monkeypatch) -> None:
    from typer.testing import CliRunner

    monkeypatch.chdir(tmp_path)
    store, record = _execute(tmp_path, _make_config(repetitions=1))
    runner = CliRunner()
    result = runner.invoke(
        app,
        ["pairwise", "view", "--run-id", record.id],
        input=json.dumps({}),
    )
    assert result.exit_code == 1
    payload = json.loads(result.output.strip().splitlines()[-1])
    assert payload["kind"] == "validation"
    assert payload["reason"] == "member_required"


# ---------------------------------------------------------------------------
# Contract (R1): evaluator_meta relaxation
# ---------------------------------------------------------------------------


def test_evaluator_meta_accepts_one_level_nesting_and_roundtrips() -> None:
    meta = PairwiseVoteMeta(
        pair_id="pair-0123456789abcdef",
        winner_configuration_id="a",
        same=False,
        left_configuration_id="a",
        right_configuration_id="b",
        winner_slot="left",
        slot="right",
    )
    payload = {
        "evaluation_id": "e1",
        "cell_id": "c1",
        "evaluator_type": "human",
        "evaluator": "xz",
        "pass_fail": "pass",
        "evidence_refs": ["c1::evidence::x"],
        "evaluator_meta": {"pairwise_vote": meta.model_dump(mode="json")},
    }
    evaluation = EvaluationResult.model_validate(payload)
    roundtripped = EvaluationResult.model_validate_json(evaluation.model_dump_json())
    assert roundtripped.evaluator_meta["pairwise_vote"]["pair_id"] == "pair-0123456789abcdef"


def test_evaluator_meta_rejects_two_level_nesting() -> None:
    payload = {
        "evaluation_id": "e1",
        "cell_id": "c1",
        "evaluator": "xz",
        "pass_fail": None,
        "evaluator_meta": {"a": {"b": {"c": 1}}},
    }
    with pytest.raises(ValidationError):
        EvaluationResult.model_validate(payload)


def test_evaluator_meta_still_accepts_flat_scalars() -> None:
    payload = {
        "evaluation_id": "e1",
        "cell_id": "c1",
        "evaluator": "judge",
        "evaluator_meta": {"model": "gpt-4o-mini", "temperature": 0.0},
    }
    evaluation = EvaluationResult.model_validate(payload)
    assert evaluation.evaluator_meta == {"model": "gpt-4o-mini", "temperature": 0.0}


def test_golden_pairwise_evaluation_fixture_matches_python_model() -> None:
    golden = (
        Path(__file__).resolve().parent.parent
        / "contract"
        / "golden"
        / "evaluation-result-pairwise.json"
    )
    evaluation = EvaluationResult.model_validate_json(golden.read_text())
    vote = evaluation.evaluator_meta["pairwise_vote"]
    assert set(vote) == {
        "schema_version",
        "pair_id",
        "winner_configuration_id",
        "same",
        "left_configuration_id",
        "right_configuration_id",
        "winner_slot",
        "slot",
    }
