"""GRO-1289 acceptance: a ``harness: codex-cli`` column through the real CLI.

A fake ``codex`` on PATH checks the exact argv it receives (it exits non-zero
with a message when the argv is wrong), reads the prompt from stdin and writes
the answer to the ``-o`` file. Nothing here needs the real Codex or a network.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

from tests.e2e.test_component_harness import cli, seed

FAKE_CODEX = """#!{python}
import os, sys

expected = ["exec", "-c", 'approval_policy="never"', "-s", "{sandbox}", "--skip-git-repo-check",
            "--ephemeral", "--color", "never", "-o", None, "-"]
args = sys.argv[1:]
if len(args) != len(expected):
    sys.stderr.write("unexpected argv: %r\\n" % (args,))
    sys.exit(64)
for position, (got, want) in enumerate(zip(args, expected)):
    if want is not None and got != want:
        sys.stderr.write("argv[%d] is %r, expected %r\\n" % (position, got, want))
        sys.exit(64)
out_path = args[10]
if "{{output_file}}" in out_path or not os.path.isabs(out_path):
    sys.stderr.write("-o is not a resolved absolute path: %r\\n" % (out_path,))
    sys.exit(65)
prompt = sys.stdin.read()
sys.stdout.write("session chatter that is not the answer\\n")
if os.environ.get("FAKE_CODEX_MODE") != "no_output_file":
    with open(out_path, "w") as handle:
        handle.write("fixed: " + prompt + (" token=" + os.environ.get("MICRO_EVAL_SECRET_TOKEN", "")
                                           if os.environ.get("MICRO_EVAL_SECRET_TOKEN") else ""))
"""


def _fake_codex(tmp_path: Path, sandbox: str = "workspace-write") -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    path = bin_dir / "codex"
    path.write_text(FAKE_CODEX.format(python=sys.executable, sandbox=sandbox), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def _project(tmp_path: Path, columns: str) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    seed(project, columns)
    return project


def test_codex_column_runs_and_the_output_file_is_the_cell_output(tmp_path: Path) -> None:
    bin_dir = _fake_codex(tmp_path)
    project = _project(tmp_path, "  - id: only\n    role: baseline\n    harness: codex-cli\n")

    validated = json.loads(cli(project, "validate", "--format", "json", bin_dir=bin_dir).stdout)
    column = validated["columns"][0]
    assert column["harness"] == "codex-cli" and column["params"] == {"sandbox": "workspace-write"}
    assert column["argv"][0:2] == ["codex", "exec"] and column["argv"][-1] == "-"

    record = json.loads(cli(project, "run", "--format", "json", bin_dir=bin_dir).stdout)
    result = record["results"][0]
    assert result["status"] == "pass", result
    assert result["output_summary"] == "fixed: hello"
    run_dir = project / ".micro-eval" / "runs" / record["id"]
    cell_dir = run_dir / "cells" / result["cell_id"]
    assert (cell_dir / "output.txt").read_text(encoding="utf-8") == "fixed: hello"
    # The chatter on stdout is kept as stdout evidence, not as the answer.
    assert "session chatter" in (cell_dir / "stdout.txt").read_text(encoding="utf-8")
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["derived_argv"]["only"] == column["argv"]
    # Codex reports no cost in v1.
    assert record["traces"][0]["cost"]["source"] == "unavailable"
    assert record["traces"][0]["cost"]["amount"] is None


def test_sandbox_param_reaches_the_argv_and_model_is_one_bound_element(tmp_path: Path) -> None:
    bin_dir = _fake_codex(tmp_path, sandbox="read-only")
    project = _project(tmp_path, "  - id: only\n    harness: codex-cli\n    params: {sandbox: read-only}\n")
    record = json.loads(cli(project, "run", "--format", "json", bin_dir=bin_dir).stdout)
    assert record["results"][0]["status"] == "pass"

    other = tmp_path / "other"
    other.mkdir()
    seed(other, "  - id: only\n    harness: codex-cli\n    model: gpt-x\n")
    validated = json.loads(cli(other, "validate", "--format", "json", bin_dir=bin_dir).stdout)
    assert "--model=gpt-x" in validated["columns"][0]["argv"]


def test_columns_that_differ_in_sandbox_differ_in_params_only(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # A permissive fake: this test is about comparability, not argv shape.
    (bin_dir / "codex").write_text(
        f"#!{sys.executable}\nimport sys\nargs = sys.argv[1:]\n"
        "open(args[args.index('-o') + 1], 'w').write('fixed: ' + sys.stdin.read())\n",
        encoding="utf-8",
    )
    (bin_dir / "codex").chmod(0o755)
    project = _project(
        tmp_path,
        "  - id: a\n    role: baseline\n    harness: codex-cli\n    params: {sandbox: read-only}\n"
        "  - id: b\n    role: candidate\n    harness: codex-cli\n    params: {sandbox: workspace-write}\n",
    )
    record = json.loads(cli(project, "run", "--format", "json", bin_dir=bin_dir).stdout)
    assert [r["status"] for r in record["results"]] == ["pass", "pass"]
    assert record["decision"]["comparability"]["differing_dimensions"] == ["params"]


def test_missing_output_file_is_an_error_cell(tmp_path: Path) -> None:
    bin_dir = _fake_codex(tmp_path)
    project = _project(
        tmp_path, "  - id: only\n    harness: codex-cli\n    agent: {env: {FAKE_CODEX_MODE: no_output_file}}\n",
    )
    record = json.loads(cli(project, "run", "--format", "json", bin_dir=bin_dir).stdout)
    result = record["results"][0]
    assert result["status"] == "error" and result["failure_mode"] == "output_file_missing"


def test_output_file_is_redacted(tmp_path: Path) -> None:
    bin_dir = _fake_codex(tmp_path)
    project = _project(
        tmp_path,
        "  - id: only\n    harness: codex-cli\n    agent: {required_secrets: [MICRO_EVAL_SECRET_TOKEN]}\n",
    )
    secret = "sk-live-codex-98765"
    record = json.loads(
        cli(project, "run", "--format", "json", bin_dir=bin_dir, env={"MICRO_EVAL_SECRET_TOKEN": secret}).stdout
    )
    run_dir = project / ".micro-eval" / "runs" / record["id"]
    for path in run_dir.rglob("*"):
        if path.is_file():
            assert secret not in path.read_text(encoding="utf-8", errors="replace"), path.name
    assert "[REDACTED:MICRO_EVAL_SECRET_TOKEN]" in record["results"][0]["output_summary"]


def test_prompt_subject_on_a_codex_column_fails_validation(tmp_path: Path) -> None:
    project = _project(
        tmp_path,
        "  - id: only\n    harness: codex-cli\n    subject: {kind: prompt, path: subjects/p.md}\n",
    )
    (project / "subjects").mkdir()
    (project / "subjects" / "p.md").write_text("be terse\n", encoding="utf-8")
    result = cli(project, "validate", "--format", "json", check=False)
    assert result.returncode == 1
    assert "harness codex-cli does not support subject kind 'prompt'" in result.stderr
