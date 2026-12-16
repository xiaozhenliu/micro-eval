"""GRO-1301: same-name host/agent secret redaction and skipped-judge reports."""

from __future__ import annotations

import asyncio
import contextlib
import io
import sys
from pathlib import Path

import pytest

from micro_eval.cli.report import _print_text_report, _render_html_report
from micro_eval.config.planner import build_run_plan
from micro_eval.engine.adapter import AgentAdapter, Redactor
from micro_eval.engine.kernel import ExecutionKernel
from micro_eval.engine.subjects import build_subject_redactor
from micro_eval.models.configuration import (
    AgentSpec,
    ConfigurationSpec,
    Guardrails,
    JudgeConfig,
    ProjectConfigV2,
)
from micro_eval.models.task import TaskSpec

HOST = "host-secret-review-9876"
AGENT = "agent-secret-other"
KEY = "MICRO_EVAL_SECRET_JUDGE_KEY"


def test_register_keeps_both_values_for_same_name() -> None:
    redactor = Redactor({KEY: HOST})
    redactor.register(KEY, AGENT)
    redactor.register(KEY, AGENT)
    assert set(redactor.values.values()) == {HOST, AGENT}
    assert HOST not in redactor.redact(f"{HOST} {AGENT}")
    assert AGENT not in redactor.redact(f"{HOST} {AGENT}")


def test_collision_placeholder_does_not_carry_short_agent_value() -> None:
    # A value such as "#2" must not survive inside the placeholder of a
    # collision-suffixed key (GRO-1301 review round 1).
    redactor = Redactor({KEY: HOST})
    redactor.register(KEY, "#2")
    out = redactor.redact(f"host={HOST} agent=#2")
    assert "#2" not in out
    assert HOST not in out
    assert out == f"host=[REDACTED:{KEY}] agent=[REDACTED:{KEY}]"


def _agent() -> AgentSpec:
    return AgentSpec(name="a", command=[sys.executable, "-c", "print('ok')"], env={KEY: AGENT})


def test_adapter_and_subject_redactors_cover_host_and_agent_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY, HOST)
    agent = _agent()
    _, adapter_redactor = AgentAdapter().build_env(agent, Path("/o"), Path("/o/f"), "t")
    subject_redactor = build_subject_redactor([ConfigurationSpec(id="a", name="A", agent=agent)])
    for redactor in (adapter_redactor, subject_redactor):
        assert {HOST, AGENT} <= set(redactor.values.values())


def test_kernel_skipped_judge_redacts_both_values_and_reports_show_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY, HOST)
    monkeypatch.delenv("MICRO_EVAL_SECRET_REVIEW_MISSING", raising=False)
    task = TaskSpec(
        id="t", name="T", input_payload="",
        expectations=[{"type": "contains", "value": "ok", "stream": "stdout"}],
    )
    judge = JudgeConfig(
        enabled=True, model=f"model-{HOST}-{AGENT}",
        required_secrets=["MICRO_EVAL_SECRET_REVIEW_MISSING"],
    )
    config = ProjectConfigV2(
        project_name="review",
        configurations=[ConfigurationSpec(id="a", name="A", agent=_agent())],
        judge=judge,
        guardrails=Guardrails(max_concurrency=1),
    )
    config.config_hash = "review-secret-hash"
    plan = build_run_plan(config, [task], project_root=tmp_path)
    record = asyncio.run(ExecutionKernel(tmp_path).run(plan))

    evidence, = [e for e in record.evidence if e.kind == "judge_rationale"]
    assert evidence.status == "skipped"
    run_dir = tmp_path / ".micro-eval" / "runs" / record.id
    for path in run_dir.rglob("*"):
        if path.is_file():
            text = path.read_text(errors="ignore")
            assert HOST not in text and AGENT not in text, path.name

    data = record.model_dump(mode="json")
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        _print_text_report(data)
    for rendered in (_render_html_report(data), captured.getvalue()):
        assert "LLM judge skipped" in rendered
        assert "missing_secret" in rendered
        assert HOST not in rendered and AGENT not in rendered
