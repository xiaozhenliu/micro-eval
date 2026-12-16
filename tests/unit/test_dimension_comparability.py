"""GRO-1282: dimension digests and the per-dimension comparability rules."""

from __future__ import annotations

import pytest

from micro_eval.config.dimensions import compute_dimension_digests
from micro_eval.decision.comparability import (
    AA_CAVEAT,
    LEGACY_CAVEAT,
    assess_comparability,
    differing_dimensions,
)
from micro_eval.engine.adapter import Redactor
from micro_eval.models.configuration import (
    AgentSpec,
    ConfigurationSpec,
    EvaluationContract,
    SubjectSpec,
)
from micro_eval.models.environment import SameStartSnapshot, SubjectEvidence
from micro_eval.models.task import TaskSpec


def _digests(**overrides: str) -> dict[str, str]:
    base = {name: name[0] * 64 for name in ("harness", "model", "params", "subject", "environment")}
    base.update(overrides)
    return base


def _snapshot(base: dict[str, str], cand: dict[str, str]) -> SameStartSnapshot:
    return SameStartSnapshot(dimension_digests={"b": base, "c": cand})


def _assess(base, cand, tested=None):
    contract = EvaluationContract(tested_dimensions=tested or [])
    return assess_comparability(_snapshot(base, cand), contract, "b", "c")


def test_zero_one_and_many_differences() -> None:
    aa = _assess(_digests(), _digests())
    assert aa.comparability.status == "comparable"
    assert aa.comparability.differing_dimensions == []
    assert aa.caveats[0] == AA_CAVEAT

    one = _assess(_digests(), _digests(subject="x" * 64))
    assert one.comparability.status == "comparable"
    assert one.comparability.differing_dimensions == ["subject"]

    many = _assess(_digests(), _digests(subject="x" * 64, environment="y" * 64))
    assert many.comparability.status == "not_comparable"
    assert many.comparability.differing_dimensions == ["subject", "environment"]
    assert many.blocks


def test_declared_dimensions_restore_comparability() -> None:
    outcome = _assess(
        _digests(), _digests(subject="x" * 64, environment="y" * 64), ["subject", "environment"]
    )
    assert outcome.comparability.status == "comparable"
    assert outcome.comparability.tested_dimensions == ["subject", "environment"]
    assert "intentional multi-dimension comparison" in outcome.caveats[0]

    partial = _assess(_digests(), _digests(subject="x" * 64, environment="y" * 64), ["subject"])
    assert partial.comparability.status == "not_comparable"


def test_declared_but_unchanged_dimension_gets_a_caveat() -> None:
    outcome = _assess(_digests(), _digests(subject="x" * 64), ["subject", "params"])
    assert outcome.comparability.status == "comparable"
    assert "declared tested dimension did not differ: params" in outcome.caveats


def test_harness_difference_folds_model_and_params_into_agent() -> None:
    left = _digests()
    right = _digests(harness="c" * 64, model="a" * 64, params="b" * 64)
    assert differing_dimensions(left, right) == ["agent"]
    # Model / params differences are invisible while the harness differs.
    assert _assess(left, right).comparability.status == "comparable"

    with_subject = _digests(harness="c" * 64, subject="x" * 64)
    assert differing_dimensions(left, with_subject) == ["agent", "subject"]
    for declared in (["harness", "subject"], ["agent", "subject"]):
        assert _assess(left, with_subject, declared).comparability.status == "comparable"
    # model / params do not cover the folded agent dimension.
    blocked = _assess(left, with_subject, ["model", "params", "subject"])
    assert blocked.comparability.status == "not_comparable"
    assert any("folded into agent: model" in c for c in blocked.caveats)


def test_same_harness_model_and_params_are_separate_dimensions() -> None:
    right = _digests(model="a" * 64, params="b" * 64)
    assert differing_dimensions(_digests(), right) == ["model", "params"]
    assert _assess(_digests(), right).comparability.status == "not_comparable"
    assert _assess(_digests(), right, ["model", "params"]).comparability.status == "comparable"
    # ``agent`` stands for harness x model x params when the harness is equal.
    assert _assess(_digests(), right, ["agent"]).comparability.status == "comparable"


