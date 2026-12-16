"""GRO-1296 acceptance: mount rules of a ``harness: custom`` column through the CLI.

A fake agent program (``agent.py`` in the project) is the user's own program:
it reads the subject at the location the column declares and prints what it
saw. One case per mount kind (skill / instructions / prompt), the refusals
(rule missing, ``mount`` on a catalog harness, unsafe or symlinked targets,
misplaced ``{subject_file}``), and a regression that an argv-only legacy
project mounts exactly as before.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from tests.e2e.test_component_harness import cli

AGENT = """\
import json, os, sys

mode = sys.argv[1]
sys.stdin.read()
seen = {"mode": mode, "argv": sys.argv[2:]}
if mode == "skill":
    seen["skill_md"] = open(os.path.join(sys.argv[2], "demo", "SKILL.md"), encoding="utf-8").read()
elif mode == "instructions":
    seen["file"] = open(sys.argv[2], encoding="utf-8").read()
elif mode == "append":
    with open(sys.argv[2], "a", encoding="utf-8") as handle:
        handle.write("AGENT LINE\\n")
elif mode == "prompt":
    path = sys.argv[3]
    seen["prompt_path"] = path
    seen["prompt_text"] = open(path, encoding="utf-8").read()
    seen["prompt_in_workspace"] = os.path.realpath(path).startswith(os.path.realpath(os.getcwd()) + os.sep)
elif mode == "none":
    seen["agent_dir_exists"] = os.path.exists(".agent")
