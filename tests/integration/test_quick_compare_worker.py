"""End-to-end quick compare through the real worker (GRO-1064, plan §7.1-15).

Generates a quick-compare workspace with the agent swapped for the
deterministic echo harness fixture (``tests/fixtures/echo-subject-agent.py``,
R19/R24 — same mount and evidence path as any agent), lets ``worker_loop``
execute the queued job against the server roots in ``server.json``, and
asserts the run matrix holds two cells with the MARKER line only in the
column that mounted ``marker-skill``. This is the joint regression with the
GRO-1062 mount path; no network, no real Claude Code.
"""

from __future__ import annotations

import asyncio
import json
import signal
import sys
from pathlib import Path

from micro_eval.engine.subjects import (
    ECHO_HARNESS_ENV_KEY,
    ECHO_HARNESS_ENV_VALUE,
)
from micro_eval.models.configuration import AgentSpec, InputMode, OutputMode
from micro_eval.server import quick_compare as quick_compare_module
from micro_eval.server.quick_compare import create_quick_compare
from micro_eval.server.queue import QueueDB
from micro_eval.server.worker import worker_loop

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ECHO_AGENT = FIXTURES / "echo-subject-agent.py"
SUBJECTS_ROOT = FIXTURES / "subjects"
MARKER_ID = "fixture:marker-skill"


def _echo_column_fields(tier: str = "edit") -> dict:
    return {
        "agent": AgentSpec(
            name="echo-subject-fixture",
            command=[sys.executable, str(ECHO_AGENT)],
            input_mode=InputMode.stdin,
            output_mode=OutputMode.stdout,
            timeout_s=60,
            env={ECHO_HARNESS_ENV_KEY: ECHO_HARNESS_ENV_VALUE},
            required_secrets=[],
        )
    }


async def _run_until_done(data_root: Path, job_id: str) -> dict:
    handlers: dict[int, object] = {}
    loop = asyncio.get_running_loop()
    loop.add_signal_handler = lambda sig, callback: handlers.setdefault(sig, callback)  # type: ignore[method-assign]
    worker_task = asyncio.create_task(
        worker_loop(data_root, poll_interval=0.01, run_timeout=120)
    )
    try:
        for _ in range(500):
            await asyncio.sleep(0.02)
            db = QueueDB(data_root / "queue.db")
            try:
                job = db.get_job(job_id)
            finally:
                db.close()
            if job is not None and job["status"] in {"done", "failed", "cancelled"}:
                return job
        raise AssertionError("worker never finished the quick-compare job")
    finally:
        handlers[signal.SIGTERM]()
        await asyncio.wait_for(worker_task, timeout=5)


def test_quick_compare_runs_two_cells_with_marker_only_on_mounted_side(
    tmp_path: Path, monkeypatch
) -> None:
    data_root = tmp_path / "data"
    data_root.mkdir()
    real = SUBJECTS_ROOT.resolve(strict=True)
    info = real.stat()
    (data_root / "server.json").write_text(json.dumps({
        "schema_version": "1.0",
        "subject_roots": {
            "mode": "explicit",
            "roots": [
                {"alias": "fixture", "path": str(real), "identity": [info.st_dev, info.st_ino]},
            ],
        },
    }))

    monkeypatch.setattr(quick_compare_module, "build_quick_column_fields", _echo_column_fields)
    result = create_quick_compare(
        data_root, "alice", {"a": None, "b": MARKER_ID, "prompt": "run once"}
    )
    assert result["configurations"] == [
        {"id": "a", "role": "baseline", "subject_id": None},
        {"id": "b", "role": "candidate", "subject_id": MARKER_ID},
    ]

    job = asyncio.run(_run_until_done(data_root, result["job_id"]))
    assert job["status"] == "done", job.get("error")
    assert job["run_id"]

    run_dir = data_root / "workspaces" / result["workspace_id"] / ".micro-eval" / "runs" / job["run_id"]
    record = json.loads((run_dir / "run.json").read_text())
    cells = record["results"]
    assert len(cells) == 2
    by_config = {cell["configuration_id"]: cell for cell in cells}
    assert set(by_config) == {"a", "b"}
    assert all(cell["status"] == "pass" for cell in cells)

    # Only the mounted side reports the skill: the echo fixture prints one
    # MOUNTED line per mounted file and every MARKER line it finds. Cell
    # output lands in cells/<cell_id>/output.txt.
    outputs = {
        config_id: (run_dir / "cells" / cell["cell_id"] / "output.txt").read_text(errors="replace")
        for config_id, cell in by_config.items()
    }
    assert "MOUNTED: .claude/skills/marker-skill/SKILL.md" in outputs["b"]
    assert "MARKER: gro-1062-marker-a" in outputs["b"]
    assert "MOUNTED: none" in outputs["a"]
    assert "MARKER" not in outputs["a"]

    subjects = record["same_start_snapshot"]["subjects"]
    assert subjects["a"] is None
    assert subjects["b"]["relative_path"] == "marker-skill"
    assert by_config["b"]["subject_mount"]["mount_path"] == ".claude/skills/marker-skill"
