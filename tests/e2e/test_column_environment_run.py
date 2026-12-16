"""GRO-1292 acceptance: columns with different environments, end to end.

A real kernel run (no mocks) of two columns that differ only in
``network_policy`` and isolation level. The task setup connects to a local
TCP listener: it succeeds under the open column and is blocked by the
Seatbelt profile of the closed column, so exactly one cell reports
``setup_failed`` while the other column runs normally. Needs a working OS
policy provider (macOS Seatbelt), so it is skipped elsewhere.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from micro_eval.config.loader import load_config, load_task_paths
from micro_eval.config.planner import build_run_plan
from micro_eval.engine.kernel import ExecutionKernel
from micro_eval.engine.providers.os_policy import SeatbeltProvider
from micro_eval.models.run import RunStatus

pytestmark = pytest.mark.skipif(
    not SeatbeltProvider(Path.cwd()).supported_levels,
    reason="needs the macOS Seatbelt OS policy provider",
)


@contextmanager
def listener() -> Iterator[int]:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    stop = threading.Event()

    def accept() -> None:
        server.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = server.accept()
                conn.close()
            except OSError:
                continue

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    try:
        yield server.getsockname()[1]
    finally:
        stop.set()
        thread.join(timeout=2)
        server.close()


def seed_project(root: Path, port: int) -> Path:
    (root / "tasks").mkdir(parents=True)
    probe = f"import socket; socket.create_connection(('127.0.0.1', {port}), timeout=2).close()"
    (root / "tasks" / "net.yaml").write_text(
        "id: net\nname: net\ninput_payload: hi\n"
        "workspace:\n  type: blank\n  setup:\n    - [python3, -c, " + json.dumps(probe) + "]\n",
        encoding="utf-8",
    )
    (root / "eval.yaml").write_text(
        "project_name: column-env-e2e\n"
        "configurations:\n"
        "  - id: open\n    harness: echo\n    environment: {network_policy: full}\n"
        "  - id: closed\n    harness: echo\n"
        "    environment: {isolation_level: os_policy, network_policy: none}\n"
        "tasks_dir: tasks\n",
        encoding="utf-8",
    )
    return root / "eval.yaml"


def test_setup_failure_in_one_column_leaves_the_other_running(tmp_path: Path) -> None:
    with listener() as port:
        path = seed_project(tmp_path, port)
        config = load_config(path)
        tasks = load_task_paths(path, config)
        plan = build_run_plan(config, tasks, project_root=tmp_path)
        record = asyncio.run(ExecutionKernel(tmp_path).run(plan))

    by_column = {result.configuration_id: result for result in record.results}
    assert by_column["open"].failure_mode is None
    assert by_column["open"].exit_code == 0
    assert by_column["closed"].exit_code is None
    assert by_column["closed"].failure_mode == "setup_failed"
    assert record.status == RunStatus.completed

    # Snapshot and manifest record the environment per column.
    snapshot = record.same_start_snapshot
    assert snapshot is not None
    assert snapshot.environments["open"]["net"].network_policy.value == "full"
    assert snapshot.environments["closed"]["net"].network_policy.value == "none"
    assert snapshot.environments["closed"]["net"].isolation_level.value == "os_policy"
    manifest = json.loads((tmp_path / ".micro-eval" / "runs" / plan.run_id / "manifest.json").read_text())
    assert manifest["environments"]["open"]["net"]["network_policy"] == "full"
    assert manifest["environments"]["closed"]["net"]["network_policy"] == "none"

    # The decision keeps the setup failure apart from agent failures.
    decision = record.decision
    assert decision is not None
    assert any(c.startswith("setup_failed:net:closed") for c in decision.caveats)
