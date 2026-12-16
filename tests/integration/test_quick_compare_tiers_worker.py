"""Quick compare tool tiers through the real worker (GRO-1238).

A fake ``claude`` executable on PATH stands in for Claude Code: it records
the argv it received, the scratch-dir variable the sandbox profile injects,
and whether it could write outside the cell. Everything else (queue, worker,
kernel, Seatbelt, evidence, decision) is real. Needs macOS Seatbelt; Linux
Bubblewrap with Claude Code was not verified (GRO-1236), so it is skipped
there instead of claimed.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path

import pytest

from micro_eval.engine.providers.os_policy import local_os_policy_sandbox
from micro_eval.server.quick_compare import create_quick_compare
from tests.integration.test_quick_compare_worker import _run_until_done
from tests.unit.server.test_quick_compare import _data_root, _fixture_root

needs_seatbelt = pytest.mark.skipif(
    local_os_policy_sandbox() != "seatbelt", reason="needs macOS Seatbelt (sandbox-exec)"
)

FAKE_CLAUDE = """#!/bin/sh
cat >/dev/null
echo "ARGV: $*"
echo "SCRATCH: $CLAUDE_CODE_TMPDIR"
echo "TOPSECRET-scratch-body" > "$CLAUDE_CODE_TMPDIR/scratch.txt" 2>/dev/null && echo "SCRATCH_WRITE: ok"
if touch "$FAKE_OUTSIDE_TARGET" 2>/dev/null; then echo "OUTSIDE_WRITE: ok"; else echo "OUTSIDE_WRITE: denied"; fi
"""


def _install_fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "claude"
    script.write_text(FAKE_CLAUDE)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    outside = tmp_path / "outside-target"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_OUTSIDE_TARGET", str(outside))
    return outside


@needs_seatbelt
def test_shell_tier_runs_in_seatbelt_with_private_scratch_and_records_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = _install_fake_claude(tmp_path, monkeypatch)
    data_root = _data_root(tmp_path, _fixture_root(tmp_path), quick_compare_max_tools="shell")
    # allowlisted env: the fake agent only sees what the adapter inherits, so
    # pass the outside target through the workspace-independent PATH trick.
    from micro_eval.engine import adapter as adapter_module

    monkeypatch.setattr(
        adapter_module.AgentAdapter, "inherited_env_keys",
        adapter_module.AgentAdapter.inherited_env_keys | {"FAKE_OUTSIDE_TARGET"},
    )

    result = create_quick_compare(
        data_root, "alice",
        {"a": None, "b": None, "prompt": "p", "a_tools": "edit", "b_tools": "shell", "confirm_tools": True},
    )
    job = asyncio.run(_run_until_done(data_root, result["job_id"]))
    assert job["status"] == "done", job.get("error")

    run_dir = data_root / "workspaces" / result["workspace_id"] / ".micro-eval" / "runs" / job["run_id"]
    record = json.loads((run_dir / "run.json").read_text())
    by_config = {cell["configuration_id"]: cell for cell in record["results"]}
    assert set(by_config) == {"a", "b"}
    outputs = {
        config_id: (run_dir / "cells" / cell["cell_id"] / "output.txt").read_text(errors="replace")
        for config_id, cell in by_config.items()
    }
    # Argv differs only by the allowed tools; both columns share the sandbox.
    assert "--allowedTools" not in outputs["a"]
    assert "--allowedTools WebSearch,WebFetch,Bash" in outputs["b"]
    for output in outputs.values():
        assert "OUTSIDE_WRITE: denied" in output
        assert "SCRATCH_WRITE: ok" in output
        assert "/.tmp" in output
    assert not outside.exists()

    # The scratch directory is never persisted as a cell artifact.
    persisted = "".join(
        path.read_text(errors="replace") for path in run_dir.rglob("*") if path.is_file()
    )
    assert "TOPSECRET-scratch-body" not in persisted
    assert not any(path.name == "scratch.txt" for path in run_dir.rglob("*"))

    # Evidence and caveats.
    evidence = [item for item in record["evidence"] if item["kind"] == "tool_permissions"]
    assert len(evidence) == 2
    shell = next(item for item in evidence if item["metadata"]["tier"] == "shell")
    assert shell["metadata"]["allowed_tools"] == "WebSearch,WebFetch,Bash"
    assert shell["metadata"]["isolation_requested"] == "os_policy"
    assert shell["metadata"]["isolation_effective"] == "os_policy"
    assert shell["metadata"]["network_requested"] == "full"
    assert shell["metadata"]["sandbox_profile"] == "claude_code_shell"
    assert shell["metadata"]["extra_writable_paths"] == "[]"
    assert shell["metadata"]["unsandboxed"] is False
    assert shell["metadata"]["confirmed_tools"] is True
    assert record["server_context"]["tool_permissions"]["confirmed_tools"] is True
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert {item["kind"] for item in manifest["evidence"]} >= {"tool_permissions"}

    decision = record["decision"]
    caveats = " | ".join(decision["caveats"])
    assert "tool_permissions:shell" in caveats and "limits writes only" in caveats
    assert "tool_permissions:web" in caveats
    assert "tool_permissions:comparison: This comparison tests tool permissions, not a skill." in caveats
    assert decision["recommended_action"].startswith("This comparison tests tool permissions, not a skill.")
    # edit is the lower tier -> baseline
    assert record["configuration_roles"] == {"a": "baseline", "b": "candidate"}


def test_worker_rechecks_the_cap_when_it_was_lowered_after_enqueue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from micro_eval.server import quick_compare as qc

    monkeypatch.setattr(qc, "local_os_policy_sandbox", lambda: "seatbelt")
    data_root = _data_root(tmp_path, _fixture_root(tmp_path), quick_compare_max_tools="web")
    result = create_quick_compare(
        data_root, "alice",
        {"a": None, "b": None, "prompt": "p", "b_tools": "web", "confirm_tools": True},
    )
    server_json = data_root / "server.json"
    config = json.loads(server_json.read_text())
    config["quick_compare_max_tools"] = "edit"
    server_json.write_text(json.dumps(config))

    job = asyncio.run(_run_until_done(data_root, result["job_id"]))
    assert job["status"] == "failed"
    assert "exceeds the server limit" in job["error"]
    runs = data_root / "workspaces" / result["workspace_id"] / ".micro-eval" / "runs"
    assert not runs.exists() or not any(runs.iterdir())


def test_missing_claude_executable_is_not_reported_as_an_agent_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    data_root = _data_root(tmp_path, _fixture_root(tmp_path), quick_compare_max_tools="web")
    result = create_quick_compare(
        data_root, "alice",
        {"a": None, "b": None, "prompt": "p", "b_tools": "web", "confirm_tools": True},
    )
    job = asyncio.run(_run_until_done(data_root, result["job_id"]))
    assert job["run_id"]
    run_dir = data_root / "workspaces" / result["workspace_id"] / ".micro-eval" / "runs" / job["run_id"]
    record = json.loads((run_dir / "run.json").read_text())
    evidence = [item for item in record["evidence"] if item["kind"] == "tool_permissions"]
    assert evidence and all(item["metadata"]["agent_started"] is False for item in evidence)
