"""GRO-1265: one task id may appear only once per run plan."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from micro_eval.cli.main import app
from micro_eval.config.loader import ConfigError, load_config, load_task_paths
from micro_eval.config.planner import build_run_plan

CONFIG = """project_name: dup
configurations:
  - id: a
    name: a
    agent: {{name: a, command: [cat]}}
    repetitions: {reps}
  - id: b
    name: b
    agent: {{name: b, command: [cat]}}
tasks:
{tasks}"""
TASK = 'id: {id}\nname: T\ninput_payload: "SECRET-BODY"\n'


def _project(tmp_path: Path, entries: list[str], reps: int = 1) -> Path:
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "t.yaml").write_text(TASK.format(id="t"))
    (tmp_path / "tasks" / "same-id.yaml").write_text(TASK.format(id="t"))
    (tmp_path / "tasks" / "other.yaml").write_text(TASK.format(id="o"))
    config = tmp_path / "eval.yaml"
    config.write_text(CONFIG.format(reps=reps, tasks="".join(f"  - {e}\n" for e in entries)))
    return config


def _plan(config: Path):
    project = load_config(config)
    return build_run_plan(project, load_task_paths(config, project), project_root=config.parent)


def test_same_path_twice_rejected(tmp_path: Path) -> None:
    config = _project(tmp_path, ["tasks/t.yaml", "tasks/t.yaml"])
    with pytest.raises(ConfigError) as info:
        _plan(config)
    assert info.value.reason == "duplicate_task_id"
    assert "duplicate task in one run: tasks/t.yaml" in str(info.value)
    assert "SECRET-BODY" not in str(info.value)


def test_path_alias_to_same_file_rejected(tmp_path: Path) -> None:
    config = _project(tmp_path, ["tasks/t.yaml", "tasks/./t.yaml"])
    with pytest.raises(ConfigError):
        _plan(config)


def test_different_files_same_id_rejected(tmp_path: Path) -> None:
    config = _project(tmp_path, ["tasks/t.yaml", "tasks/same-id.yaml"])
    with pytest.raises(ConfigError, match="duplicate task id in one run: t"):
        _plan(config)


def test_repetitions_still_multiply_cells(tmp_path: Path) -> None:
    config = _project(tmp_path, ["tasks/t.yaml", "tasks/other.yaml"], reps=3)
    plan = _plan(config)
    # 2 tasks x (3 reps for a + 1 rep for b)
    assert len(plan.cells) == 8
    assert len({cell.cell_id for cell in plan.cells}) == 8


@pytest.mark.parametrize("command", ["validate", "run"])
def test_cli_rejects_duplicate_task(tmp_path: Path, command: str, monkeypatch) -> None:
    config = _project(tmp_path, ["tasks/t.yaml", "tasks/t.yaml"])
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, [command, "--config", str(config)])
    assert result.exit_code != 0
    assert "duplicate task in one run" in result.output
    assert "SECRET-BODY" not in result.output


def test_case_alias_of_one_file_rejected_without_explicit_id(tmp_path: Path) -> None:
    # On a case-insensitive file system tasks/foo.yaml and tasks/FOO.yaml are
    # one file but derive different ids from their names; file identity must
    # still catch it. Case-sensitive file systems have no such alias.
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "foo.yaml").write_text('name: T\ninput_payload: "x"\n')
    if not (tmp_path / "tasks" / "FOO.yaml").exists():
        pytest.skip("case-sensitive file system")
    config = tmp_path / "eval.yaml"
    config.write_text(CONFIG.format(reps=1, tasks="  - tasks/foo.yaml\n  - tasks/FOO.yaml\n"))
    for strict in (False, True):
        project = load_config(config, strict_paths=strict)
        with pytest.raises(ConfigError) as info:
            load_task_paths(config, project, strict_paths=strict)
        assert info.value.reason == "duplicate_task_id"
        assert "tasks/FOO.yaml" in str(info.value)


def test_declared_secret_in_task_id_not_echoed(tmp_path: Path, monkeypatch) -> None:
    secret = "sk-task-id-secret-value"
    monkeypatch.setenv("MICRO_EVAL_SECRET_TASKID", secret)
    config = _project(tmp_path, ["tasks/t.yaml", "tasks/same-id.yaml"])
    for name in ("t.yaml", "same-id.yaml"):
        (tmp_path / "tasks" / name).write_text(TASK.format(id=secret))
    with pytest.raises(ConfigError) as info:
        _plan(config)
    assert info.value.reason == "duplicate_task_id"
    assert secret not in str(info.value)


def test_declared_agent_env_secret_in_task_id_not_echoed(tmp_path: Path) -> None:
    secret = "sk-env-declared-secret-value"
    config = _project(tmp_path, ["tasks/t.yaml", "tasks/same-id.yaml"])
    config.write_text(
        config.read_text().replace(
            "agent: {name: a, command: [cat]}",
            "agent: {name: a, command: [cat], env: {MICRO_EVAL_SECRET_X: " + secret + "}}",
            1,
        )
    )
    for name in ("t.yaml", "same-id.yaml"):
        (tmp_path / "tasks" / name).write_text(TASK.format(id=secret))
    with pytest.raises(ConfigError) as info:
        _plan(config)
    assert secret not in str(info.value)


def test_strict_mode_does_not_probe_paths_outside_workspace(tmp_path: Path) -> None:
    # Team Server (strict) must give the same answer for an existing and a
    # missing outside file: the unsafe-path error, never a duplicate error.
    ws = tmp_path / "ws"
    ws.mkdir()
    for outside in ("/etc/hosts", "/nonexistent/zzz.yaml"):
        config = ws / "eval.yaml"
        config.write_text(CONFIG.format(reps=1, tasks=f"  - {outside}\n  - {outside}\n"))
        project = load_config(config)
        with pytest.raises(ConfigError) as info:
            load_task_paths(config, project, strict_paths=True)
        assert info.value.reason != "duplicate_task_id"
        assert "relative path" in str(info.value)


def test_strict_mode_symlinked_workspace_root_is_not_probed(tmp_path: Path) -> None:
    real = tmp_path / "real"
    (real / "tasks").mkdir(parents=True)
    (real / "tasks" / "t.yaml").write_text(TASK.format(id="t"))
    link = tmp_path / "link"
    link.symlink_to(real)
    config = real / "eval.yaml"
    config.write_text(CONFIG.format(reps=1, tasks="  - tasks/t.yaml\n  - tasks/t.yaml\n"))
    project = load_config(config)
    # Config path goes through a symlinked root: the strict loader refuses to
    # open it, and the duplicate check must not answer differently.
    with pytest.raises(ConfigError) as info:
        load_task_paths(link / "eval.yaml", project, strict_paths=True)
    assert info.value.reason != "duplicate_task_id"
