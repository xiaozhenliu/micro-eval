"""GRO-287: subprocess-level coverage for CLI edge branches.

Covers `run` (no tasks, --parallel/--no-parallel, plan error), the
MICRO_EVAL_CONFIG lookup, the `validate` ValueError branch and the `ui`
command. Every test spawns the real CLI in a child process with an explicit
environment: HOME points into tmp_path, no agent is launched, no network is
used, and `npm` is always a stub script (or absent), never the real one.
"""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

EVAL_YAML = """\
project_name: edge
configurations:
  - id: a
    name: a
    role: baseline
    repetitions: 1
    agent: {{name: a, command: ["cat"], input_mode: stdin, output_mode: stdout, timeout_s: 10}}
{extra_a}  - id: b
    name: b
    role: candidate
    repetitions: 1
    agent: {{name: b, command: ["cat"], input_mode: stdin, output_mode: stdout, timeout_s: 10}}
{tasks}{tail}"""

TASK_YAML = """\
id: hello
name: Hello
description: d
input_payload: "hi"
expectations:
  - {type: contains, stream: output, value: "hi"}
"""


def _project(
    root: Path,
    *,
    with_task: bool = True,
    extra_a: str = "",
    tail: str = "",
    name: str = "eval.yaml",
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    tasks = "tasks:\n  - tasks/hello.yaml\n" if with_task else "tasks: []\ntasks_dir: empty-tasks\n"
    if with_task:
        (root / "tasks").mkdir(exist_ok=True)
        (root / "tasks" / "hello.yaml").write_text(TASK_YAML)
    else:
        (root / "empty-tasks").mkdir(exist_ok=True)
    path = root / name
    path.write_text(EVAL_YAML.format(extra_a=extra_a, tasks=tasks, tail=tail))
    return path


def _env(home: Path, **extra: str) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        "NO_COLOR": "1",
        "COLUMNS": "200",
    }
    env.update(extra)
    return env


def _cli(
    args: list[str], *, cwd: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "micro_eval.cli.main", *args],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=120,
    )


def _no_traceback(result: subprocess.CompletedProcess[str]) -> None:
    assert "Traceback" not in result.stderr + result.stdout


# --- run: no tasks -----------------------------------------------------------


def test_run_without_tasks_exits_1_with_tasks_error(tmp_path: Path) -> None:
    config = _project(tmp_path / "proj", with_task=False)
    result = _cli(["run", "-c", str(config)], cwd=tmp_path, env=_env(tmp_path / "home"))
    assert result.returncode == 1
    assert "Tasks error: No tasks found" in result.stdout
    _no_traceback(result)


def test_run_without_tasks_json_error_goes_to_stderr(tmp_path: Path) -> None:
    config = _project(tmp_path / "proj", with_task=False)
    result = _cli(
        ["run", "-c", str(config), "--format", "json"], cwd=tmp_path, env=_env(tmp_path / "home")
    )
    assert result.returncode == 1
    assert result.stdout == ""
    payload = json.loads(result.stderr)
    assert payload == {"error": {"type": "Tasks error", "message": "No tasks found"}}


# --- run: --parallel / --no-parallel / --max-concurrency ------------------------


def _dry_run_concurrency(tmp_path: Path, *flags: str) -> int:
    config = _project(tmp_path / "proj", tail="guardrails: {max_concurrency: 3}\n")
    result = _cli(
        ["run", "-c", str(config), "--dry-run", "--format", "json", *flags],
        cwd=tmp_path, env=_env(tmp_path / "home"),
    )
    assert result.returncode == 0, result.stderr
    plan = json.loads(result.stdout)
    assert plan["cells"], "dry run must still expand the matrix"
    return plan["guardrails"]["max_concurrency"]


def test_run_default_concurrency_comes_from_guardrails(tmp_path: Path) -> None:
    assert _dry_run_concurrency(tmp_path) == 3


def test_run_parallel_uses_guardrail_concurrency(tmp_path: Path) -> None:
    assert _dry_run_concurrency(tmp_path, "--parallel") == 3


def test_run_no_parallel_forces_single_concurrency(tmp_path: Path) -> None:
    assert _dry_run_concurrency(tmp_path, "--no-parallel") == 1


def test_run_explicit_max_concurrency_overrides_parallel_flag(tmp_path: Path) -> None:
    assert _dry_run_concurrency(tmp_path, "--no-parallel", "--max-concurrency", "2") == 2


