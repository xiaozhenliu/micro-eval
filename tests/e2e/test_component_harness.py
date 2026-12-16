"""GRO-1285 acceptance: component-style columns through the real CLI.

A fake ``claude`` executable on PATH stands in for Claude Code. The derived
argv in the manifest must equal what ``validate`` prints, the fake's JSON
``result`` becomes the cell output, and the raw JSON is a separate redacted
artifact. Argv-style projects keep working unchanged.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

GOLDEN = Path(__file__).resolve().parents[1] / "contract" / "golden" / "harness-catalog.json"

FAKE_CLAUDE = """#!{python}
import json, os, sys

task = sys.stdin.read()
mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
secret = os.environ.get("MICRO_EVAL_SECRET_TOKEN", "")
if mode == "plain":
    sys.stdout.write("not json: " + task)
    sys.exit(0)
print(json.dumps({{
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "fixed: " + task + (" token=" + secret if secret else ""),
    "total_cost_usd": 0.0123,
    "note": secret,
    "argv": sys.argv[1:],
    "pad": [0] * int(os.environ.get("FAKE_CLAUDE_PAD", "0")),
}}))
"""


def make_fake_claude(bin_dir: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    path = bin_dir / "claude"
    path.write_text(FAKE_CLAUDE.format(python=sys.executable), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def seed(root: Path, columns: str, task_extra: str = "", tail: str = "") -> None:
    (root / "tasks").mkdir(parents=True, exist_ok=True)
    (root / "tasks" / "t1.yaml").write_text(
        "id: t1\nname: t1\ninput_payload: hello\nworkspace: {type: blank}\n"
        f"expectations:\n  - type: contains\n    stream: output\n    value: \"fixed: hello\"\n{task_extra}",
        encoding="utf-8",
    )
    (root / "eval.yaml").write_text(
        f"project_name: component-e2e\nconfigurations:\n{columns}\ntasks:\n  - tasks/t1.yaml\n{tail}",
        encoding="utf-8",
    )


def cli(root: Path, *args: str, bin_dir: Path | None = None, env: dict[str, str] | None = None,
        check: bool = True) -> subprocess.CompletedProcess[str]:
    full_env = {**os.environ, **(env or {})}
    if bin_dir is not None:
        full_env["PATH"] = f"{bin_dir}{os.pathsep}{full_env['PATH']}"
    return subprocess.run(
        [sys.executable, "-m", "micro_eval.cli.main", *args],
        cwd=root, capture_output=True, text=True, env=full_env, check=check,
    )


COLUMNS = """\
  - id: base
    role: baseline
    harness: claude-code
    model: sonnet
    params: {max_turns: 4, allowed_tools: [WebSearch]}
  - id: cand
    role: candidate
    harness: claude-code
    model: opus
    params: {max_turns: 4, allowed_tools: [WebSearch]}
