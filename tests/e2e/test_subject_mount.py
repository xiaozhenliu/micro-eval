"""GRO-1062 acceptance: a column can declare a subject and receive it.

Covers the full path: eval.yaml subject declaration -> plan-time evidence ->
cell workspace mount (before the agent starts) -> deterministic echo harness
output -> run.json / manifest.json evidence, without absolute host paths.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from micro_eval.config.loader import ConfigError, load_config, load_task_paths
from micro_eval.config.planner import build_run_plan
from micro_eval.engine.kernel import ExecutionKernel
from micro_eval.models.configuration import ConfigurationSpec, ProjectConfigV2, SubjectSpec
from micro_eval.models.run import RunStatus

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ECHO_SOURCE = (FIXTURES / "echo-subject-agent.py").read_text(encoding="utf-8")
MARKER_SKILL = FIXTURES / "subjects" / "marker-skill"
MARKER = "MARKER: gro-1062-marker-a"


def seed_project(root: Path, *, echo_as_file: bool = False) -> None:
    (root / "tasks").mkdir(parents=True, exist_ok=True)
    (root / "skills").mkdir(parents=True, exist_ok=True)
    shutil.copytree(MARKER_SKILL, root / "skills" / "marker-skill")
    (root / "tasks" / "hello.yaml").write_text(
        "id: hello\nname: hello\ninput_payload: say hi\nworkspace:\n  type: blank\n",
        encoding="utf-8",
    )
    if echo_as_file:
        shutil.copyfile(FIXTURES / "echo-subject-agent.py", root / "echo.py")
        command = json.dumps(["{python}", "echo.py"])
        (root / "eval.yaml").write_text(
            EVAL_TEMPLATE.format(command=command), encoding="utf-8",
        )
    else:
        # The harness source is a single argv element: no shell, no paths.
        command = json.dumps(["{python}", "-c", ECHO_SOURCE])
        (root / "eval.yaml").write_text(
            EVAL_TEMPLATE.format(command=command), encoding="utf-8",
        )


EVAL_TEMPLATE = """project_name: subject-acceptance
configurations:
  - id: a
    name: with-skill
    agent:
      name: echo
      command: {command}
      env:
        MICRO_EVAL_TEST_HARNESS: echo-subject
    subject:
      kind: skill
      path: skills/marker-skill
      version: "1.0"
  - id: b
    name: none
    agent:
      name: echo
      command: {command}
      env:
        MICRO_EVAL_TEST_HARNESS: echo-subject