def test_run_rejects_zero_max_concurrency(tmp_path: Path) -> None:
    config = _project(tmp_path / "proj")
    result = _cli(
        ["run", "-c", str(config), "--dry-run", "--max-concurrency", "0"],
        cwd=tmp_path, env=_env(tmp_path / "home"),
    )
    assert result.returncode == 2
    assert "max-concurrency" in (result.stdout + result.stderr).lower()
    _no_traceback(result)


# --- run: plan error -----------------------------------------------------------

_UNDECLARED_ROOT_SUBJECT = "    subject: {kind: skill, root: nosuch, path: x}\n"


def test_run_plan_error_exits_1_with_plan_error_text(tmp_path: Path) -> None:
    config = _project(tmp_path / "proj", extra_a=_UNDECLARED_ROOT_SUBJECT)
    result = _cli(["run", "-c", str(config)], cwd=tmp_path, env=_env(tmp_path / "home"))
    assert result.returncode == 1
    assert "Plan error:" in result.stdout
    assert "nosuch" in result.stdout
    _no_traceback(result)
    # The plan is rejected before any run directory is created.
    assert not (tmp_path / "proj" / ".micro-eval").exists()


def test_run_plan_error_json_error_goes_to_stderr(tmp_path: Path) -> None:
    config = _project(tmp_path / "proj", extra_a=_UNDECLARED_ROOT_SUBJECT)
    result = _cli(
        ["run", "-c", str(config), "--format", "json"], cwd=tmp_path, env=_env(tmp_path / "home")
    )
    assert result.returncode == 1
    assert result.stdout == ""
    error = json.loads(result.stderr)["error"]
    assert error["type"] == "Plan error"
    assert "nosuch" in error["message"]


# --- MICRO_EVAL_CONFIG ---------------------------------------------------------


