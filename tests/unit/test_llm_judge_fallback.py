"""Deterministic coverage for the optional DeepEval judge fallback paths (GRO-294).

No network, no real credentials, and deepeval is never installed: import
failures and fake modules are simulated through ``sys.modules``.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import types
from pathlib import Path

import pytest

import micro_eval.engine.kernel as kernel_module
from micro_eval.config.planner import build_run_plan
from micro_eval.engine.adapter import Redactor
from micro_eval.engine.kernel import ExecutionKernel
from micro_eval.evaluation import llm_judge
from micro_eval.evaluation.llm_judge import (
    DeepEvalJudgeClient,
    evaluate_cell_with_judge,
    resolve_judge,
    resolve_judge_client,
)
from micro_eval.models.configuration import (
    AgentSpec,
    ConfigurationSpec,
    Guardrails,
    JudgeConfig,
    ProjectConfigV2,
)
from micro_eval.models.evaluation import EvaluationResult
from micro_eval.models.run import AdapterResult, CellStatus, RunCell
from micro_eval.models.task import TaskSpec

SECRET = "sk-judge-secret-value-9876"


def _install_fake_deepeval(monkeypatch: pytest.MonkeyPatch) -> None:
    """Register minimal fake deepeval modules so the client can be constructed."""
    for name in ("deepeval", "deepeval.metrics", "deepeval.test_case"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))


def _block_deepeval_import(monkeypatch: pytest.MonkeyPatch) -> None:
    # A None entry in sys.modules makes `import x` raise ImportError.
    for name in ("deepeval", "deepeval.metrics", "deepeval.test_case"):
        monkeypatch.setitem(sys.modules, name, None)


def _cell() -> RunCell:
    config = ConfigurationSpec(id="cfg", name="cfg", agent=AgentSpec(name="agent", command=["python", "-c", "print('ok')"]))
    return RunCell(
        cell_id="cell-fallback",
        task=TaskSpec(id="task", name="Task", input_payload="input", rubric="rubric"),
        configuration=config,
    )


def _validation(cell: RunCell) -> EvaluationResult:
    return EvaluationResult(evaluation_id="v", cell_id=cell.cell_id, pass_fail="pass", score=1.0, evidence_refs=["ev"])


class _RaisingJudge:
    name = "raising-judge"

    def judge(self, *, prompt, cell, result, config):  # noqa: ANN001
        raise RuntimeError(f"provider rejected key {SECRET}")


def test_deepeval_import_failure_resolves_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _block_deepeval_import(monkeypatch)
    assert resolve_judge_client(JudgeConfig(enabled=True, provider="deepeval")) is None


def test_deepeval_client_constructor_propagates_import_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fallback lives in resolve_judge_client, not in the client constructor."""
    _block_deepeval_import(monkeypatch)
    with pytest.raises(ImportError):
        DeepEvalJudgeClient()