"""


def make_record(root: Path):
    config_path = root / "eval.yaml"
    config = load_config(config_path)
    tasks = load_task_paths(config_path, config)
    return build_run_plan(config, tasks, project_root=root)


def _mount_evidence(record) -> dict:
    return next(item for item in record.evidence if item.kind == "subject_mount")


def test_two_column_run_mounts_subject_only_for_declared_column(tmp_path: Path) -> None:
    seed_project(tmp_path)
    plan = make_record(tmp_path)
    assert plan.same_start_snapshot is not None
    assert plan.same_start_snapshot.subjects["a"] is not None
    evidence = plan.same_start_snapshot.subjects["a"]
    assert evidence.root_alias == "project"
    assert evidence.relative_path == "skills/marker-skill"
    assert evidence.file_count == 2
    assert plan.same_start_snapshot.subjects["b"] is None

    record = asyncio.run(ExecutionKernel(tmp_path).run(plan))
    assert record.status == RunStatus.completed
    by_column = {result.configuration_id: result for result in record.results}

    assert MARKER in by_column["a"].stdout_summary
    assert "MOUNTED: .claude/skills/marker-skill/SKILL.md" in by_column["a"].stdout_summary
    assert "MOUNTED: .claude/skills/marker-skill/notes.txt" in by_column["a"].stdout_summary
    assert by_column["b"].stdout_summary.strip() == "MOUNTED: none"
    assert MARKER not in by_column["b"].stdout_summary

    mount = by_column["a"].subject_mount
    assert mount is not None
    assert mount.mount_path == ".claude/skills/marker-skill"
    assert mount.file_count == 2
    assert mount.digest == plan.same_start_snapshot.subjects["a"].digest
    assert by_column["b"].subject_mount is None

    manifest_item = _mount_evidence(record)
    assert manifest_item.cell_id == by_column["a"].cell_id
    assert manifest_item.metadata["mount_path"] == ".claude/skills/marker-skill"
    assert manifest_item.metadata["digest"] == mount.digest
    assert manifest_item.evidence_id in by_column["a"].evidence_refs

    # Every workspace is cleaned up after the run.
    workspaces = tmp_path / ".micro-eval" / "workspaces" / plan.run_id
    assert not workspaces.exists() or not any(workspaces.iterdir())


def test_run_artifacts_contain_no_host_paths_or_marker_body(tmp_path: Path) -> None:
    seed_project(tmp_path)
    plan = make_record(tmp_path)
    record = asyncio.run(ExecutionKernel(tmp_path).run(plan))

    run_dir = tmp_path / ".micro-eval" / "runs" / plan.run_id
    run_text = (run_dir / "run.json").read_text(encoding="utf-8")
    manifest_text = (run_dir / "manifest.json").read_text(encoding="utf-8")
    for text in (run_text, manifest_text):
        assert "host_path" not in text
    # Subject-related fields never carry the project root; cell_snapshot
    # workspace_path is a documented pre-existing absolute field.
    record_data = json.loads(run_text)
    for result in record_data["results"]:
        mount = result.get("subject_mount")
        if mount is not None:
            assert str(tmp_path) not in json.dumps(mount)
    for evidence in record_data.get("same_start_snapshot", {}).get("subjects", {}).values() or []:
        if evidence is not None:
            assert str(tmp_path) not in json.dumps(evidence)
    mount_evidence = next(
        item for item in json.loads(manifest_text)["evidence"] if item["kind"] == "subject_mount"
    )
    assert str(tmp_path) not in json.dumps(mount_evidence)
    assert "skills/marker-skill" in json.dumps(mount_evidence)


def test_subject_digest_drift_downgrades_gate_and_decision(tmp_path: Path) -> None:
    seed_project(tmp_path)
    plan = make_record(tmp_path)
    # The host file changes between plan and cell start.
    (tmp_path / "skills" / "marker-skill" / "SKILL.md").write_text(
        (tmp_path / "skills" / "marker-skill" / "SKILL.md").read_text(encoding="utf-8")
        + "MARKER: gro-1062-marker-b\n",
        encoding="utf-8",
    )
    record = asyncio.run(ExecutionKernel(tmp_path).run(plan))
    mounted = next(result for result in record.results if result.configuration_id == "a")
    gate = mounted.snapshot_gate_result
    assert gate is not None
    assert gate.status == "warn"
    assert "subject_digest" in gate.mismatch_fields
    assert any("changed between plan and cell start" in caveat for caveat in gate.caveats)
    assert record.decision is not None
    assert record.decision.verdict.value == "not_comparable"
    assert MARKER in mounted.stdout_summary
    assert "gro-1062-marker-b" in mounted.stdout_summary


def test_declared_secret_in_frontmatter_is_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "super-secret-marker-value"
    monkeypatch.setenv("MICRO_EVAL_SECRET_MARKER", secret)
    seed_project(tmp_path)
    skill_md = tmp_path / "skills" / "marker-skill" / "SKILL.md"
    skill_md.write_text(
        f"---\nname: {secret}\nversion: {secret}\n---\n\nMARKER: gro-1062-marker-a\n",
        encoding="utf-8",
    )
    plan = make_record(tmp_path)
    evidence = plan.same_start_snapshot.subjects["a"]
    assert evidence is not None
    assert secret not in evidence.name
    assert secret not in (evidence.version or "")
    assert "[REDACTED:MICRO_EVAL_SECRET_MARKER]" in evidence.name

    record = asyncio.run(ExecutionKernel(tmp_path).run(plan))
    run_dir = tmp_path / ".micro-eval" / "runs" / plan.run_id
    full_text = (run_dir / "run.json").read_text(encoding="utf-8") + (
        run_dir / "manifest.json"
    ).read_text(encoding="utf-8")
    assert secret not in full_text
    assert "[REDACTED:MICRO_EVAL_SECRET_MARKER]" in full_text
    assert record.status == RunStatus.completed


def _init_git_repo(path: Path) -> None:
    subprocess.run(["git", "init"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t.com", "-c", "user.name=T", "add", "."],
        cwd=path, check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-c", "user.email=t@t.com", "-c", "user.name=T", "commit", "-m", "init"],
        cwd=path, check=True, capture_output=True,
    )


def test_tracked_skill_conflict_fails_mount_cell_but_not_sibling(tmp_path: Path) -> None:
    seed_project(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    tracked = repo / ".claude" / "skills" / "marker-skill"
    tracked.mkdir(parents=True)
    (tracked / "SKILL.md").write_text("---\nname: marker-skill\n---\ntracked\n", encoding="utf-8")
    _init_git_repo(repo)

    (tmp_path / "tasks" / "hello.yaml").write_text(
        "id: hello\nname: hello\ninput_payload: say hi\nworkspace:\n  type: git_repo\n  path: repo\n",
        encoding="utf-8",
    )
    plan = make_record(tmp_path)
    record = asyncio.run(ExecutionKernel(tmp_path).run(plan))
    by_column = {result.configuration_id: result for result in record.results}

    assert by_column["a"].status.value == "error"
    assert by_column["a"].failure_mode == "SubjectError"
    assert "already contains '.claude/skills/marker-skill'" in by_column["a"].stderr_summary
    assert by_column["a"].subject_mount is None
    assert not any(
        item.kind == "subject_mount" and item.cell_id == by_column["a"].cell_id
        for item in record.evidence
    )

    assert by_column["b"].status.value == "pass"
    # The sibling shares the git_repo workspace content, so it sees the
    # tracked skill too — exactly why the mount must not overwrite it.
    assert "MOUNTED: .claude/skills/marker-skill/SKILL.md" in by_column["b"].stdout_summary
    assert MARKER not in by_column["b"].stdout_summary


def test_git_repo_diff_excludes_mounted_subject(tmp_path: Path) -> None:
    from micro_eval.models.task import WorkspaceSpec, WorkspaceType

    seed_project(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _init_git_repo(repo)
    # The agent edits a tracked file so the diff has real content.
    agent_source = (
        "from pathlib import Path\n"
        "Path('README.md').write_text('changed by agent\\n')\n"
        "print('done')\n"
    )
    config = load_config(tmp_path / "eval.yaml")
    mounted = next(spec for spec in config.configurations if spec.id == "a")
    config = config.model_copy(update={"configurations": [
        mounted.model_copy(update={
            "agent": mounted.agent.model_copy(update={
                "command": [sys.executable, "-c", agent_source],
            }),
        }),
    ]})
    tasks = load_task_paths(tmp_path / "eval.yaml", config)
    tasks[0].workspace = WorkspaceSpec(type=WorkspaceType.git_repo, path="repo")
    plan = build_run_plan(config, tasks, project_root=tmp_path)
    record = asyncio.run(ExecutionKernel(tmp_path).run(plan))

    result = next(item for item in record.results if item.configuration_id == "a")
    assert result.status.value == "pass"
    run_dir = tmp_path / ".micro-eval" / "runs" / plan.run_id
    diff_text = (run_dir / "cells" / result.cell_id / "workspace.diff").read_text(
        encoding="utf-8"
    )
    assert "README.md" in diff_text
    assert ".claude/skills/marker-skill" not in diff_text
    assert "MARKER: gro-1062-marker-a" not in diff_text
    assert result.subject_mount is not None


def test_cli_validate_and_run_end_to_end(tmp_path: Path) -> None:
    seed_project(tmp_path, echo_as_file=True)
    # The blank workspace does not contain echo.py; hand it over via a files
    # workspace so the CLI e2e matches the documented fixture pattern.
    (tmp_path / "tasks" / "hello.yaml").write_text(
        "id: hello\nname: hello\ninput_payload: say hi\nworkspace:\n"
        "  type: files\n  files: [echo.py]\n",
        encoding="utf-8",
    )

    env = dict(os.environ)
    env.pop("VIRTUAL_ENV", None)
    validate = subprocess.run(
        [sys.executable, "-m", "micro_eval.cli.main", "validate", "--config", "eval.yaml", "--format", "json"],
        cwd=tmp_path, capture_output=True, text=True, env=env,
    )
    assert validate.returncode == 0, validate.stderr
    diagnostics = json.loads(validate.stdout)
    assert diagnostics["subjects"]["a"]["relative_path"] == "skills/marker-skill"
    assert diagnostics["subjects"]["a"]["file_count"] == 2
    assert diagnostics["subjects"]["b"] is None
    assert str(tmp_path) not in json.dumps(diagnostics["subjects"])

    run = subprocess.run(
        [sys.executable, "-m", "micro_eval.cli.main", "run", "--config", "eval.yaml", "--format", "json"],
        cwd=tmp_path, capture_output=True, text=True, env=env,
    )
    assert run.returncode == 0, run.stderr
    record = json.loads(run.stdout)
    by_column = {result["configuration_id"]: result for result in record["results"]}
    assert MARKER in by_column["a"]["stdout_summary"]
    assert by_column["b"]["stdout_summary"].strip() == "MOUNTED: none"
    assert by_column["a"]["subject_mount"]["mount_path"] == ".claude/skills/marker-skill"


@pytest.mark.parametrize(
    "mutation",
    [
        ("kind", "prompt"),
        ("path", "../outside"),
        ("path", "/abs/skill"),
    ],
)
def test_cli_rejects_unsafe_declarations_before_any_workspace(
    tmp_path: Path, mutation: tuple[str, str]
) -> None:
    seed_project(tmp_path)
    field, value = mutation
    text = (tmp_path / "eval.yaml").read_text(encoding="utf-8")
    if field == "kind":
        text = text.replace("kind: skill", f"kind: {value}", 1)
    else:
        text = text.replace("path: skills/marker-skill", f"path: {value}", 1)
    (tmp_path / "eval.yaml").write_text(text, encoding="utf-8")

    env = dict(os.environ)
    env.pop("VIRTUAL_ENV", None)
    validate = subprocess.run(
        [sys.executable, "-m", "micro_eval.cli.main", "validate", "--config", "eval.yaml", "--format", "json"],
        cwd=tmp_path, capture_output=True, text=True, env=env,
    )
    assert validate.returncode == 1
    payload = json.loads(validate.stderr[validate.stderr.find("{"):])
    if field == "kind":
        assert "custom column" in payload["error"]["message"]
    else:
        assert "subject" in payload["error"]["message"]
    assert str(tmp_path) not in payload["error"]["message"]
    # Rejection happens in the plan phase: no workspace is ever created.
    workspaces = tmp_path / ".micro-eval" / "workspaces"
    assert not workspaces.exists()


def test_plan_rejects_unknown_root_before_any_workspace(tmp_path: Path) -> None:
    seed_project(tmp_path)
    text = (tmp_path / "eval.yaml").read_text(encoding="utf-8")
    (tmp_path / "eval.yaml").write_text(
        text.replace("path: skills/marker-skill", "root: other\n      path: skills/marker-skill", 1),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as excinfo:
        make_record(tmp_path)
    assert excinfo.value.reason == "subject_root_unknown"
    assert not (tmp_path / ".micro-eval" / "workspaces").exists()


def test_declared_secret_in_subject_path_rejected_before_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review finding 2: a declared secret value used as the subject path must
    # be refused before any plan or workspace exists; the CLI path rejects it
    # exactly like the Team Server path, without echoing the value.
    secret = "sk-subject-path-secret"
    monkeypatch.setenv("MICRO_EVAL_SECRET_SUBJECT", secret)
    seed_project(tmp_path)
    text = (tmp_path / "eval.yaml").read_text(encoding="utf-8")
    (tmp_path / "eval.yaml").write_text(
        text.replace("path: skills/marker-skill", f"path: skills/{secret}", 1),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as excinfo:
        make_record(tmp_path)
    assert excinfo.value.reason == "declared_secret_in_subject"
    assert secret not in str(excinfo.value)
    assert "MICRO_EVAL_SECRET_SUBJECT" in str(excinfo.value)
    assert not (tmp_path / ".micro-eval" / "workspaces").exists()

    env = dict(os.environ)
    env["MICRO_EVAL_SECRET_SUBJECT"] = secret
    env.pop("VIRTUAL_ENV", None)
    validate = subprocess.run(
        [sys.executable, "-m", "micro_eval.cli.main", "validate", "--config", "eval.yaml", "--format", "json"],
        cwd=tmp_path, capture_output=True, text=True, env=env,
    )
    assert validate.returncode == 1
    assert secret not in validate.stderr
    payload = json.loads(validate.stderr[validate.stderr.find("{"):])
    assert "MICRO_EVAL_SECRET_SUBJECT" in payload["error"]["message"]


def test_cross_column_secret_redacts_mount_evidence(tmp_path: Path) -> None:
    # Review round 6, finding 3: a secret declared in column a's agent.env
    # is a secret value for column b's mount evidence too. The secret never
    # appears in any declared path (the plan-level rejection from round 6
    # finding 2 would refuse that); it hides in b's SKILL.md frontmatter.
    seed_project(tmp_path)
    hidden = tmp_path / "skills" / "hidden-skill"
    shutil.copytree(MARKER_SKILL, hidden)
    (hidden / "SKILL.md").write_text(
        "---\nname: marker-skill\nversion: \"1.0\"\n---\n\nMARKER: gro-1062-marker-a\n",
        encoding="utf-8",
    )
    (tmp_path / "eval.yaml").write_text(
        "project_name: cross-secret\n"
        "configurations:\n"
        "  - id: a\n"
        "    name: plain\n"
        "    agent:\n"
        "      name: echo\n"
        f"      command: {json.dumps(['{python}', '-c', ECHO_SOURCE])}\n"
        "      env:\n"
        "        MICRO_EVAL_TEST_HARNESS: echo-subject\n"
        "        MICRO_EVAL_SECRET_TOKEN: marker-skill\n"
        "  - id: b\n"
        "    name: mounted\n"
        "    agent:\n"
        "      name: echo\n"
        f"      command: {json.dumps(['{python}', '-c', ECHO_SOURCE])}\n"
        "      env:\n"
        "        MICRO_EVAL_TEST_HARNESS: echo-subject\n"
        "    subject:\n"
        "      kind: skill\n"
        "      path: skills/hidden-skill\n",
        encoding="utf-8",
    )

    plan = make_record(tmp_path)
    record = asyncio.run(ExecutionKernel(tmp_path).run(plan))

    assert record.status == RunStatus.completed
    snapshot_evidence = record.same_start_snapshot.subjects["b"]
    assert snapshot_evidence is not None
    assert snapshot_evidence.name.startswith("[REDACTED:")
    assert "marker-skill" not in snapshot_evidence.model_dump_json()

    mounted = next(
        result for result in record.results if result.configuration_id == "b"
    )
    mount = mounted.subject_mount
    assert mount is not None
    assert mount.name.startswith("[REDACTED:")
    assert "marker-skill" not in mount.model_dump_json()

    run_dir = tmp_path / ".micro-eval" / "runs" / plan.run_id
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    mount_evidence = next(
        item for item in manifest["evidence"] if item["kind"] == "subject_mount"
    )
    assert "marker-skill" not in json.dumps(mount_evidence)
    assert "[REDACTED:MICRO_EVAL_SECRET_TOKEN]" in json.dumps(mount_evidence)


def test_mount_failure_error_path_redacts_redeclared_process_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review round 7: the mount-failure exception branch must use the same
    # merged, plan-wide secret table as the normal path. Reviewer scenario:
    # process MICRO_EVAL_SECRET_DUP equals a path fragment quoted by the
    # "target already exists" error, and the current column redeclares the
    # same name with another value (the old update() dropped the process
    # value and leaked it into stderr_summary).
    secret = ".claude/skills/demo"
    monkeypatch.setenv("MICRO_EVAL_SECRET_DUP", secret)
    seed_project(tmp_path)
    (tmp_path / "skills" / "demo").mkdir(parents=True)
    (tmp_path / "skills" / "demo" / "SKILL.md").write_text("---\n---\nbody\n")
    # The blank workspace would be empty; seed the clash via a files
    # workspace whose source is the project's .claude tree.
    clash = tmp_path / ".claude" / "skills" / "demo"
    clash.mkdir(parents=True)
    (clash / "SKILL.md").write_text("---\n---\ntracked\n")
    (tmp_path / "tasks" / "hello.yaml").write_text(
        "id: hello\nname: hello\ninput_payload: say hi\n"
        "workspace:\n  type: files\n  files: [.claude]\n",
        encoding="utf-8",
    )
    (tmp_path / "eval.yaml").write_text(
        "project_name: clash-secret\n"
        "configurations:\n"
        "  - id: a\n"
        "    name: mounted\n"
        "    agent:\n"
        "      name: echo\n"
        f"      command: {json.dumps(['{python}', '-c', ECHO_SOURCE])}\n"
        "      env:\n"
        "        MICRO_EVAL_TEST_HARNESS: echo-subject\n"
        "        MICRO_EVAL_SECRET_DUP: unrelated-column-value\n"
        "    subject:\n"
        "      kind: skill\n"
        "      path: skills/demo\n",
        encoding="utf-8",
    )

    plan = make_record(tmp_path)
    record = asyncio.run(ExecutionKernel(tmp_path).run(plan))
    result = next(r for r in record.results if r.configuration_id == "a")
    assert result.status.value == "error"
    assert result.failure_mode == "SubjectError"
    assert secret not in result.stderr_summary
    assert "[REDACTED:MICRO_EVAL_SECRET_DUP" in result.stderr_summary