def test_validate_reads_config_from_env_var(tmp_path: Path) -> None:
    config = _project(tmp_path / "proj", name="custom-name.yaml")
    elsewhere = tmp_path / "cwd"
    elsewhere.mkdir()
    result = _cli(
        ["validate", "--format", "json"],
        cwd=elsewhere, env=_env(tmp_path / "home", MICRO_EVAL_CONFIG=str(config)),
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["config_path"] == str(config)


def test_run_reads_config_from_env_var(tmp_path: Path) -> None:
    config = _project(tmp_path / "proj", name="custom-name.yaml")
    elsewhere = tmp_path / "cwd"
    elsewhere.mkdir()
    result = _cli(
        ["run", "--dry-run", "--format", "json"],
        cwd=elsewhere, env=_env(tmp_path / "home", MICRO_EVAL_CONFIG=str(config)),
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["project_name"] == "edge"


def test_config_flag_beats_env_var(tmp_path: Path) -> None:
    good = _project(tmp_path / "proj")
    result = _cli(
        ["validate", "-c", str(good)],
        cwd=tmp_path, env=_env(tmp_path / "home", MICRO_EVAL_CONFIG=str(tmp_path / "nope.yaml")),
    )
    assert result.returncode == 0, result.stderr


def test_env_var_pointing_to_missing_file_fails_cleanly(tmp_path: Path) -> None:
    missing = tmp_path / "nope.yaml"
    for command in (["validate"], ["run"]):
        result = _cli(command, cwd=tmp_path, env=_env(tmp_path / "home", MICRO_EVAL_CONFIG=str(missing)))
        assert result.returncode == 1
        assert "not found" in (result.stdout + result.stderr)
        _no_traceback(result)


def test_empty_env_var_falls_back_to_eval_yaml_in_cwd(tmp_path: Path) -> None:
    _project(tmp_path / "proj")
    result = _cli(
        ["validate"], cwd=tmp_path / "proj", env=_env(tmp_path / "home", MICRO_EVAL_CONFIG="")
    )
    assert result.returncode == 0, result.stderr
    assert "Config OK" in result.stdout


# --- validate: ValueError branch -----------------------------------------------

# Real child process, but with the planner patched to raise a plain ValueError
# (no eval.yaml currently reaches that branch through the public inputs).
_VALIDATE_VALUE_ERROR_DRIVER = textwrap.dedent(
    """
    import sys
    import micro_eval.cli.validate as validate_module
    from micro_eval.cli.main import app

    def boom(*args, **kwargs):
        raise ValueError("synthetic [task=hello] planner failure")

    validate_module.build_run_plan = boom
    app(sys.argv[1:], prog_name="micro-eval")
    """
)


def _validate_with_value_error(tmp_path: Path, *flags: str) -> subprocess.CompletedProcess[str]:
    config = _project(tmp_path / "proj")
    return subprocess.run(
        [sys.executable, "-c", _VALIDATE_VALUE_ERROR_DRIVER, "validate", "-c", str(config), *flags],
        cwd=tmp_path, env=_env(tmp_path / "home"), capture_output=True, text=True, timeout=120,
    )


def test_validate_value_error_text_output(tmp_path: Path) -> None:
    result = _validate_with_value_error(tmp_path)
    assert result.returncode == 1
    assert "validation error:" in result.stdout
    # Rich markup-looking context must survive escaping.
    assert "[task=hello]" in result.stdout
    assert "Hint:" in result.stdout
    _no_traceback(result)


def test_validate_value_error_json_output(tmp_path: Path) -> None:
    result = _validate_with_value_error(tmp_path, "--format", "json")
    assert result.returncode == 1
    assert result.stdout == ""
    error = json.loads(result.stderr)["error"]
    assert error["type"] == "validation"
    assert "synthetic [task=hello] planner failure" in error["message"]
    assert error["hint"]


# --- ui command ----------------------------------------------------------------


def _stub_npm(bin_dir: Path, body: str) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "npm"
    script.write_text("#!/bin/sh\n" + body)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)


def _ui_env(tmp_path: Path, bin_dir: Path) -> dict[str, str]:
    # PATH is only the stub dir (or an empty dir): the real npm can never run.
    return _env(tmp_path / "home", PATH=str(bin_dir))


def test_ui_without_ui_directory_exits_1(tmp_path: Path) -> None:
    result = _cli(["ui"], cwd=tmp_path, env=_ui_env(tmp_path, tmp_path / "empty-bin"))
    assert result.returncode == 1
    assert "ui/ directory not found" in result.stderr
    assert "Starting UI" not in result.stdout
    _no_traceback(result)


def test_ui_without_npm_exits_1(tmp_path: Path) -> None:
    (tmp_path / "ui").mkdir()
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    result = _cli(["ui"], cwd=tmp_path, env=_ui_env(tmp_path, empty_bin))
    assert result.returncode == 1
    assert "npm not found" in result.stderr
    _no_traceback(result)


def test_ui_runs_npm_dev_in_ui_dir_with_port(tmp_path: Path) -> None:
    (tmp_path / "ui").mkdir()
    bin_dir = tmp_path / "bin"
    _stub_npm(bin_dir, 'echo "args=$*"\npwd\n')
    result = _cli(["ui", "--port", "4567"], cwd=tmp_path, env=_ui_env(tmp_path, bin_dir))
    assert result.returncode == 0, result.stderr
    assert "Starting UI on port 4567" in result.stdout
    assert "args=run dev -- --port 4567" in result.stdout
    assert Path(result.stdout.strip().splitlines()[-1]).resolve() == (tmp_path / "ui").resolve()


def test_ui_npm_failure_is_reported_without_traceback(tmp_path: Path) -> None:
    (tmp_path / "ui").mkdir()
    bin_dir = tmp_path / "bin"
    _stub_npm(bin_dir, "exit 3\n")
    result = _cli(["ui"], cwd=tmp_path, env=_ui_env(tmp_path, bin_dir))
    assert result.returncode == 1
    assert "status 3" in result.stderr
    _no_traceback(result)


def test_ui_keyboard_interrupt_stops_cleanly(tmp_path: Path) -> None:
    (tmp_path / "ui").mkdir()
    bin_dir = tmp_path / "bin"
    # The stub sends SIGINT to its parent (the CLI), as Ctrl-C in a terminal would.
    # /bin/sleep is absolute because PATH only holds the stub dir; without it the
    # stub exits 127 before the signal is handled under load.
    _stub_npm(bin_dir, "kill -INT $PPID\n/bin/sleep 5\n")
    # A process started in the background inherits SIGINT as ignored and Python
    # keeps it that way, so restore the default for the CLI as a terminal would.
    result = subprocess.run(
        [sys.executable, "-m", "micro_eval.cli.main", "ui"],
        cwd=tmp_path, env=_ui_env(tmp_path, bin_dir), capture_output=True, text=True,
        timeout=120, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    )
    assert result.returncode == 0, result.stderr
    assert "UI stopped." in result.stdout
    _no_traceback(result)
