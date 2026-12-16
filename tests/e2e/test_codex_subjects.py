"""GRO-1295 acceptance: ``skill`` and ``instructions`` subjects on codex-cli.

A fake ``codex`` on PATH reports, as the cell output, which skill directories
it can see in each place Codex reads them (``$CODEX_HOME/skills``,
``$HOME/.agents/skills``, ``./.agents/skills``), whether ``./AGENTS.md``
exists, and the modes of its isolated homes. The test plants user-level skills
and a sentinel login token in a fake operator HOME / CODEX_HOME.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests.e2e.test_component_harness import cli

FAKE_CODEX = """#!{python}
import json, os, stat, sys

args = sys.argv[1:]
out_path = args[args.index("-o") + 1]
sys.stdin.read()


def names(path):
    return sorted(os.listdir(path)) if os.path.isdir(path) else None


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else None


home = os.environ.get("HOME")
codex_home = os.environ.get("CODEX_HOME")
report = {{
    "codex_home_skills": names(os.path.join(codex_home, "skills")),
    "home_skills": names(os.path.join(home, ".agents", "skills")),
    "project_skills": names(os.path.join(".agents", "skills")),
    "agents_md": open("AGENTS.md", encoding="utf-8").read() if os.path.exists("AGENTS.md") else None,
    "home_entries": names(home),
    "home_mode": mode(home),
    "codex_home_mode": mode(codex_home),
    "auth_mode": mode(os.path.join(codex_home, "auth.json")),
    "has_auth": os.path.exists(os.path.join(codex_home, "auth.json")),
}}
def can_write(path):
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("probe")
        return True
    except OSError:
        return False


report["write_codex_home"] = can_write(os.path.join(codex_home, "session.txt"))
report["write_home"] = can_write(os.path.join(home, "probe.txt"))
report["write_operator_home"] = can_write(os.path.join(os.environ["FAKE_OPERATOR_HOME"], "probe.txt"))
try:
    with open(os.environ["FAKE_CODEX_PATHS"], "a", encoding="utf-8") as handle:
        handle.write(json.dumps([home, codex_home]) + "\\n")
except OSError:
    pass  # a sandboxed cell cannot write outside its staging, by design
print("home is " + home, file=sys.stderr)
leak = os.environ.get("FAKE_CODEX_LEAK")
if leak:
    auth_path = os.path.join(codex_home, "auth.json")
    if leak == "refresh":
        with open(auth_path, "w", encoding="utf-8") as handle:
            json.dump({{"tokens": {{"access_token": "REFRESHED-TOKEN-fedcba9876543210"}}}}, handle)
    token = json.load(open(auth_path, encoding="utf-8"))["tokens"]["access_token"]
    print("stdout token " + token)
    print("stderr token " + token, file=sys.stderr)
    with open("leaked.txt", "w", encoding="utf-8") as handle:
        handle.write("workspace token " + token + "\\n")
    report["leaked"] = token
if os.environ.get("FAKE_CODEX_REFRESH"):
    with open(os.path.join(codex_home, "auth.json"), "a", encoding="utf-8") as handle:
        handle.write(" refreshed")
with open(out_path, "w", encoding="utf-8") as handle:
    handle.write(json.dumps(report))
