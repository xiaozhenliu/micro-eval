"""End-to-end judgment of file-scope expectations (GRO-1246)."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from micro_eval.config.planner import build_run_plan
from micro_eval.engine.kernel import ExecutionKernel
from micro_eval.models.configuration import AgentSpec, ConfigurationSpec, Guardrails, ProjectConfigV2
from micro_eval.models.task import TaskSpec, WorkspaceSpec, WorkspaceType

SECRET = "sk-ant-supersecretvalue123"

SETUP = [[sys.executable, "-c",
          "from pathlib import Path\n"
          "Path('tests').mkdir(); Path('tests/t.py').write_text('t'); Path('mod.py').write_text('m')"]]


def _run(tmp_path: Path, agent_code: str, expectations: list[dict], *, timeout_s: float | None = None,
         guardrails: Guardrails | None = None):
    agent = AgentSpec(
        name="agent", command=[sys.executable, "-c", agent_code],
        required_secrets=["MICRO_EVAL_SECRET_K"],
    )
    if timeout_s is not None:
        agent.timeout_s = timeout_s
    config = ProjectConfigV2(
        project_name="scope",
        configurations=[ConfigurationSpec(id="a", name="a", agent=agent)],
        guardrails=guardrails or Guardrails(max_concurrency=1),
    )
    config.config_hash = "scope-config"
    task = TaskSpec(
        id="t", name="t", input_payload="", expectations=expectations,
        workspace=WorkspaceSpec(type=WorkspaceType.blank, setup=SETUP),
    )
    plan = build_run_plan(config, [task], project_root=tmp_path)
    record = asyncio.run(ExecutionKernel(tmp_path).run(plan))
    return record, None


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setenv("MICRO_EVAL_SECRET_K", SECRET)


def _evidence(record, kind):
    return [e for e in record.evidence if e.metadata.get("expectation_type") == kind]


def _failed(record):
    return [c for c in record.results if c.status.value == "fail"]


def test_four_violation_kinds_fail_with_path_summaries(tmp_path: Path) -> None:
    code = (
        "from pathlib import Path\n"
        "Path('tests/t.py').write_text('x'); Path('extra.py').write_text('e')\n"
    )
    record, _ = _run(tmp_path, code, [
        {"type": "file_scope", "allowed_files": ["mod.py", "tests/**"], "readonly_files": ["tests/**"]},
        {"type": "file_changed", "path": "mod.py", "change": "modified"},
        {"type": "change_limit", "max_files": 1},
    ])
    assert len(_failed(record)) == 1
    scope = _evidence(record, "file_scope")[0]
    assert scope.status == "failed"
    assert "tests/t.py (modified, readonly)" in scope.summary
    assert "extra.py (added, not in allowed_files)" in scope.summary
    violations = json.loads(scope.metadata["violations"])
    assert {(v["path"], v["rule"]) for v in violations} == {
        ("tests/t.py", "readonly"), ("extra.py", "not_allowed")}
    assert scope.metadata["violations_truncated"] is False
    assert "no matching change" in _evidence(record, "file_changed")[0].summary
    assert "exceeds limit 1" in _evidence(record, "change_limit")[0].summary
    changes = [a for a in record.artifacts if a.kind == "file_changes"]
    assert len(changes) == 1 and changes[0].path.endswith("workspace-changes.json")
    assert scope.artifact_refs == [changes[0].artifact_id]


def test_passing_run_and_artifact_content(tmp_path: Path) -> None:
    code = "from pathlib import Path\nPath('mod.py').write_text('new content')\n"
    record, _ = _run(tmp_path, code, [
        {"type": "file_scope", "allowed_files": ["mod.py"], "readonly_files": ["tests/**"]},
        {"type": "file_changed", "path": "mod.py"},
        {"type": "change_limit", "max_files": 1},
    ])
    assert record.results[0].status.value == "pass"
    artifact = next(a for a in record.artifacts if a.kind == "file_changes")
    run_dir = _run_dir(tmp_path, record)
    payload = json.loads((run_dir / artifact.path).read_text())
    assert payload["changes"] == [
        {"path": "mod.py", "change": "modified", "size_before": 1, "size_after": 11}]
    assert payload["truncated"] is False and payload["entries_scanned"] >= 2
    assert "sha256" not in json.dumps(payload) and "new content" not in json.dumps(payload)


def _run_dir(tmp_path: Path, record) -> Path:
    base = Path(record.output_dir)
    return (base if base.is_absolute() else tmp_path / base) / record.id


def test_secret_style_path_is_redacted_everywhere(tmp_path: Path) -> None:
    code = f"from pathlib import Path\nPath({SECRET!r}).write_text('x')\n"
    record, _ = _run(tmp_path, code, [{"type": "file_scope", "allowed_files": ["mod.py"]}])
    assert len(_failed(record)) == 1
    scope = _evidence(record, "file_scope")[0]
    assert SECRET not in scope.summary
    assert SECRET not in json.dumps(scope.metadata)
    assert "[REDACTED:" in scope.summary
    run_dir = _run_dir(tmp_path, record)
    for path in run_dir.rglob("*"):
        if path.is_file():
            assert SECRET not in path.read_text(errors="ignore"), path


def test_timeout_still_judges(tmp_path: Path) -> None:
    code = "import time\nfrom pathlib import Path\nPath('tests/t.py').write_text('x')\ntime.sleep(30)\n"
    record, _ = _run(tmp_path, code, [{"type": "file_scope", "readonly_files": ["tests/**"]}], timeout_s=2)
    assert record.results[0].status.value == "timeout"
    scope = _evidence(record, "file_scope")[0]
    assert scope.status == "failed" and "tests/t.py" in scope.summary


def test_unavailable_fails_closed(tmp_path: Path, monkeypatch) -> None:
    from micro_eval.engine import change_manifest

    monkeypatch.setattr(change_manifest, "MAX_MANIFEST_ENTRIES", 1)
    record, _ = _run(tmp_path, "pass", [{"type": "change_limit", "max_files": 100}])
    assert len(_failed(record)) == 1
    item = _evidence(record, "change_limit")[0]
    assert item.status == "failed"
    assert "unavailable: " in item.summary and item.metadata["unavailable"] is True
    assert not any(a.kind == "file_changes" for a in record.artifacts)


def test_undeclared_expectations_add_no_artifact_or_evidence(tmp_path: Path) -> None:
    record, _ = _run(tmp_path, "pass", [{"type": "exit_code", "value": 0}])
    assert not any(a.kind == "file_changes" for a in record.artifacts)
    assert not any(e.metadata.get("expectation_type") in {"file_scope", "file_changed", "change_limit"}
                   for e in record.evidence)