"""


def test_component_columns_run_end_to_end(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    make_fake_claude(bin_dir)
    project = tmp_path / "project"
    project.mkdir()
    seed(project, COLUMNS)

    validated = json.loads(cli(project, "validate", "--format", "json", bin_dir=bin_dir).stdout)
    columns = {column["id"]: column for column in validated["columns"]}
    assert columns["base"]["harness"] == "claude-code"
    assert columns["base"]["params"] == {"max_turns": 4, "permission_mode": "acceptEdits", "allowed_tools": ["WebSearch"]}
    assert "--model=sonnet" in columns["base"]["argv"] and "--model=opus" in columns["cand"]["argv"]

    record = json.loads(cli(project, "run", "--format", "json", bin_dir=bin_dir).stdout)
    run_dir = project / ".micro-eval" / "runs" / record["id"]

    # The manifest records exactly the argv validate printed.
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["derived_argv"] == {key: column["argv"] for key, column in columns.items()}

    # The fake claude received that argv, and its JSON result is the cell output.
    for result in record["results"]:
        assert result["status"] == "pass", result
        assert result["output_summary"] == "fixed: hello"
        cell_dir = run_dir / "cells" / result["cell_id"]
        raw = json.loads((cell_dir / "harness-output.json").read_text(encoding="utf-8"))
        assert raw["total_cost_usd"] == 0.0123
        assert raw["argv"] == columns[result["configuration_id"]]["argv"][1:]
        assert (cell_dir / "output.txt").read_text(encoding="utf-8") == "fixed: hello"
        kinds = {a["kind"] for a in manifest["artifacts"] if a["artifact_id"].startswith(result["cell_id"])}
        assert {"stdout", "output", "harness_output"} <= kinds

    # Models differ and nothing else: one dimension, a usable conclusion.
    comparability = record["decision"]["comparability"]
    assert comparability["status"] == "comparable"
    assert comparability["differing_dimensions"] == ["model"]


def test_params_only_difference_is_the_params_dimension(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    make_fake_claude(bin_dir)
    project = tmp_path / "project"
    project.mkdir()
    seed(project, COLUMNS.replace("model: opus", "model: sonnet").replace(
        "params: {max_turns: 4, allowed_tools: [WebSearch]}\n  - id: cand", "params: {max_turns: 4}\n  - id: cand", 1,
    ))
    record = json.loads(cli(project, "run", "--format", "json", bin_dir=bin_dir).stdout)
    assert record["decision"]["comparability"]["differing_dimensions"] == ["params"]


def test_validate_prints_the_derived_argv(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    seed(project, COLUMNS)
    text = cli(project, "validate").stdout
    assert "--setting-sources" in text and "--model=sonnet" in text


def test_raw_json_artifact_and_output_are_redacted(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    make_fake_claude(bin_dir)
    project = tmp_path / "project"
    project.mkdir()
    seed(
        project,
        "  - id: only\n    harness: claude-code\n    agent: {required_secrets: [MICRO_EVAL_SECRET_TOKEN]}\n",
    )
    secret = 'sk-live"quoted\\value-98765'
    record = json.loads(
        cli(project, "run", "--format", "json", bin_dir=bin_dir, env={"MICRO_EVAL_SECRET_TOKEN": secret}).stdout
    )
    run_dir = project / ".micro-eval" / "runs" / record["id"]
    escaped = json.dumps(secret)[1:-1]
    found = 0
    for path in run_dir.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            assert secret not in text and escaped not in text, path.name
            found += 1
    assert found > 0
    cell = record["results"][0]
    assert "[REDACTED:MICRO_EVAL_SECRET_TOKEN]" in cell["output_summary"]


def test_non_json_stdout_is_shown_as_is(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    make_fake_claude(bin_dir)
    project = tmp_path / "project"
    project.mkdir()
    seed(project, "  - id: only\n    harness: claude-code\n    agent: {env: {FAKE_CLAUDE_MODE: plain}}\n")
    record = json.loads(cli(project, "run", "--format", "json", bin_dir=bin_dir).stdout)
    cell = record["results"][0]
    assert cell["output_summary"] == "not json: hello"
    run_dir = project / ".micro-eval" / "runs" / record["id"]
    assert not (run_dir / "cells" / cell["cell_id"] / "harness-output.json").exists()


def test_invalid_params_and_custom_only_fields_fail_validation(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    cases = {
        "  - id: a\n    harness: claude-code\n    params: {max_turns: lots}\n": "params.max_turns must be an integer",
        "  - id: a\n    harness: claude-code\n    agent: {command: [claude]}\n": "agent.command is only allowed for harness: custom",
        "  - id: a\n    harness: claude-code\n    params: {bogus: 1}\n": "params entry 1 is not a parameter",
    }
    for columns, message in cases.items():
        seed(project, columns)
        result = cli(project, "validate", "--format", "json", check=False)
        assert result.returncode == 1
        error = json.loads(result.stderr)["error"]["message"]
        assert message in error
        assert "configuration 'a'" in error


def test_echo_harness_runs_without_any_model(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    seed(project, "  - id: only\n    harness: echo\n")
    (project / "tasks" / "t1.yaml").write_text(
        "id: t1\nname: t1\ninput_payload: hello\nexpected_output: hello\n", encoding="utf-8",
    )
    record = json.loads(cli(project, "run", "--format", "json").stdout)
    assert record["results"][0]["status"] == "pass"
    assert record["results"][0]["output_summary"] == "hello"


def test_harness_list_matches_the_golden_catalog_and_the_api_contract() -> None:
    printed = json.loads(cli(Path.cwd(), "harness", "list", "--format", "json").stdout)
    assert printed == json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_secret_in_an_unknown_param_name_never_reaches_stderr(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    commands = (("validate", "--format", "json"), ("validate",), ("run", "--format", "json"))
    # Host secrets, hyphenated or identifier-shaped: named by position, never echoed.
    for secret in ("review-secret-1285", "reviewsecret1285"):
        seed(project, f"  - id: a\n    harness: claude-code\n    params: {{{secret}: 1}}\n")
        for command in commands:
            result = cli(project, *command, env={"MICRO_EVAL_SECRET_REVIEW": secret}, check=False)
            assert result.returncode == 1
            assert secret not in result.stdout + result.stderr, command
            assert "params entry 1 is not a parameter" in (result.stdout + result.stderr).replace("\n", " ")

    # An inline agent.env secret is not in the host environment the CLI redacts with.
    seed(project, "  - id: a\n    harness: claude-code\n"
         "    agent: {env: {MICRO_EVAL_SECRET_INLINE: inlinesecret1285}}\n"
         "    params: {inlinesecret1285: 1}\n")
    for command in commands:
        result = cli(project, *command, check=False)
        assert result.returncode == 1
        assert "inlinesecret1285" not in result.stdout + result.stderr, command

    # The form save path (config set-configuration) reports the same way.
    payload = json.dumps({"id": "c", "harness": "claude-code", "params": {"formsecret1285": 1}})
    result = subprocess.run(
        [sys.executable, "-m", "micro_eval.cli.main", "config", "set-configuration", "--project", str(project)],
        input=payload, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 1
    assert "formsecret1285" not in result.stdout + result.stderr
    assert "params entry 1 is not a parameter" in result.stderr


def test_authored_invocation_equal_to_the_derived_one_is_still_rejected(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    derived = ["claude", "-p", "--setting-sources", "project", "--output-format", "json",
               "--permission-mode", "acceptEdits", "--max-turns", "10"]
    for agent in (f"{{command: {json.dumps(derived)}}}", "{input_mode: stdin}", "{output_mode: stdout}"):
        seed(project, f"  - id: a\n    harness: claude-code\n    agent: {agent}\n")
        result = cli(project, "validate", "--format", "json", check=False)
        assert result.returncode == 1, agent
        assert "is only allowed for harness: custom" in json.loads(result.stderr)["error"]["message"]


def test_oversized_raw_json_is_not_stored_as_a_truncated_document(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    make_fake_claude(bin_dir)
    project = tmp_path / "project"
    project.mkdir()
    columns = "  - id: only\n    harness: claude-code\n    agent: {env: {FAKE_CLAUDE_PAD: '100'}}\n"
    seed(project, columns)
    record = json.loads(cli(project, "run", "--format", "json", bin_dir=bin_dir).stdout)
    cell = record["results"][0]
    run_dir = project / ".micro-eval" / "runs" / record["id"]
    stored = run_dir / "cells" / cell["cell_id"] / "harness-output.json"
    size = len(stored.read_bytes())
    assert json.loads(stored.read_text(encoding="utf-8"))["pad"] == [0] * 100

    # One byte below the document size: nothing partial is kept and the
    # manifest says why.
    seed(project, columns, tail=f"guardrails: {{artifact_cap_bytes: {size - 1}}}\n")
    record = json.loads(cli(project, "run", "--format", "json", bin_dir=bin_dir).stdout)
    cell = record["results"][0]
    assert cell["output_summary"].startswith("fixed: hello")
    run_dir = project / ".micro-eval" / "runs" / record["id"]
    stored = run_dir / "cells" / cell["cell_id"] / "harness-output.json"
    assert stored.read_text(encoding="utf-8") == ""
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    refs = [a for a in manifest["artifacts"] if a["kind"] == "harness_output"]
    assert [a["warning"] for a in refs] == ["skipped_oversized"]