"""

SENTINEL = "SENTINEL-TOKEN-0123456789abcdef"
REFRESHED = "REFRESHED-TOKEN-fedcba9876543210"
AUTH_TEXT = json.dumps({"tokens": {"access_token": SENTINEL}})
REPO_AGENTS = "REPO AGENTS ORIGINAL\n"
SUBJECT_AGENTS = "SUBJECT AGENTS\n"


def _git(path: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t.com", "-c", "user.name=T", *args],
        cwd=path, check=True, capture_output=True,
    )


def _fake(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    path = bin_dir / "codex"
    path.write_text(FAKE_CODEX.format(python=sys.executable), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def _operator(tmp_path: Path, *, auth: bool = True) -> dict[str, str]:
    """A fake operator HOME / CODEX_HOME holding user-level skills and a login."""
    home = tmp_path / "op-home"
    (home / ".agents" / "skills" / "user-agents-skill").mkdir(parents=True)
    codex_home = tmp_path / "op-codex"
    (codex_home / "skills" / "user-codex-skill").mkdir(parents=True)
    if auth:
        (codex_home / "auth.json").write_text(AUTH_TEXT, encoding="utf-8")
    return {"HOME": str(home), "CODEX_HOME": str(codex_home)}


def _isolated_paths(tmp_path: Path) -> list[str]:
    lines = (tmp_path / "isolated-paths.jsonl").read_text(encoding="utf-8").splitlines()
    return [path for line in lines for path in json.loads(line)]


def _project(
    tmp_path: Path, *, refreshing: str | None = None, isolation: str = "logical",
    leaking: str | None = None,
) -> Path:
    paths_file = tmp_path / "isolated-paths.jsonl"

    def env_for(column: str) -> str:
        env = f"FAKE_CODEX_PATHS: '{paths_file}', FAKE_OPERATOR_HOME: '{tmp_path / 'op-home'}'"
        if column == refreshing:
            env += ", FAKE_CODEX_REFRESH: '1'"
        if leaking:
            env += f", FAKE_CODEX_LEAK: '{leaking}'"
        return f"    agent: {{env: {{{env}}}}}\n"

    project = tmp_path / "project"
    (project / "repo").mkdir(parents=True)
    (project / "repo" / "README.md").write_text("base\n", encoding="utf-8")
    (project / "repo" / "AGENTS.md").write_text(REPO_AGENTS, encoding="utf-8")
    _git(project / "repo", "init")
    _git(project / "repo", "add", ".")
    _git(project / "repo", "commit", "-m", "init")
    skill = project / "skills" / "marker-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: marker-skill\n---\nsay MARKER\n", encoding="utf-8")
    (project / "subjects").mkdir()
    (project / "subjects" / "agents.md").write_text(SUBJECT_AGENTS, encoding="utf-8")
    (project / "tasks").mkdir()
    (project / "tasks" / "t1.yaml").write_text(
        "id: t1\nname: t1\ninput_payload: hello\nworkspace: {type: git_repo, path: repo, isolation_level: %s}\n" % isolation,
        encoding="utf-8",
    )
    columns = (
        "  - id: none\n    role: baseline\n    harness: codex-cli\n" + env_for("none") +
        "  - id: skill\n    role: candidate\n    harness: codex-cli\n"
        "    subject: {kind: skill, path: skills/marker-skill}\n" + env_for("skill") +
        "  - id: instr\n    role: candidate\n    harness: codex-cli\n"
        "    subject: {kind: instructions, path: subjects/agents.md}\n" + env_for("instr")
    )
    (project / "eval.yaml").write_text(
        f"project_name: codex-subjects\nconfigurations:\n{columns}\ntasks:\n  - tasks/t1.yaml\n",
        encoding="utf-8",
    )
    return project


def _run(project: Path, bin_dir: Path, env: dict[str, str]) -> dict:
    return json.loads(cli(project, "run", "--format", "json", bin_dir=bin_dir, env=env).stdout)


def _by_column(record: dict) -> dict[str, dict]:
    return {result["configuration_id"]: result for result in record["results"]}


def _seen(project: Path, record: dict, column: str) -> dict:
    result = _by_column(record)[column]
    assert result["status"] == "pass", result
    cell = project / ".micro-eval" / "runs" / record["id"] / "cells" / result["cell_id"]
    return json.loads((cell / "output.txt").read_text(encoding="utf-8"))


def _diff(project: Path, record: dict, column: str) -> str:
    result = _by_column(record)[column]
    cell = project / ".micro-eval" / "runs" / record["id"] / "cells" / result["cell_id"]
    path = cell / "workspace.diff"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def test_mounted_column_sees_the_skill_and_user_level_skills_are_blocked(tmp_path: Path) -> None:
    bin_dir = _fake(tmp_path)
    operator = _operator(tmp_path)
    project = _project(tmp_path)
    record = _run(project, bin_dir, operator)
    none, skill, instr = (_seen(project, record, name) for name in ("none", "skill", "instr"))

    assert skill["project_skills"] == ["marker-skill"]
    assert none["project_skills"] is None and instr["project_skills"] is None
    # No column can see the operator's user-level skills.
    for seen in (none, skill, instr):
        assert seen["codex_home_skills"] is None
        assert seen["home_skills"] is None
        assert seen["home_entries"] == []
    # AGENTS.md: the repo's file for the others, the subject for the instr column.
    assert none["agents_md"] == REPO_AGENTS and skill["agents_md"] == REPO_AGENTS
    assert instr["agents_md"] == SUBJECT_AGENTS

    mount = _by_column(record)["instr"]["subject_mount"]
    assert mount["mount_path"] == "AGENTS.md" and mount["replaced"] is True
    assert mount["replaced_sha256"] == hashlib.sha256(REPO_AGENTS.encode()).hexdigest()
    assert _by_column(record)["skill"]["subject_mount"]["mount_path"] == ".agents/skills/marker-skill"
    # Mounted content is engine input, not an agent change.
    assert _diff(project, record, "skill") == "" and _diff(project, record, "instr") == ""
    # Untouched operator files.
    assert (Path(operator["CODEX_HOME"]) / "auth.json").read_text(encoding="utf-8") == AUTH_TEXT


def test_isolated_homes_have_private_modes_and_are_deleted(tmp_path: Path) -> None:
    bin_dir = _fake(tmp_path)
    operator = _operator(tmp_path)
    project = _project(tmp_path)
    record = _run(project, bin_dir, operator)
    seen = _seen(project, record, "none")
    assert seen["home_mode"] == 0o700 and seen["codex_home_mode"] == 0o700
    assert seen["has_auth"] is True and seen["auth_mode"] == 0o600
    paths = _isolated_paths(tmp_path)
    assert len(paths) == 6  # two homes per cell, three cells
    assert not any(path.startswith(operator["HOME"]) for path in paths)
    for path in paths:
        assert not os.path.exists(path)


def test_login_token_never_reaches_the_run_directory(tmp_path: Path) -> None:
    bin_dir = _fake(tmp_path)
    operator = _operator(tmp_path)
    project = _project(tmp_path)
    record = _run(project, bin_dir, operator)
    run_dir = project / ".micro-eval" / "runs" / record["id"]
    paths = _isolated_paths(tmp_path)
    scanned = 0
    for path in run_dir.rglob("*"):
        if path.is_file():
            scanned += 1
            body = path.read_bytes()
            assert SENTINEL.encode() not in body, path.name
            # The agent's stderr printed its isolated home; the path is redacted.
            assert not any(isolated.encode() in body for isolated in paths), path.name
    assert scanned > 0
    stderr = (run_dir / "cells" / _by_column(record)["none"]["cell_id"] / "stderr.txt").read_text(encoding="utf-8")
    assert "home is [REDACTED" in stderr
    # Nothing else under the project (staging leftovers) holds the token.
    for path in project.rglob("*"):
        if path.is_file() and ".git" not in path.parts:
            assert SENTINEL.encode() not in path.read_bytes(), path.name


def test_refreshed_login_warns_and_the_original_is_untouched(tmp_path: Path) -> None:
    bin_dir = _fake(tmp_path)
    operator = _operator(tmp_path)
    project = _project(tmp_path, refreshing="skill")
    original = Path(operator["CODEX_HOME"]) / "auth.json"
    before = original.stat()
    record = _run(project, bin_dir, operator)
    by = _by_column(record)
    refresh = [c for c in by["skill"]["snapshot_gate_result"]["caveats"] if "codex login" in c]
    assert len(refresh) == 1
    assert not any("codex login" in c for c in by["none"]["snapshot_gate_result"]["caveats"])
    assert original.read_text(encoding="utf-8") == AUTH_TEXT
    assert original.stat().st_mtime_ns == before.st_mtime_ns and original.stat().st_ino == before.st_ino


def test_every_codex_cell_states_the_isolation_caveat(tmp_path: Path) -> None:
    bin_dir = _fake(tmp_path)
    operator = _operator(tmp_path)
    project = _project(tmp_path)
    validated = cli(project, "validate", "--format", "json", bin_dir=bin_dir, env=operator)
    assert validated.stdout.count("isolated CODEX_HOME") >= 3 or validated.stderr.count("isolated CODEX_HOME") >= 3
    record = _run(project, bin_dir, operator)
    for result in record["results"]:
        assert any("isolated CODEX_HOME" in c for c in result["snapshot_gate_result"]["caveats"])


@pytest.mark.parametrize("mode", ["missing", "symlink"])
def test_missing_or_unsafe_login_runs_without_it_and_warns(tmp_path: Path, mode: str) -> None:
    bin_dir = _fake(tmp_path)
    operator = _operator(tmp_path, auth=False)
    if mode == "symlink":
        real = tmp_path / "real-auth.json"
        real.write_text(AUTH_TEXT, encoding="utf-8")
        (Path(operator["CODEX_HOME"]) / "auth.json").symlink_to(real)
    project = _project(tmp_path)
    record = _run(project, bin_dir, operator)
    seen = _seen(project, record, "none")
    assert seen["has_auth"] is False
    caveats = _by_column(record)["none"]["snapshot_gate_result"]["caveats"]
    expected = "no Codex login file was found" if mode == "missing" else "could not be read safely"
    assert sum(expected in c for c in caveats) == 1
    # Neither the warning nor any artifact echoes a path or the token.
    assert not any(operator["CODEX_HOME"] in c or SENTINEL in c for c in caveats)
    run_dir = project / ".micro-eval" / "runs" / record["id"]
    for path in run_dir.rglob("*"):
        if path.is_file():
            assert SENTINEL.encode() not in path.read_bytes()


def test_default_login_location_is_home_dot_codex(tmp_path: Path) -> None:
    bin_dir = _fake(tmp_path)
    operator = _operator(tmp_path, auth=False)
    (Path(operator["HOME"]) / ".codex").mkdir()
    (Path(operator["HOME"]) / ".codex" / "auth.json").write_text(AUTH_TEXT, encoding="utf-8")
    env = {**operator, "CODEX_HOME": ""}
    project = _project(tmp_path)
    record = _run(project, bin_dir, env)
    assert _seen(project, record, "none")["has_auth"] is True


def test_codex_cell_runs_under_os_policy_with_writable_isolated_homes(tmp_path: Path) -> None:
    from micro_eval.engine.providers.os_policy import local_os_policy_sandbox

    if local_os_policy_sandbox() is None:
        pytest.skip("no OS sandbox on this host")
    bin_dir = _fake(tmp_path)
    operator = _operator(tmp_path)
    project = _project(tmp_path, isolation="os_policy")
    record = _run(project, bin_dir, operator)
    none, skill, instr = (_seen(project, record, name) for name in ("none", "skill", "instr"))
    for seen in (none, skill, instr):
        # The sandbox grants exactly the isolated homes, nothing of the operator's.
        assert seen["write_codex_home"] is True and seen["write_home"] is True
        assert seen["write_operator_home"] is False
        assert seen["home_skills"] is None and seen["codex_home_skills"] is None
        assert seen["has_auth"] is True
    assert skill["project_skills"] == ["marker-skill"] and none["project_skills"] is None
    assert instr["agents_md"] == SUBJECT_AGENTS
    assert (Path(operator["HOME"]) / "probe.txt").exists() is False


def _every_file_body(project: Path, record: dict, cli_json: str) -> list[tuple[str, bytes]]:
    bodies = [("cli-json", cli_json.encode())]
    for path in (project / ".micro-eval").rglob("*"):
        if path.is_file():
            bodies.append((str(path.relative_to(project)), path.read_bytes()))
    return bodies


@pytest.mark.parametrize("leak", ["copy", "refresh"])
def test_token_printed_by_the_agent_is_redacted_everywhere(tmp_path: Path, leak: str) -> None:
    bin_dir = _fake(tmp_path)
    operator = _operator(tmp_path)
    project = _project(tmp_path, leaking=leak)
    completed = cli(project, "run", "--format", "json", bin_dir=bin_dir, env=operator)
    record = json.loads(completed.stdout)
    paths = _isolated_paths(tmp_path)
    secrets = [SENTINEL, REFRESHED] if leak == "refresh" else [SENTINEL]
    bodies = _every_file_body(project, record, completed.stdout)
    scanned = {name.rsplit("/", 1)[-1] for name, _ in bodies}
    # The leak really reached each channel before redaction.
    assert {"stdout.txt", "stderr.txt", "output.txt", "workspace.diff", "result.json"} <= scanned
    for name, body in bodies:
        for secret in secrets:
            assert secret.encode() not in body, (name, secret)
        assert not any(path.encode() in body for path in paths), name
    diff = _diff(project, record, "none")
    assert "workspace token" in diff and "[REDACTED:MICRO_EVAL_ISOLATED_CODEX_AUTH]" in diff


@pytest.mark.parametrize("kind", ["lifecycle", "kernel", "kernel-refresh"])
def test_exception_paths_redact_the_isolated_values(tmp_path: Path, monkeypatch, kind: str) -> None:
    """The lifecycle exception branch and the kernel failure path both mask the homes.

    ``kernel-refresh``: the agent rewrote the login copy before failing; the
    kernel builds its failure result after staging is deleted, so the
    refreshed token must have been read before cleanup.
    """
    import asyncio

    from micro_eval.config.loader import load_config, load_task_paths
    from micro_eval.config.planner import build_run_plan
    from micro_eval.engine import adapter as adapter_module
    from micro_eval.engine.kernel import ExecutionKernel

    bin_dir = _fake(tmp_path)
    operator = _operator(tmp_path)
    project = _project(tmp_path)
    monkeypatch.setenv("CODEX_HOME", operator["CODEX_HOME"])
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    seen_paths: list[str] = []

    async def invoke(self, **kwargs):
        auth = kwargs["execution_context"].isolated_homes.codex_home / "auth.json"
        seen_paths.append(str(auth))
        message = f"boom {auth} {SENTINEL}"
        if kind == "kernel-refresh":
            auth.write_text(json.dumps({"tokens": {"access_token": REFRESHED}}), encoding="utf-8")
            message += f" {REFRESHED}"
        if kind == "lifecycle":
            raise adapter_module.AdapterError(message)
        raise RuntimeError(message)

    monkeypatch.setattr(adapter_module.AgentAdapter, "invoke", invoke)
    config_path = project / "eval.yaml"
    config = load_config(config_path)
    tasks = load_task_paths(config_path, config)
    plan = build_run_plan(config, tasks, max_concurrency=1, project_root=project)
    record = asyncio.run(ExecutionKernel(project).run(plan))

    assert len(record.results) == 3 and seen_paths
    expected = "AdapterError" if kind == "lifecycle" else "kernel_error:RuntimeError"
    assert {r.failure_mode for r in record.results} == {expected}
    blob = record.model_dump_json().encode()
    for path in (project / ".micro-eval").rglob("*"):
        if path.is_file():
            blob += path.read_bytes()
    assert SENTINEL.encode() not in blob and REFRESHED.encode() not in blob
    assert not any(path.encode() in blob for path in seen_paths)
    assert b"codex-home" not in blob
