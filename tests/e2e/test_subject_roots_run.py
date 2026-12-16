"""GRO-1063 acceptance: subjects selectable from explicit roots end to end.

Covers the CLI path (validate with default user roots and with an explicit
``--subject-root``), a real kernel run mounting a user-root skill, the
subjects listing command in both modes, and the Team Server enqueue preview
reading roots from server.json. Subject declarations and evidence never
carry the temporary home's absolute path.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from micro_eval.cli.main import app
from micro_eval.config.loader import load_config, load_task_paths
from micro_eval.config.planner import build_run_plan
from micro_eval.engine.kernel import ExecutionKernel
from micro_eval.models.run import RunStatus
from micro_eval.server.subject_roots import (
    subject_roots_setting_from_flags,
    write_subject_roots_setting,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ECHO_SOURCE = (FIXTURES / "echo-subject-agent.py").read_text(encoding="utf-8")
MARKER_SKILL = FIXTURES / "subjects" / "marker-skill"
MARKER = "MARKER: gro-1062-marker-a"

runner = CliRunner()

EVAL_TEMPLATE = """project_name: subject-roots-acceptance
configurations:
  - id: a
    name: with-user-skill
    agent:
      name: echo
      command: {command}
      env:
        MICRO_EVAL_TEST_HARNESS: echo-subject
    subject:
      kind: skill
      root: {root}
      path: marker-skill
      version: "1.0"
"""


def seed_user_home(home: Path) -> Path:
    """A skill under ~/.claude/skills plus one symlinked copy (R5)."""
    claude = home / ".claude" / "skills"
    shutil.copytree(MARKER_SKILL, claude / "marker-skill")
    (claude / "linked-copy").symlink_to(claude / "marker-skill", target_is_directory=True)
    return claude


def seed_project(root: Path, *, root_alias: str = "claude-user") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "tasks").mkdir(parents=True, exist_ok=True)
    (root / "tasks" / "hello.yaml").write_text(
        "id: hello\nname: hello\ninput_payload: say hi\nworkspace:\n  type: blank\n",
        encoding="utf-8",
    )
    command = json.dumps(["{python}", "-c", ECHO_SOURCE])
    (root / "eval.yaml").write_text(
        EVAL_TEMPLATE.format(command=command, root=root_alias), encoding="utf-8"
    )
    return root / "eval.yaml"


def make_plan(config_path: Path):
    config = load_config(config_path)
    tasks = load_task_paths(config_path, config)
    return build_run_plan(config, tasks, project_root=config_path.parent)


# ---------------------------------------------------------------------------
# CLI validate (R9/R29): default user roots or an explicit flag, never
# server.json.
# ---------------------------------------------------------------------------


def test_validate_accepts_user_root_skill_with_default_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    seed_user_home(home)
    project = tmp_path / "project"
    config_path = seed_project(project)
    monkeypatch.setattr(Path, "home", lambda: home)

    result = runner.invoke(app, ["validate", "--config", str(config_path), "--format", "json"])
    assert result.exit_code == 0, result.output
    diagnostics = json.loads(result.stdout)
    evidence = diagnostics["subjects"]["a"]
    assert evidence["root_alias"] == "claude-user"
    assert evidence["relative_path"] == "marker-skill"
    aliases = [item["alias"] for item in diagnostics["subject_roots"]]
    assert aliases == ["project", "claude-user"]
    assert str(home) not in result.stdout


def test_validate_with_explicit_flag_does_not_read_user_home_or_server_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An empty home and no server.json anywhere: only the flag counts.
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "empty-home")
    fixture_root = tmp_path / "fixture-skills"
    shutil.copytree(MARKER_SKILL, fixture_root / "marker-skill")
    project = tmp_path / "project"
    config_path = seed_project(project, root_alias="team")

    result = runner.invoke(app, [
        "validate", "--config", str(config_path), "--format", "json",
        "--subject-root", f"team={fixture_root}",
    ])
    assert result.exit_code == 0, result.output
    evidence = json.loads(result.stdout)["subjects"]["a"]
    assert evidence["root_alias"] == "team"
    assert [item["alias"] for item in json.loads(result.stdout)["subject_roots"]] == ["project", "team"]


def test_validate_rejects_undeclared_user_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "empty-home")
    project = tmp_path / "project"
    config_path = seed_project(project)  # root: claude-user, never registered
    result = runner.invoke(app, ["validate", "--config", str(config_path)])
    assert result.exit_code == 1
    assert "is not declared" in result.output


@pytest.mark.parametrize("bad_flag", ["noequals", "project=/tmp", "Bad=/tmp"])
def test_validate_flag_errors_exit_with_code_2(tmp_path: Path, bad_flag: str) -> None:
    project = tmp_path / "project"
    config_path = seed_project(project, root_alias="team")
    result = runner.invoke(app, [
        "validate", "--config", str(config_path), "--subject-root", bad_flag,
    ])
    assert result.exit_code == 2
    assert str(tmp_path) not in result.output


def _forbidden_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review finding 7: any Path.home() touch raises instead of probing."""

    def boom():
        raise AssertionError("the operator home directory must not be read")

    monkeypatch.setattr(Path, "home", boom)