print(json.dumps(seen))
"""

SKILL_MD = "---\nname: demo\ndescription: demo skill\n---\nSKILL BODY\n"
INSTR_MD = "SUBJECT INSTRUCTIONS\n"
PROMPT_MD = "SUBJECT PROMPT\n"


def _agent_command(project: Path, *args: str) -> str:
    return json.dumps(["{python}", str(project / "agent.py"), *args])


def _project(tmp_path: Path, columns: str | None = None, *, workspace: str = "{type: blank}") -> Path:
    project = tmp_path / "project"
    (project / "tasks").mkdir(parents=True)
    (project / "skills" / "demo").mkdir(parents=True)
    (project / "skills" / "demo" / "SKILL.md").write_text(SKILL_MD, encoding="utf-8")
    (project / "subjects").mkdir()
    (project / "subjects" / "strict.md").write_text(INSTR_MD, encoding="utf-8")
    (project / "subjects" / "tone.md").write_text(PROMPT_MD, encoding="utf-8")
    (project / "agent.py").write_text(AGENT, encoding="utf-8")
    (project / "tasks" / "t1.yaml").write_text(
        f"id: t1\nname: t1\ninput_payload: hello\nworkspace: {workspace}\n", encoding="utf-8",
    )
    columns = columns or (
        "  - id: base\n    role: baseline\n    harness: custom\n"
        f"    agent: {{name: base, command: {_agent_command(project, 'none')}}}\n"
        "  - id: skill\n    role: candidate\n    harness: custom\n"
        f"    agent: {{name: skill, command: {_agent_command(project, 'skill', '.agent/skills')}}}\n"
        "    subject: {kind: skill, path: skills/demo}\n"
        "    mount: {skill: {target_dir: .agent/skills}}\n"
        "  - id: instr\n    role: candidate\n    harness: custom\n"
        f"    agent: {{name: instr, command: {_agent_command(project, 'instructions', 'docs-AGENT.md')}}}\n"
        "    subject: {kind: instructions, path: subjects/strict.md}\n"
        "    mount: {instructions: {target_file: docs-AGENT.md}}\n"
        "  - id: prompt\n    role: candidate\n    harness: custom\n"
        f"    agent: {{name: prompt, command: {_agent_command(project, 'prompt', '--prompt-file', '{subject_file}')}}}\n"
        "    subject: {kind: prompt, path: subjects/tone.md}\n"
        "    mount: {prompt: {}}\n"
    )
    _write_eval(project, columns)
    return project


def _write_eval(project: Path, columns: str) -> None:
    (project / "eval.yaml").write_text(
        f"project_name: custom-mount\nconfigurations:\n{columns}\ntasks:\n  - tasks/t1.yaml\n",
        encoding="utf-8",
    )


def _run(project: Path) -> dict:
    return json.loads(cli(project, "run", "--format", "json").stdout)


def _by_column(record: dict) -> dict[str, dict]:
    return {result["configuration_id"]: result for result in record["results"]}


def _raw(project: Path, record: dict, column: str) -> str:
    result = _by_column(record)[column]
    assert result["status"] == "pass", result
    cell = project / ".micro-eval" / "runs" / record["id"] / "cells" / result["cell_id"]
    return (cell / "output.txt").read_text(encoding="utf-8")


def _seen(project: Path, record: dict, column: str) -> dict:
    return json.loads(_raw(project, record, column))


def _validate(project: Path, columns: str) -> subprocess.CompletedProcess[str]:
    _write_eval(project, columns)
    return cli(project, "validate", "--format", "json", check=False)


def _git(path: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t.com", "-c", "user.name=T", *args],
        cwd=path, check=True, capture_output=True,
    )


def test_each_mount_kind_is_read_at_its_declared_location(tmp_path: Path) -> None:
    project = _project(tmp_path)
    validated = json.loads(cli(project, "validate", "--format", "json").stdout)
    assert validated["warnings"] == [] and len(validated["columns"]) == 4
    record = _run(project)
    assert [r["status"] for r in record["results"]] == ["pass"] * 4

    base, skill, instr, prompt = (_seen(project, record, name) for name in ("base", "skill", "instr", "prompt"))
    assert base["agent_dir_exists"] is False
    assert skill["skill_md"] == SKILL_MD
    assert instr["file"] == INSTR_MD
    # prompt: the whole argv element {subject_file} became the staged path,
    # which is private staging and not part of the workspace.
    assert prompt["argv"][0] == "--prompt-file"
    assert os.path.isabs(prompt["prompt_path"]) and "{subject_file}" not in prompt["prompt_path"]
    assert "/.tmp/subject/" in prompt["prompt_path"]
    assert prompt["prompt_text"] == PROMPT_MD
    assert prompt["prompt_in_workspace"] is False
    assert not os.path.exists(prompt["prompt_path"])  # cleaned up with the cell

    mounts = {name: _by_column(record)[name]["subject_mount"] for name in ("skill", "instr", "prompt")}
    assert mounts["skill"]["mount_path"] == ".agent/skills/demo"
    assert mounts["instr"]["mount_path"] == "docs-AGENT.md" and mounts["instr"]["replaced"] is False
    assert mounts["prompt"]["mount_path"] == "staging:.tmp/subject/prompt.md"

    # Manifest and mount evidence never carry the staged host path (the agent's own stdout may).
    run_dir = project / ".micro-eval" / "runs" / record["id"]
    manifest_text = (run_dir / "manifest.json").read_text(encoding="utf-8")
    assert prompt["prompt_path"] not in manifest_text
    assert prompt["prompt_path"] not in json.dumps(
        [item for item in record["evidence"] if item["kind"] == "subject_mount"])
    assert str(project) not in json.dumps(mounts)
    # The declared rules separate the columns' harness setup, subjects differ.
    digests = record["same_start_snapshot"]["dimension_digests"]
    assert digests["skill"]["harness"] != digests["base"]["harness"]
    assert len({digests[name]["subject"] for name in ("skill", "instr", "prompt")}) == 3


def test_instructions_replace_an_existing_file_of_the_repository(tmp_path: Path) -> None:
    repo_columns = (
        "  - id: instr\n    harness: custom\n"
        "    agent: {name: instr, command: __CMD__}\n"
        "    subject: {kind: instructions, path: subjects/strict.md}\n"
        "    mount: {instructions: {target_file: AGENT.md}}\n"
    )
    project = _project(tmp_path, workspace="{type: git_repo, path: repo}")
    (project / "repo").mkdir()
    (project / "repo" / "AGENT.md").write_text("REPO ORIGINAL\n", encoding="utf-8")
    _git(project / "repo", "init")
    _git(project / "repo", "add", ".")
    _git(project / "repo", "commit", "-m", "init")
    _write_eval(project, repo_columns.replace("__CMD__", _agent_command(project, "instructions", "AGENT.md")))
    record = _run(project)
    assert _seen(project, record, "instr")["file"] == INSTR_MD
    mount = _by_column(record)["instr"]["subject_mount"]
    assert mount["replaced"] is True and len(mount["replaced_sha256"]) == 64
    assert "REPO ORIGINAL" not in json.dumps(mount)


def test_nested_instructions_target_keeps_the_agent_diff(tmp_path: Path) -> None:
    columns = (
        "  - id: instr\n    harness: custom\n"
        f"    agent: {{name: instr, command: __CMD__}}\n"
        "    subject: {kind: instructions, path: subjects/strict.md}\n"
        "    mount: {instructions: {target_file: docs/AGENT.md}}\n"
    )
    project = _project(tmp_path, workspace="{type: git_repo, path: repo}")
    (project / "repo" / "docs").mkdir(parents=True)
    (project / "repo" / "docs" / "AGENT.md").write_text("REPO ORIGINAL\n", encoding="utf-8")
    _git(project / "repo", "init")
    _git(project / "repo", "add", ".")
    _git(project / "repo", "commit", "-m", "init")
    _write_eval(project, columns.replace("__CMD__", _agent_command(project, "append", "docs/AGENT.md")))
    record = _run(project)
    result = _by_column(record)["instr"]
    assert result["status"] == "pass", result
    assert result["subject_mount"]["mount_path"] == "docs/AGENT.md" and result["subject_mount"]["replaced"] is True
    cell = project / ".micro-eval" / "runs" / record["id"] / "cells" / result["cell_id"]
    diff = (cell / "workspace.diff").read_text(encoding="utf-8")
    added = [line for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")]
    removed = [line for line in diff.splitlines() if line.startswith("-") and not line.startswith("---")]
    # Only the agent's own line is the change; the mounted content is the baseline.
    assert added == ["+AGENT LINE"] and removed == []
    assert "observation_unavailable" not in json.dumps(record)


def test_missing_rule_and_misplaced_mount_are_validation_errors(tmp_path: Path) -> None:
    project = _project(tmp_path)
    command = _agent_command(project, "none")

    def custom(subject: str, mount: str = "", command: str = command) -> str:
        return (f"  - id: a\n    harness: custom\n    agent: {{name: a, command: {command}}}\n"
                f"    subject: {subject}\n{mount}")

    skill = "{kind: skill, path: skills/demo}"
    for subject, kind in ((skill, "skill"), ("{kind: instructions, path: subjects/strict.md}", "instructions"),
                          ("{kind: prompt, path: subjects/tone.md}", "prompt")):
        failed = _validate(project, custom(subject))
        assert failed.returncode != 0
        assert f"needs a mount rule; declare mount.{kind}" in failed.stdout + failed.stderr
    # A rule for another kind does not satisfy the subject's kind.
    failed = _validate(project, custom(skill, "    mount: {instructions: {target_file: A.md}}\n"))
    assert failed.returncode != 0 and "declare mount.skill" in failed.stdout + failed.stderr

    # ``mount`` belongs to custom columns only.
    failed = _validate(project, "  - id: a\n    harness: echo\n    mount: {skill: {target_dir: .agent/skills}}\n")
    assert failed.returncode != 0
    assert "mount is only allowed for harness: custom" in failed.stdout + failed.stderr

    # Unknown keys are refused without being echoed.
    failed = _validate(project, custom(skill, "    mount: {skill: {target_dir: .a, sneaky: 1}}\n"))
    assert failed.returncode != 0 and "unknown field" in failed.stdout + failed.stderr
    assert "sneaky" not in failed.stdout + failed.stderr

    # A prompt rule needs the placeholder as a whole argument; a column may not use it without one.
    failed = _validate(project, custom("{kind: prompt, path: subjects/tone.md}", "    mount: {prompt: {}}\n"))
    assert failed.returncode != 0 and "mount.prompt requires agent.command" in failed.stdout + failed.stderr
    glued = json.dumps(["{python}", "x.py", "--p={subject_file}"])
    failed = _validate(project, custom("{kind: prompt, path: subjects/tone.md}", "    mount: {prompt: {}}\n", glued))
    assert failed.returncode != 0 and "only as a whole argument" in failed.stdout + failed.stderr
    bare = json.dumps(["{python}", "x.py", "{subject_file}"])
    failed = _validate(project, custom(skill, "    mount: {skill: {target_dir: .agent/skills}}\n", bare))
    assert failed.returncode != 0 and "does not declare a prompt subject" in failed.stdout + failed.stderr
    failed = _validate(project, f"  - id: a\n    harness: custom\n    agent: {{name: a, command: {bare}}}\n")
    assert failed.returncode != 0 and "does not declare a prompt subject" in failed.stdout + failed.stderr


def test_target_paths_out_of_bounds_are_refused(tmp_path: Path) -> None:
    project = _project(tmp_path)
    command = _agent_command(project, "none")
    for key, subject in (("skill: {target_dir", "{kind: skill, path: skills/demo}"),
                         ("instructions: {target_file", "{kind: instructions, path: subjects/strict.md}")):
        for bad in ("../outside", "/abs/dir", "a/../b", "a//b", ".agents/skills", ".git/hooks", ".codex/x", "~/x"):
            failed = _validate(project, (
                f"  - id: a\n    harness: custom\n    agent: {{name: a, command: {command}}}\n"
                f"    subject: {subject}\n    mount: {{{key}: '{bad}'}}}}\n"
            ))
            assert failed.returncode != 0, (key, bad)
            assert bad not in failed.stdout + failed.stderr or bad in (".agents/skills", ".git/hooks", ".codex/x"), bad


def test_a_symlinked_target_is_a_cell_error_and_is_not_followed(tmp_path: Path) -> None:
    project = _project(tmp_path, workspace="{type: git_repo, path: repo}")
    outside = tmp_path / "outside"
    outside.mkdir()
    (project / "repo").mkdir()
    (project / "repo" / "README.md").write_text("base\n", encoding="utf-8")
    (project / "repo" / ".agent").symlink_to(outside)
    (project / "repo" / "AGENT.md").symlink_to(outside / "x.md")
    (outside / "x.md").write_text("OUTSIDE\n", encoding="utf-8")
    _git(project / "repo", "init")
    _git(project / "repo", "add", ".")
    _git(project / "repo", "commit", "-m", "init")
    columns = (
        "  - id: skill\n    harness: custom\n"
        f"    agent: {{name: s, command: {_agent_command(project, 'none')}}}\n"
        "    subject: {kind: skill, path: skills/demo}\n    mount: {skill: {target_dir: .agent/skills}}\n"
        "  - id: instr\n    harness: custom\n"
        f"    agent: {{name: i, command: {_agent_command(project, 'none')}}}\n"
        "    subject: {kind: instructions, path: subjects/strict.md}\n    mount: {instructions: {target_file: AGENT.md}}\n"
    )
    _write_eval(project, columns)
    record = _run(project)
    by = _by_column(record)
    for name in ("skill", "instr"):
        assert by[name]["status"] == "error" and by[name]["failure_mode"] == "SubjectError", name
        assert "unsafe" in by[name]["stderr_summary"] and by[name]["subject_mount"] is None
    assert list(outside.iterdir()) == [outside / "x.md"]
    assert (outside / "x.md").read_text(encoding="utf-8") == "OUTSIDE\n"


# ---------------------------------------------------------------------------
# Legacy argv-only projects mount exactly as before
# ---------------------------------------------------------------------------

LEGACY_ECHO = Path(__file__).resolve().parents[1] / "fixtures" / "echo-subject-agent.py"


def _legacy_project(tmp_path: Path, mount_line: str) -> Path:
    project = _project(tmp_path, columns="  - id: x\n    harness: custom\n    agent: {name: x, command: [true]}\n")
    (project / "echo.py").write_text(LEGACY_ECHO.read_text(encoding="utf-8"), encoding="utf-8")
    _write_legacy_eval(project, mount_line)
    return project


def _write_legacy_eval(project: Path, mount_line: str) -> None:
    echo = json.dumps(["{python}", str(project / "echo.py")])
    _write_eval(project, (
        f"  - id: base\n    role: baseline\n    agent: {{name: echo, command: {echo}}}\n"
        f"  - id: cand\n    role: candidate\n"
        f"    agent: {{name: echo, command: {echo}}}\n"
        "    subject: {kind: skill, path: skills/demo}\n" + mount_line
    ))


def test_legacy_column_mounts_as_before_with_or_without_the_explicit_rule(tmp_path: Path) -> None:
    results = {}
    # One project, rewritten between runs: the digests include the command,
    # which names the project path.
    project = _legacy_project(tmp_path, "")
    for name, mount_line in (("implicit", ""),
                             ("explicit", "    mount: {skill: {target_dir: .claude/skills}}\n")):
        _write_legacy_eval(project, mount_line)
        validated = json.loads(cli(project, "validate", "--format", "json").stdout)
        record = _run(project)
        by = _by_column(record)
        assert [r["status"] for r in record["results"]] == ["pass", "pass"]
        output = _raw(project, record, "cand")
        results[name] = {
            "mount": by["cand"]["subject_mount"],
            "output": output,
            "warnings": validated["warnings"],
            "digests": record["same_start_snapshot"]["dimension_digests"],
            "config_hash": record["same_start_snapshot"]["config_hash"] is not None,
        }
    implicit, explicit = results["implicit"], results["explicit"]
    # Byte-identical behaviour: mount path, evidence digest, agent output,
    # the I9.1 transition warning, and every per-dimension digest.
    assert implicit["mount"]["mount_path"] == ".claude/skills/demo"
    assert implicit["mount"] == explicit["mount"]
    assert implicit["digests"] == explicit["digests"]
    assert implicit["warnings"] == explicit["warnings"]
    assert any("subject is mounted at .claude/skills/demo/ (Claude Code rule)" in w
               for w in implicit["warnings"])
    assert implicit["output"] == explicit["output"]


def test_legacy_columns_still_reject_prompt_and_instructions(tmp_path: Path) -> None:
    project = _legacy_project(tmp_path, "")
    command = _agent_command(project, "none")
    for subject in ("{kind: prompt, path: subjects/tone.md}", "{kind: instructions, path: subjects/strict.md}"):
        failed = _validate(project, f"  - id: a\n    agent: {{name: a, command: {command}}}\n    subject: {subject}\n")
        assert failed.returncode != 0
        assert "is not supported on a custom column; only 'skill' is supported there" in failed.stdout + failed.stderr
    # A legacy column that declares ``mount`` follows that declaration, not the implicit rule.
    failed = _validate(project, (
        f"  - id: a\n    agent: {{name: a, command: {command}}}\n"
        "    subject: {kind: skill, path: skills/demo}\n    mount: {instructions: {target_file: A.md}}\n"))
    assert failed.returncode != 0 and "declare mount.skill" in failed.stdout + failed.stderr