def test_missing_required_secret_resolves_to_none_before_import(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MICRO_EVAL_SECRET_JUDGE_KEY", raising=False)
    _install_fake_deepeval(monkeypatch)
    constructed: list[int] = []
    monkeypatch.setattr(llm_judge, "DeepEvalJudgeClient", lambda: constructed.append(1))

    config = JudgeConfig(enabled=True, provider="deepeval", required_secrets=["MICRO_EVAL_SECRET_JUDGE_KEY"])

    assert resolve_judge_client(config) is None
    assert constructed == [], "client must not be constructed when a required secret is missing"


def test_present_secret_and_importable_deepeval_resolves_to_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_JUDGE_KEY", SECRET)
    _install_fake_deepeval(monkeypatch)
    config = JudgeConfig(enabled=True, provider="deepeval", required_secrets=["MICRO_EVAL_SECRET_JUDGE_KEY"])

    client = resolve_judge_client(config)

    assert isinstance(client, DeepEvalJudgeClient)


def test_disabled_judge_resolves_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_deepeval(monkeypatch)
    assert resolve_judge_client(JudgeConfig(enabled=False, provider="deepeval")) is None


def test_judge_exception_records_skipped_evidence_without_leaking_secret(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    cell = _cell()
    with caplog.at_level(logging.DEBUG):
        result = evaluate_cell_with_judge(
            cell=cell,
            adapter_result=AdapterResult(status=CellStatus.passed, stdout=f"agent printed {SECRET}"),
            validation=_validation(cell),
            validation_evidence=[],
            config=JudgeConfig(enabled=True, model="m"),
            redactor=Redactor({"MICRO_EVAL_SECRET_JUDGE_KEY": SECRET}),
            evidence_prefix="cell::evidence",
            client=_RaisingJudge(),
        )

    assert result is not None
    evaluation, evidence = result
    assert evaluation is None
    assert (evidence.kind, evidence.status, evidence.metadata["reason"]) == ("judge_rationale", "skipped", "judge_error")
    assert evidence.evidence_id == "cell::evidence::judge-rationale"
    assert SECRET not in evidence.model_dump_json()
    assert "provider rejected" not in evidence.model_dump_json()
    captured = capsys.readouterr()
    assert SECRET not in captured.out + captured.err + caplog.text


def test_judge_prompt_sent_to_client_is_redacted() -> None:
    seen: list[str] = []

    class _Capture:
        name = "capture"

        def judge(self, *, prompt, cell, result, config):  # noqa: ANN001
            seen.append(prompt)
            raise RuntimeError("boom")

    cell = _cell()
    evaluate_cell_with_judge(
        cell=cell,
        adapter_result=AdapterResult(status=CellStatus.passed, stdout=f"out {SECRET}", stderr=f"err {SECRET}"),
        validation=_validation(cell),
        validation_evidence=[],
        config=JudgeConfig(enabled=True),
        redactor=Redactor({"MICRO_EVAL_SECRET_JUDGE_KEY": SECRET}),
        evidence_prefix="p",
        client=_Capture(),
    )

    assert seen and SECRET not in seen[0]


def _run(tmp_path: Path, judge: JudgeConfig, *, config_hash: str = "judge-fallback-hash"):
    task = TaskSpec(
        id="t",
        name="T",
        input_payload="",
        expectations=[{"type": "contains", "value": "ok", "stream": "stdout"}],
        rubric="correctness",
    )
    config = ProjectConfigV2(
        project_name="judge-fallback",
        configurations=[
            ConfigurationSpec(id="a", name="A", agent=AgentSpec(name="a", command=[sys.executable, "-c", "print('ok')"])),
        ],
        guardrails=Guardrails(max_concurrency=1),
        judge=judge,
    )
    config.config_hash = config_hash
    plan = build_run_plan(config, [task], project_root=tmp_path)
    return asyncio.run(ExecutionKernel(tmp_path).run(plan))


def _assert_no_secret_on_disk(tmp_path: Path, record) -> None:  # noqa: ANN001
    run_dir = tmp_path / ".micro-eval" / "runs" / record.id
    for path in run_dir.rglob("*"):
        if path.is_file():
            assert SECRET not in path.read_text(errors="ignore"), path


def _judge_evidence(record):  # noqa: ANN001
    return [item for item in record.evidence if item.kind == "judge_rationale"]


def test_failing_judge_records_skipped_evidence_and_keeps_deterministic_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A raising judge leaves the deterministic result intact and records one
    skipped judge_rationale evidence with reason judge_error; no secret on disk."""
    monkeypatch.setenv("MICRO_EVAL_SECRET_JUDGE_KEY", SECRET)
    monkeypatch.setattr(kernel_module, "resolve_judge_client", lambda _config: _RaisingJudge())

    record = _run(tmp_path, JudgeConfig(enabled=True, model="m"))

    assert [r.pass_fail for r in record.results] == ["pass"]
    assert [e for e in record.evaluations if e.evaluator_type == "llm_judge"] == []
    (evidence,) = _judge_evidence(record)
    assert (evidence.status, evidence.metadata["reason"]) == ("skipped", "judge_error")
    assert evidence.evidence_id in record.results[0].evidence_refs
    _assert_no_secret_on_disk(tmp_path, record)


def test_resolve_judge_reasons(monkeypatch: pytest.MonkeyPatch) -> None:
    assert resolve_judge(JudgeConfig(enabled=False)) == (None, None)

    monkeypatch.delenv("MICRO_EVAL_SECRET_JUDGE_KEY", raising=False)
    _install_fake_deepeval(monkeypatch)
    _, why = resolve_judge(JudgeConfig(enabled=True, required_secrets=["MICRO_EVAL_SECRET_JUDGE_KEY"]))
    assert (why.reason, why.missing_secrets) == ("missing_secret", ("MICRO_EVAL_SECRET_JUDGE_KEY",))

    _, why = resolve_judge(JudgeConfig(enabled=True, provider="deepeval_conversational"))
    assert why.reason == "provider_unsupported"

    _block_deepeval_import(monkeypatch)
    _, why = resolve_judge(JudgeConfig(enabled=True))
    assert why.reason == "judge_unavailable"


def test_disabled_judge_writes_no_judge_evidence(tmp_path: Path) -> None:
    record = _run(tmp_path, JudgeConfig(enabled=False))
    assert _judge_evidence(record) == []


def test_unavailable_judge_records_one_skipped_evidence_per_cell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MICRO_EVAL_SECRET_JUDGE_KEY", raising=False)
    _install_fake_deepeval(monkeypatch)

    record = _run(tmp_path, JudgeConfig(enabled=True, required_secrets=["MICRO_EVAL_SECRET_JUDGE_KEY"]))

    assert [r.pass_fail for r in record.results] == ["pass"]
    (evidence,) = _judge_evidence(record)
    assert evidence.status == "skipped"
    assert evidence.metadata["reason"] == "missing_secret"
    assert evidence.metadata["missing_secrets"] == "MICRO_EVAL_SECRET_JUDGE_KEY"
    assert "MICRO_EVAL_SECRET_JUDGE_KEY" in evidence.summary

    for reason_case in ("judge_unavailable", "provider_unsupported"):
        if reason_case == "judge_unavailable":
            _block_deepeval_import(monkeypatch)
            cfg = JudgeConfig(enabled=True)
        else:
            cfg = JudgeConfig(enabled=True, provider="deepeval_conversational")
        rec = _run(tmp_path, cfg, config_hash=f"hash-{reason_case}")
        (item,) = _judge_evidence(rec)
        assert item.metadata["reason"] == reason_case
        assert [r.pass_fail for r in rec.results] == ["pass"]


def test_skipped_evidence_redacts_model_metadata() -> None:
    cell = _cell()
    result = evaluate_cell_with_judge(
        cell=cell,
        adapter_result=AdapterResult(status=CellStatus.passed),
        validation=_validation(cell),
        validation_evidence=[],
        config=JudgeConfig(enabled=True, model=f"model-{SECRET}"),
        redactor=Redactor({"MICRO_EVAL_SECRET_JUDGE_KEY": SECRET}),
        evidence_prefix="p",
        client=None,
    )
    assert result is not None
    assert SECRET not in result[1].model_dump_json()