def seed_plain_project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    (project / "tasks").mkdir()
    (project / "tasks" / "t.yaml").write_text(
        "id: t\nname: T\ninput_payload: x\nworkspace:\n  type: blank\n"
    )
    (project / "eval.yaml").write_text(
        "project_name: plain\n"
        "configurations:\n"
        "  - id: a\n"
        "    name: a\n"
        "    agent: {name: a, command: [cat]}\n"
    )
    return project


def test_validate_without_subjects_does_not_touch_the_operator_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forbidden_home(monkeypatch)
    project = seed_plain_project(tmp_path)
    result = runner.invoke(app, [
        "validate", "--config", str(project / "eval.yaml"), "--format", "json",
    ])
    assert result.exit_code == 0, result.output
    # No declared subject and no flag: the effective root set is empty.
    diagnostics = json.loads(result.stdout)
    assert diagnostics["subject_roots"] == []


def test_run_dry_run_without_subjects_does_not_touch_the_operator_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forbidden_home(monkeypatch)
    project = seed_plain_project(tmp_path)
    result = runner.invoke(app, ["run", "--dry-run", "--config", str(project / "eval.yaml")])
    assert result.exit_code == 0, result.output


def test_build_plan_without_subjects_does_not_touch_the_operator_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forbidden_home(monkeypatch)
    project = seed_plain_project(tmp_path)
    result = runner.invoke(app, ["build-plan", "--workspace", str(project)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["cells"]


def test_explicit_flag_with_no_subjects_still_registers_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Flags never need the home directory: only defaults read it.
    _forbidden_home(monkeypatch)
    project = seed_plain_project(tmp_path)
    team = tmp_path / "team-skills"
    team.mkdir()
    result = runner.invoke(app, [
        "validate", "--config", str(project / "eval.yaml"), "--format", "json",
        "--subject-root", f"team={team}",
    ])
    assert result.exit_code == 0, result.output
    assert [item["alias"] for item in json.loads(result.stdout)["subject_roots"]] == [
        "project", "team",
    ]


# ---------------------------------------------------------------------------
# Kernel run through a user-level root; no absolute home paths in artifacts.
# ---------------------------------------------------------------------------


def test_kernel_run_mounts_user_root_skill_without_host_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    seed_user_home(home)
    project = tmp_path / "project"
    config_path = seed_project(project)
    monkeypatch.setattr(Path, "home", lambda: home)

    plan = make_plan(config_path)
    assert plan.same_start_snapshot is not None
    evidence = plan.same_start_snapshot.subjects["a"]
    assert evidence is not None
    assert evidence.root_alias == "claude-user"

    record = asyncio.run(ExecutionKernel(project).run(plan))
    assert record.status == RunStatus.completed
    (result_a,) = record.results
    assert MARKER in result_a.stdout_summary
    assert result_a.subject_mount is not None
    assert result_a.subject_mount.root_alias == "claude-user"
    assert result_a.subject_mount.digest == evidence.digest

    run_dir = project / ".micro-eval" / "runs" / plan.run_id
    for name in ("run.json", "manifest.json"):
        text = (run_dir / name).read_text(encoding="utf-8")
        assert str(home) not in text
        assert str(tmp_path / "home") not in text


# ---------------------------------------------------------------------------
# subjects list CLI (both modes) and GET-shaped payload hygiene.
# ---------------------------------------------------------------------------


def test_subjects_list_project_mode_reports_symlink_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    claude = seed_user_home(home)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)

    result = runner.invoke(app, ["subjects", "list", "--project", str(project)])
    assert result.exit_code == 0, result.output
    listing = json.loads(result.stdout)
    assert listing["schema_version"] == "1.0"
    assert [status["alias"] for status in listing["roots"]] == ["project", "claude-user"]
    assert [entry["id"] for entry in listing["subjects"]] == ["claude-user:marker-skill"]
    assert listing["skipped"] == [
        {"alias": "claude-user", "relative_path": "linked-copy", "reason": "symlink"}
    ]
    assert listing["skipped_truncated"] is False
    assert listing["truncated"] is False
    assert str(claude) not in result.stdout
    assert str(home) not in result.stdout


def test_subjects_list_data_root_mode_reads_server_json(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    data_root.mkdir()
    team = tmp_path / "team-skills"
    shutil.copytree(MARKER_SKILL, team / "marker-skill")
    write_subject_roots_setting(
        data_root / "server.json",
        subject_roots_setting_from_flags([f"team={team}"]),
    )
    result = runner.invoke(app, ["subjects", "list", "--data-root", str(data_root)])
    assert result.exit_code == 0, result.output
    listing = json.loads(result.stdout)
    # Team Server listing has no project entry (R9).
    assert [status["alias"] for status in listing["roots"]] == ["team"]
    assert [entry["id"] for entry in listing["subjects"]] == ["team:marker-skill"]


def test_subjects_list_requires_exactly_one_mode(tmp_path: Path) -> None:
    result = runner.invoke(app, ["subjects", "list"])
    assert result.exit_code == 1
    assert json.loads(result.stderr)["kind"] == "validation"
    both = runner.invoke(app, [
        "subjects", "list", "--project", str(tmp_path), "--data-root", str(tmp_path),
    ])
    assert both.exit_code == 1
    assert json.loads(both.stderr)["kind"] == "validation"


def test_subjects_list_data_root_mode_refuses_invalid_registration(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    data_root.mkdir()
    (data_root / "server.json").write_text(json.dumps({
        "schema_version": "1.0",
        "subject_roots": {"mode": "explicit", "roots": [{"alias": "team"}]},
    }))
    result = runner.invoke(app, ["subjects", "list", "--data-root", str(data_root)])
    assert result.exit_code == 1
    assert json.loads(result.stderr)["error"] == "server subject roots are invalid"


# ---------------------------------------------------------------------------
# Team Server chain: enqueue preview resolves an external root via server.json.
# ---------------------------------------------------------------------------


ENQUEUE_CONFIG_TEMPLATE = """project_name: x
output_dir: .micro-eval/runs
configurations:
  - id: a
    name: a
    agent:
      name: a
      command: [cat]
    subject:
      kind: skill
      root: {root}
      path: marker-skill
"""


def test_workspace_enqueue_dry_run_uses_server_roots(tmp_path: Path) -> None:
    from micro_eval.server.workspace import WorkspaceManager

    data_root = tmp_path / "data"
    data_root.mkdir()
    team = tmp_path / "team-skills"
    shutil.copytree(MARKER_SKILL, team / "marker-skill")
    write_subject_roots_setting(
        data_root / "server.json",
        subject_roots_setting_from_flags([f"team={team}"]),
    )
    manager = WorkspaceManager(data_root)
    ws = manager.create(name="a", owner="alice")
    ws_dir = manager.workspaces_dir / ws.workspace_id
    (ws_dir / "eval.yaml").write_text(ENQUEUE_CONFIG_TEMPLATE.format(root="team"))
    (ws_dir / "tasks").mkdir()
    (ws_dir / "tasks" / "t.yaml").write_text('id: t\nname: T\ninput_payload: "x"\n')

    result = runner.invoke(app, [
        "workspace", "enqueue", ws.workspace_id, "--dry-run", "--data-root", str(data_root),
    ])
    assert result.exit_code == 0, result.stderr + result.output
    payload = json.loads(result.stdout)
    subjects = payload["plan"]["same_start_snapshot"]["subjects"]["a"]
    assert subjects["root_alias"] == "team"
    assert str(team) not in result.stdout


def test_workspace_enqueue_dry_run_refuses_undeclared_root(tmp_path: Path) -> None:
    from micro_eval.server.workspace import WorkspaceManager

    data_root = tmp_path / "data"
    data_root.mkdir()
    team = tmp_path / "team-skills"
    shutil.copytree(MARKER_SKILL, team / "marker-skill")
    # server.json registers a different alias than the workspace declares.
    write_subject_roots_setting(
        data_root / "server.json",
        subject_roots_setting_from_flags([f"other={team}"]),
    )
    manager = WorkspaceManager(data_root)
    ws = manager.create(name="a", owner="alice")
    ws_dir = manager.workspaces_dir / ws.workspace_id
    (ws_dir / "eval.yaml").write_text(ENQUEUE_CONFIG_TEMPLATE.format(root="team"))
    (ws_dir / "tasks").mkdir()
    (ws_dir / "tasks" / "t.yaml").write_text('id: t\nname: T\ninput_payload: "x"\n')

    result = runner.invoke(app, [
        "workspace", "enqueue", ws.workspace_id, "--dry-run", "--data-root", str(data_root),
    ])
    assert result.exit_code == 4  # plan_build_failed
    detail = json.loads(result.stderr)
    assert "is not declared" in detail.get("detail", "")


@pytest.mark.parametrize(
    "bad_flag",
    [
        "noequals",
        "project=/tmp",
        "Bad=/tmp",
        "team=/",  # filesystem root refused (also via symlink, finding 8)
    ],
)
def test_serve_subject_root_flag_errors_exit_with_code_2(
    tmp_path: Path, bad_flag: str
) -> None:
    """Review finding 9: flag errors are parameter errors (exit code 2)."""
    data_root = tmp_path / "data"
    result = runner.invoke(app, [
        "serve", "--data-root", str(data_root), "--subject-root", bad_flag,
    ])
    assert result.exit_code == 2
    assert str(tmp_path) not in (result.output + (result.stderr or ""))


def test_serve_duplicate_subject_root_alias_exits_with_code_2(tmp_path: Path) -> None:
    team = tmp_path / "team-skills"
    team.mkdir()
    result = runner.invoke(app, [
        "serve", "--data-root", str(tmp_path / "data"),
        "--subject-root", f"team={team}", "--subject-root", f"team={team}",
    ])
    assert result.exit_code == 2
    assert "duplicate subject root alias 'team'" in (result.output + (result.stderr or ""))


def test_serve_refuses_more_root_flags_than_the_listing_cap(tmp_path: Path) -> None:
    """Review round 4, finding 3: 65 --subject-root flags are a parameter
    error (the API listing schema caps roots at 64)."""
    base = tmp_path / "roots"
    base.mkdir()
    for index in range(65):
        (base / f"r{index:02d}").mkdir()
    args = ["serve", "--data-root", str(tmp_path / "data")]
    for index in range(65):
        args += ["--subject-root", f"r{index:02d}={base / f'r{index:02d}'}"]
    result = runner.invoke(app, args)
    assert result.exit_code == 2
    assert "too many subject roots" in (result.output + (result.stderr or ""))
