"""GRO-1291 acceptance: ``prompt`` and ``instructions`` subjects on Claude Code.

A fake ``claude`` on PATH echoes the argv it received, the content of the
appended-system-prompt file it was handed, and the ``./CLAUDE.md`` it sees,
as the Claude JSON ``result``. Columns: no subject / prompt / instructions on
a git_repo task whose repository already has a CLAUDE.md.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

from tests.e2e.test_component_harness import cli

FAKE_CLAUDE = """#!{python}
import json, os, sys

task = sys.stdin.read()
args = sys.argv[1:]
prompt_text = None
if "--append-system-prompt-file" in args:
    with open(args[args.index("--append-system-prompt-file") + 1], encoding="utf-8") as handle:
        prompt_text = handle.read()
claude_md = open("CLAUDE.md", encoding="utf-8").read() if os.path.exists("CLAUDE.md") else None
if os.environ.get("FAKE_CLAUDE_EDIT"):
    with open("CLAUDE.md", "a", encoding="utf-8") as handle:
        handle.write("agent edit\\n")
print(json.dumps({{
    "type": "result", "subtype": "success", "is_error": False,
    "result": json.dumps({{"argv": args, "prompt_text": prompt_text, "claude_md": claude_md}}),
    "total_cost_usd": 0.01,
}}))
"""

REPO_MD = "REPO ORIGINAL\n"
INSTR_MD = "SUBJECT INSTRUCTIONS\n"
PROMPT_MD = "SUBJECT PROMPT\n"


def _git(path: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t.com", "-c", "user.name=T", *args],
        cwd=path, check=True, capture_output=True,
    )


def _fake(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    path = bin_dir / "claude"
    path.write_text(FAKE_CLAUDE.format(python=sys.executable), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def _project(tmp_path: Path, *, repo_has_claude_md: bool = True, columns: str | None = None,
             extra_env: str = "") -> Path:
    project = tmp_path / "project"
    (project / "repo").mkdir(parents=True)
    (project / "repo" / "README.md").write_text("base\n", encoding="utf-8")
    if repo_has_claude_md:
        (project / "repo" / "CLAUDE.md").write_text(REPO_MD, encoding="utf-8")
    _git(project / "repo", "init")
    _git(project / "repo", "add", ".")
    _git(project / "repo", "commit", "-m", "init")
    (project / "subjects").mkdir()
    (project / "subjects" / "strict.md").write_text(INSTR_MD, encoding="utf-8")
    (project / "subjects" / "tone.md").write_text(PROMPT_MD, encoding="utf-8")
    (project / "tasks").mkdir()
    (project / "tasks" / "t1.yaml").write_text(
        "id: t1\nname: t1\ninput_payload: hello\nworkspace: {type: git_repo, path: repo}\n",
        encoding="utf-8",
    )
    columns = columns or (
        "  - id: none\n    role: baseline\n    harness: claude-code\n" + extra_env +
        "  - id: prompt\n    role: candidate\n    harness: claude-code\n"
        "    subject: {kind: prompt, path: subjects/tone.md}\n" + extra_env +
        "  - id: instr\n    role: candidate\n    harness: claude-code\n"
        "    subject: {kind: instructions, path: subjects/strict.md}\n" + extra_env
    )
    (project / "eval.yaml").write_text(
        f"project_name: subjects-e2e\nconfigurations:\n{columns}\ntasks:\n  - tasks/t1.yaml\n",
        encoding="utf-8",
    )
    return project


def _run(project: Path, bin_dir: Path) -> dict:
    return json.loads(cli(project, "run", "--format", "json", bin_dir=bin_dir).stdout)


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


def test_each_column_sees_its_own_subject(tmp_path: Path) -> None:
    bin_dir = _fake(tmp_path)
    project = _project(tmp_path)
    validated = json.loads(cli(project, "validate", "--format", "json", bin_dir=bin_dir).stdout)
    argv = {column["id"]: column["argv"] for column in validated["columns"]}
    # The placeholder is what plan and evidence record; no host path.
    assert argv["prompt"][-2:] == ["--append-system-prompt-file", "{subject_file}"]
    assert "--append-system-prompt-file" not in argv["none"] + argv["instr"]

    record = _run(project, bin_dir)
    none, prompt, instr = (_seen(project, record, name) for name in ("none", "prompt", "instr"))

    assert "--append-system-prompt-file" not in none["argv"]
    assert none["claude_md"] == REPO_MD
    index = prompt["argv"].index("--append-system-prompt-file")
    staged = prompt["argv"][index + 1]
    assert os.path.isabs(staged) and "{subject_file}" not in staged
    assert "/.tmp/subject/" in staged
    assert prompt["prompt_text"] == PROMPT_MD
    assert prompt["claude_md"] == REPO_MD
    assert instr["claude_md"] == INSTR_MD
    assert "--append-system-prompt-file" not in instr["argv"]
    # The staging copy is cleaned up with the cell.
    assert not os.path.exists(staged)

    manifest_text = (project / ".micro-eval" / "runs" / record["id"] / "manifest.json").read_text(
        encoding="utf-8")
    assert staged not in manifest_text and str(project) not in json.dumps(
        [result["subject_mount"] for result in record["results"]])
    # Neither the staged prompt nor the replaced file shows up in the diff.
    assert _diff(project, record, "prompt") == ""
    assert _diff(project, record, "instr") == ""


def test_replaced_instructions_are_recorded_by_digest_and_agent_edits_count(tmp_path: Path) -> None:
    import hashlib

    bin_dir = _fake(tmp_path)
    project = _project(tmp_path, extra_env="    agent: {env: {FAKE_CLAUDE_EDIT: '1'}}\n")
    record = _run(project, bin_dir)
    mount = _by_column(record)["instr"]["subject_mount"]
    assert mount["kind"] == "instructions"
    assert mount["mount_path"] == "CLAUDE.md"
    assert mount["replaced"] is True
    assert mount["replaced_sha256"] == hashlib.sha256(REPO_MD.encode()).hexdigest()
    assert REPO_MD.strip() not in json.dumps(mount)
    evidence = next(item for item in record["evidence"]
                    if item["kind"] == "subject_mount" and item["cell_id"] == _by_column(record)["instr"]["cell_id"])
    assert evidence["metadata"]["replaced"] is True
    assert evidence["metadata"]["replaced_sha256"] == mount["replaced_sha256"]

    diff = _diff(project, record, "instr")
    # Baseline is the mounted content: only the agent's own line is a change.
    assert "+agent edit" in diff
    assert "SUBJECT INSTRUCTIONS" in diff  # context line
    assert "-REPO ORIGINAL" not in diff and "+SUBJECT INSTRUCTIONS" not in diff
    # The column without a subject edits the repo's own file as usual.
    assert "+agent edit" in _diff(project, record, "none")


def test_instructions_without_an_existing_file_record_replaced_false(tmp_path: Path) -> None:
    bin_dir = _fake(tmp_path)
    project = _project(tmp_path, repo_has_claude_md=False)
    record = _run(project, bin_dir)
    mount = _by_column(record)["instr"]["subject_mount"]
    assert mount["replaced"] is False and mount["replaced_sha256"] is None
    assert _seen(project, record, "instr")["claude_md"] == INSTR_MD
    assert _seen(project, record, "none")["claude_md"] is None
    assert _diff(project, record, "instr") == ""


def test_symlinked_claude_md_is_a_cell_error_and_is_not_followed(tmp_path: Path) -> None:
    bin_dir = _fake(tmp_path)
    project = _project(tmp_path, repo_has_claude_md=False)
    outside = tmp_path / "outside.md"
    outside.write_text("OUTSIDE\n", encoding="utf-8")
    (project / "repo" / "CLAUDE.md").symlink_to(outside)
    _git(project / "repo", "add", ".")
    _git(project / "repo", "commit", "-m", "link")
    record = _run(project, bin_dir)
    by = _by_column(record)
    assert by["instr"]["status"] == "error" and by["instr"]["failure_mode"] == "SubjectError"
    assert "unsafe" in by["instr"]["stderr_summary"]
    assert by["instr"]["subject_mount"] is None
    assert outside.read_text(encoding="utf-8") == "OUTSIDE\n"
    assert by["prompt"]["status"] == "pass"


def test_unsupported_and_invalid_subjects_are_validation_errors(tmp_path: Path) -> None:
    bin_dir = _fake(tmp_path)
    project = _project(tmp_path)
    subjects = project / "subjects"

    def validate(columns: str) -> subprocess.CompletedProcess[str]:
        (project / "eval.yaml").write_text(
            f"project_name: x\nconfigurations:\n{columns}\ntasks:\n  - tasks/t1.yaml\n",
            encoding="utf-8",
        )
        return cli(project, "validate", "--format", "json", bin_dir=bin_dir, check=False)

    def column(kind: str, path: str, harness: str = "claude-code") -> str:
        return f"  - id: a\n    harness: {harness}\n    subject: {{kind: {kind}, path: {path}}}\n"

    # Custom (argv-only) column and codex-cli: fixed errors, never a silent skip.
    custom = validate(
        "  - id: a\n    harness: custom\n    agent: {name: x, command: [echo, hi]}\n"
        "    subject: {kind: prompt, path: subjects/tone.md}\n")
    assert custom.returncode != 0 and "custom column" in custom.stdout + custom.stderr
    codex = validate(column("prompt", "subjects/strict.md", "codex-cli"))
    assert codex.returncode != 0 and "does not support subject kind" in codex.stdout + codex.stderr

    (subjects / "bad.md").write_bytes(b"\xff\xfe not utf-8")
    (subjects / "dir.md").mkdir()
    (subjects / "link.md").symlink_to(subjects / "tone.md")
    for name, needle in (("bad.md", "UTF-8"), ("dir.md", "regular file"), ("link.md", "symlink"),
                         ("missing.md", "not found")):
        failed = validate(column("prompt", f"subjects/{name}"))
        assert failed.returncode != 0 and needle in failed.stdout + failed.stderr, name
    assert "SUBJECT" not in failed.stdout + failed.stderr


def test_columns_differing_only_in_a_file_subject_differ_in_the_subject_dimension(tmp_path: Path) -> None:
    bin_dir = _fake(tmp_path)
    for kind, first, second in (("prompt", "tone.md", "tone2.md"), ("instructions", "strict.md", "strict2.md")):
        (tmp_path / kind).mkdir()
        project = _project(tmp_path / kind, columns=(
            f"  - id: a\n    role: baseline\n    harness: claude-code\n"
            f"    subject: {{kind: {kind}, path: subjects/{first}}}\n"
            f"  - id: b\n    role: candidate\n    harness: claude-code\n"
            f"    subject: {{kind: {kind}, path: subjects/{second}}}\n"
        ))
        (project / "subjects" / second).write_text("a different body\n", encoding="utf-8")
        record = _run(project, bin_dir)
        assert [r["status"] for r in record["results"]] == ["pass", "pass"]
        comparability = record["decision"]["comparability"]
        assert comparability["differing_dimensions"] == ["subject"], kind