def test_missing_digests_mean_legacy_and_unknown_column_means_no_judgement() -> None:
    legacy = assess_comparability(SameStartSnapshot(), None, "b", "c")
    assert legacy.comparability.status == "legacy"
    assert legacy.caveats == [LEGACY_CAVEAT]
    assert assess_comparability(None, None, "b", "c").comparability.status == "legacy"
    partial = SameStartSnapshot(dimension_digests={"b": _digests()})
    assert assess_comparability(partial, None, "b", "c") is None


def test_tested_dimensions_validation_rejects_unknown_names() -> None:
    with pytest.raises(ValueError):
        EvaluationContract(tested_dimensions=["colour"])
    assert EvaluationContract(tested_dimensions=["subject", "subject"]).tested_dimensions == ["subject"]


# ---------------------------------------------------------------------------
# Plan-time digests
# ---------------------------------------------------------------------------


def _config(config_id: str, *, env: dict[str, str] | None = None, subject: SubjectSpec | None = None,
            command: list[str] | None = None, parameters: dict | None = None) -> ConfigurationSpec:
    return ConfigurationSpec(
        id=config_id, name=config_id,
        agent=AgentSpec(name="a", command=command or ["cat"], env=env or {}),
        subject=subject, parameters=parameters or {},
    )


def _task() -> TaskSpec:
    return TaskSpec(id="t", name="t", input_payload="x")


def _evidence(digest: str, *, root: str = "project", path: str = "skills/x") -> SubjectEvidence:
    return SubjectEvidence(kind="skill", root_alias=root, relative_path=path, name="x",
                           digest=digest, file_count=1, total_bytes=1)


def test_digest_shape_and_subject_content_only() -> None:
    redactor = Redactor({})
    digests = compute_dimension_digests(
        [_config("a"), _config("b"), _config("c")],
        tasks=[_task()],
        subjects={
            "a": _evidence("1" * 64, root="project", path="skills/x"),
            "b": _evidence("1" * 64, root="claude-user", path="elsewhere/y"),
            "c": None,
        },
        redactor=redactor,
    )
    for column in digests.values():
        assert set(column) == {"harness", "model", "params", "subject", "environment"}
        assert all(len(v) == 64 and v == v.lower() and int(v, 16) >= 0 for v in column.values())
    # Same content from another root / path is the same subject.
    assert digests["a"]["subject"] == digests["b"]["subject"]
    assert digests["a"]["subject"] != digests["c"]["subject"]
    # Everything else is equal, including the fixed empty model / params.
    assert digests["a"]["harness"] == digests["c"]["harness"]
    assert digests["a"]["model"] == digests["c"]["model"]
    assert digests["a"]["environment"] == digests["c"]["environment"]


def test_harness_digest_covers_argv_env_and_parameters_but_not_names() -> None:
    redactor = Redactor({})
    def harness(**kwargs) -> str:
        config = _config("a", **kwargs)
        return compute_dimension_digests([config], tasks=[_task()], subjects={}, redactor=redactor)["a"]["harness"]

    base = harness()
    assert harness(command=["cat", "-n"]) != base
    assert harness(env={"K": "v"}) != base
    assert harness(parameters={"temperature": 1}) != base
    renamed = _config("other")
    assert (
        compute_dimension_digests([renamed], tasks=[_task()], subjects={}, redactor=redactor)["other"]["harness"]
        == base
    )


def test_secret_values_never_reach_the_digest_input() -> None:
    redactor = Redactor({"MICRO_EVAL_SECRET_HOST": "host-secret-value"})

    def harness(env: dict[str, str]) -> str:
        return compute_dimension_digests(
            [_config("a", env=env)], tasks=[_task()], subjects={}, redactor=redactor
        )["a"]["harness"]

    # A declared inline secret and a host secret value pasted into another key
    # both digest as a fixed marker, so rotating the value changes nothing and
    # the digest is no brute-force oracle for the secret.
    assert harness({"MICRO_EVAL_SECRET_X": "one"}) == harness({"MICRO_EVAL_SECRET_X": "two"})
    leaked = harness({"PLAIN": "host-secret-value"})
    assert leaked != harness({"PLAIN": "ordinary"})
    assert leaked == harness({"PLAIN": "xx host-secret-value yy"})
