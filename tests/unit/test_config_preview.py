"""Acceptance tests for `micro-eval config preview` (GRO-1293).

Written after the implementation was verified by hand through the real CLI
(no TDD, per CLAUDE.md). The preview must agree with `micro-eval validate`
for the same document and must never echo a declared secret.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from micro_eval.cli.config_cmd import PREVIEW_DRAFT_ERRORS_EXIT_CODE
from micro_eval.cli.main import app
from micro_eval.config.preview import _hide_host_paths

runner = CliRunner()


def _project(tmp_path: Path) -> Path:
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "t1.yaml").write_text("id: t1\ninput_payload: hello\nexpected_output: hello\n")
    return tmp_path


def _preview(project: Path, draft: Any, *extra: str):
    return runner.invoke(
        app, ["config", "preview", "--project", str(project), *extra], input=json.dumps(draft)
    )


def _column(id_: str, **fields: Any) -> dict[str, Any]:
    return {"id": id_, "harness": "claude-code", **fields}


def _draft(*columns: dict[str, Any], **top: Any) -> dict[str, Any]:
    return {"project_name": "p", "configurations": list(columns), **top}


def _validate_json(project: Path, draft: dict[str, Any]):
    config = project / "eval.yaml"
    config.write_text(json.dumps(draft))  # JSON is valid YAML
    try:
        return runner.invoke(app, ["validate", "--config", str(config), "--format", "json"])
    finally:
        config.unlink()


# ---------------------------------------------------------------------------
# valid drafts
# ---------------------------------------------------------------------------


def test_valid_draft_returns_argv_and_dimensions_against_baseline(tmp_path: Path) -> None:
    project = _project(tmp_path)
    draft = _draft(
        _column("base", model="m1", params={"max_turns": 5}, role="baseline"),
        _column("cand", model="m2", params={"max_turns": 7}),
        _column("same", model="m1", params={"max_turns": 5}),
        {"id": "echo", "harness": "echo"},
    )
    result = _preview(project, draft)
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["valid"] is True and payload["errors"] == []
    assert payload["baseline_id"] == "base"
    columns = {column["id"]: column for column in payload["columns"]}
    assert columns["base"]["argv"][:2] == ["claude", "-p"]
    assert "--model=m1" in columns["base"]["argv"] and "--model=m2" in columns["cand"]["argv"]
    assert columns["base"]["differing_dimensions"] is None
    assert columns["cand"]["differing_dimensions"] == ["model", "params"]
    assert columns["same"]["differing_dimensions"] == []
    # A different harness folds into the single ``agent`` dimension.
    assert columns["echo"]["differing_dimensions"] == ["agent"]
    # Preview never writes the draft anywhere.
    assert sorted(path.name for path in project.iterdir()) == ["tasks"]


def test_baseline_defaults_to_the_first_column(tmp_path: Path) -> None:
    payload = json.loads(_preview(_project(tmp_path), _draft(_column("a"), _column("b", model="x"))).stdout)
    assert payload["baseline_id"] == "a"
    assert payload["columns"][1]["differing_dimensions"] == ["model"]


def test_preview_does_not_compare_non_baseline_columns_pairwise(tmp_path: Path) -> None:
    draft = _draft(_column("a"), _column("b", model="x"), _column("c", model="y"))
    columns = json.loads(_preview(_project(tmp_path), draft).stdout)["columns"]
    assert [column["differing_dimensions"] for column in columns] == [None, ["model"], ["model"]]


# ---------------------------------------------------------------------------
# invalid drafts and exit codes
# ---------------------------------------------------------------------------


def test_invalid_draft_reports_field_paths_and_exit_code_3(tmp_path: Path) -> None:
    draft = _draft(
        _column("a"),
        _column("b", params={"bogus": 1}),
        {"id": "c", "harness": "claude-code", "agent": {"command": ["claude"]}},
        _column("d", params={"max_turns": "lots"}),
        _column("e", model=""),
        {"id": "f", "harness": "nope"},
        _column("g", repetitions=0),
        guardrails={"max_concurrency": 0},
    )
    result = _preview(_project(tmp_path), draft)
    assert result.exit_code == PREVIEW_DRAFT_ERRORS_EXIT_CODE == 3
    payload = json.loads(result.stdout)
    assert payload["valid"] is False
    paths = {error["path"]: error["message"] for error in payload["errors"]}
    assert "params entry 1 is not a parameter" in paths["configurations[1].params"]
    assert "agent.command is only allowed" in paths["configurations[2].agent.command"]
    assert "must be an integer" in paths["configurations[3].params.max_turns"]
    assert paths["configurations[4].model"].endswith("model must be a non-empty string")
    assert "harness must be one of" in paths["configurations[5].harness"]
    assert "repetitions" in paths["configurations[6].repetitions"]
    assert "guardrails.max_concurrency" in paths
    # Columns that parsed keep their argv; dimensions need a valid draft.
    assert [column["id"] for column in payload["columns"]] == ["a"]
    assert payload["columns"][0]["argv"][0] == "claude"
    assert payload["columns"][0]["differing_dimensions"] is None


def test_missing_configurations_is_a_draft_error(tmp_path: Path) -> None:
    result = _preview(_project(tmp_path), {"project_name": "p"})
    assert result.exit_code == 3
    assert json.loads(result.stdout)["errors"][0]["path"] == "configurations"


@pytest.mark.parametrize("stdin", ["not json", "[1]", '"text"', ""])
def test_unusable_stdin_is_a_preview_failure_not_a_draft_error(tmp_path: Path, stdin: str) -> None:
    result = runner.invoke(app, ["config", "preview", "--project", str(tmp_path)], input=stdin)
    assert result.exit_code == 1
    assert json.loads(result.stderr)["kind"] == "validation"
    assert result.stdout == ""


def test_oversized_draft_and_missing_project_exit_1(tmp_path: Path) -> None:
    big = runner.invoke(
        app, ["config", "preview", "--project", str(tmp_path)], input='{"x": "' + "a" * (1024 * 1024) + '"}'
    )
    assert big.exit_code == 1 and "too large" in json.loads(big.stderr)["error"]
    missing = runner.invoke(app, ["config", "preview", "--project", str(tmp_path / "nope")], input="{}")
    assert missing.exit_code == 1


def test_usage_error_keeps_click_exit_code_2() -> None:
    assert runner.invoke(app, ["config", "preview"], input="{}").exit_code == 2


def test_task_problem_is_reported_without_host_paths_and_keeps_argv(tmp_path: Path) -> None:
    result = _preview(tmp_path, _draft(_column("a")))  # no tasks directory
    assert result.exit_code == 3
    payload = json.loads(result.stdout)
    assert [error["path"] for error in payload["errors"]] == ["tasks_dir"]
    assert str(tmp_path) not in result.stdout
    assert payload["columns"][0]["argv"][0] == "claude"


def test_data_root_applies_strict_task_paths(tmp_path: Path) -> None:
    (tmp_path / "ws").mkdir()
    project = _project(tmp_path / "ws")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "x.yaml").write_text("id: t1\ninput_payload: hi\n")
    data_root = tmp_path / "data"
    data_root.mkdir()
    draft = _draft(_column("a"), tasks=["../outside/x.yaml"])
    # Local mode keeps the layouts validate accepts; the Team Server mode
    # treats the workspace as the trust boundary.
    assert _preview(project, draft).exit_code == 0
    strict = _preview(project, draft, "--data-root", str(data_root))
    assert strict.exit_code == 3
    assert json.loads(strict.stdout)["errors"][0]["path"] == "tasks"


# ---------------------------------------------------------------------------
# parity with validate
# ---------------------------------------------------------------------------


def test_preview_equals_validate_for_a_valid_document(tmp_path: Path) -> None:
    project = _project(tmp_path)
    draft = _draft(
        _column("a", params={"max_turns": 5, "allowed_tools": ["Bash"]}),
        _column("b", model="m"),
        {"id": "legacy", "agent": {"command": ["cat"]}, "skills_profile": {"x": 1}},
    )
    preview = json.loads(_preview(project, draft).stdout)
    validated = json.loads(_validate_json(project, draft).stdout)
    assert [{k: v for k, v in column.items() if k not in ("differing_dimensions", "environment")} for column in preview["columns"]] == validated[
        "columns"
    ]
    assert preview["warnings"] == validated["warnings"]
    assert preview["warnings"], "the fixture should exercise warnings"
    assert preview["valid"] is True


@pytest.mark.parametrize(
    "draft",
    [
        _draft(_column("a", params={"bogus": 1})),
        _draft({"id": "a", "harness": "claude-code", "agent": {"command": ["claude"]}}),
        _draft(_column("a", model="x" * 300)),
        _draft(_column("a"), guardrails={"max_concurrency": 0}),
    ],
)
def test_preview_error_text_equals_validate_error_text(tmp_path: Path, draft: dict[str, Any]) -> None:
    project = _project(tmp_path)
    preview = json.loads(_preview(project, draft).stdout)
    validated = _validate_json(project, draft)
    assert validated.exit_code == 1
    for error in preview["errors"]:
        assert error["message"] in validated.stderr + validated.stdout


# ---------------------------------------------------------------------------
# secrets
# ---------------------------------------------------------------------------


def test_declared_secrets_never_appear_in_the_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host_secret, inline_secret = "hostsecret-abcdef", "inlinesecret-123456"
    monkeypatch.setenv("MICRO_EVAL_SECRET_HOST", host_secret)
    project = _project(tmp_path)
    inline_env = {"MICRO_EVAL_SECRET_INLINE": inline_secret}
    drafts = [
        # Values echoed by int() / pydantic messages.
        _draft(_column("a", agent={"env": inline_env}, repetitions=host_secret)),
        _draft(_column("a", agent={"env": inline_env}, repetitions=inline_secret)),
        # Secret pasted into params / model / subject / task path / id.
        _draft(_column("a", agent={"env": inline_env}, model=inline_secret)),
        _draft(_column("a", agent={"env": inline_env}, params={"max_turns": inline_secret})),
        _draft(_column("a", agent={"env": inline_env}, params={inline_secret: 1})),
        _draft(_column("a", agent={"env": inline_env}, subject={"kind": "skill", "root": "project", "path": inline_secret})),
        _draft(_column("a", agent={"env": inline_env}), tasks=[inline_secret + ".yaml"]),
        _draft(_column(inline_secret, agent={"env": inline_env})),
        # Custom argv carrying the secrets, plus a valid derived column.
        _draft(
            {"id": "c", "agent": {"command": ["tool", inline_secret, host_secret], "env": inline_env}},
            _column("a", model="ok", agent={"env": {**inline_env, "MICRO_EVAL_SECRET_X": "x-secret-value"}}),
        ),
        # Secrets in the draft where parsing never gets as far as the columns.
        {"configurations": "x", "note": inline_secret, "env": inline_env},
        _draft(_column("a"), evaluation={"tested_dimensions": [host_secret]}),
    ]
    for draft in drafts:
        result = _preview(project, draft)
        assert result.exit_code in (0, 3), result.output
        assert host_secret not in result.stdout and inline_secret not in result.stdout
        assert "x-secret-value" not in result.stdout
        assert host_secret not in result.stderr and inline_secret not in result.stderr


def test_derived_argv_is_redacted_like_validate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A secret that is also a legal model name reaches argv only through a
    # column the planner refuses; the preview reports the refusal by name.
    monkeypatch.setenv("MICRO_EVAL_SECRET_HOST", "sk-live-model")
    result = _preview(_project(tmp_path), _draft(_column("a", model="sk-live-model")))
    assert result.exit_code == 3
    payload = json.loads(result.stdout)
    assert "sk-live-model" not in result.stdout
    assert payload["errors"][0]["path"] == "configurations[0]"
    assert "MICRO_EVAL_SECRET_HOST" in payload["errors"][0]["message"]
    assert "[REDACTED:MICRO_EVAL_SECRET_HOST]" in payload["columns"][0]["argv"][-1] or any(
        "[REDACTED:MICRO_EVAL_SECRET_HOST]" in part for part in payload["columns"][0]["argv"]
    )


# ---------------------------------------------------------------------------
# review round 1 (GRO-1293): numeric secrets, outside paths, shapes, protocol
# ---------------------------------------------------------------------------


def test_a_param_equal_to_a_numeric_secret_is_redacted_everywhere(tmp_path: Path) -> None:
    project = _project(tmp_path)
    draft = _draft(_column("a", params={"max_turns": 123}, agent={"env": {"MICRO_EVAL_SECRET_PIN": "123"}}))
    result = _preview(project, draft, "--data-root", str(tmp_path / "data"))
    assert result.exit_code == 0, result.output
    column = json.loads(result.stdout)["columns"][0]
    assert column["params"]["max_turns"] == "[REDACTED:MICRO_EVAL_SECRET_PIN]"
    assert "123" not in result.stdout


def test_a_symlink_target_outside_the_project_is_not_disclosed(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    project = root / "workspace"
    (project / "tasks").mkdir(parents=True)
    private = root / "host-private"
    private.mkdir()
    (private / "secret.txt").write_text("confidential")
    (project / "shortcut").symlink_to(private, target_is_directory=True)
    (project / "tasks" / "t1.yaml").write_text(
        "id: t1\ninput_payload: hi\nworkspace:\n  type: blank\n  fixtures:\n    - path: shortcut/secret.txt\n"
    )
    (root / "data").mkdir()
    result = _preview(project, _draft({"id": "a", "harness": "echo"}), "--data-root", str(root / "data"))
    assert str(private) not in result.stdout
    assert "confidential" not in result.stdout
    payload = json.loads(result.stdout)
    assert any("<path outside the project>" in warning for warning in payload["warnings"]), payload


@pytest.mark.parametrize("env", [["x"], "x", 5])
def test_a_wrongly_shaped_agent_env_is_a_draft_error(tmp_path: Path, env: Any) -> None:
    project = _project(tmp_path)
    result = _preview(project, _draft({"id": "a", "harness": "echo", "agent": {"env": env}}))
    assert result.exit_code == PREVIEW_DRAFT_ERRORS_EXIT_CODE, result.output
    errors = json.loads(result.stdout)["errors"]
    assert errors == [{"path": "configurations[0].agent.env", "message": "agent.env must be a mapping"}]


def test_a_secret_equal_to_the_schema_version_does_not_rewrite_it(tmp_path: Path) -> None:
    project = _project(tmp_path)
    draft = _draft({"id": "a", "harness": "echo", "agent": {"env": {"MICRO_EVAL_SECRET_VERSION": "1.0"}}})
    result = _preview(project, draft)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["schema_version"] == "1.0"


# ---------------------------------------------------------------------------
# review round 2 (GRO-1293): placeholder redaction, paths with spaces, overflow
# ---------------------------------------------------------------------------


def _outside_symlink_project(root: Path, target_name: str) -> Path:
    project = root / "workspace"
    (project / "tasks").mkdir(parents=True)
    private = root / target_name
    private.mkdir()
    (private / "secret.txt").write_text("confidential")
    (project / "shortcut").symlink_to(private, target_is_directory=True)
    (project / "tasks" / "t1.yaml").write_text(
        "id: t1\ninput_payload: hi\nworkspace:\n  type: blank\n  fixtures:\n    - path: shortcut/secret.txt\n"
    )
    (root / "data").mkdir()
    return project


@pytest.mark.parametrize("secret", ["outside", "path", "<path outside the project>"])
def test_the_outside_path_placeholder_is_redacted_too(tmp_path: Path, secret: str) -> None:
    root = tmp_path.resolve()
    project = _outside_symlink_project(root, "host-private")
    draft = _draft({"id": "a", "harness": "echo", "agent": {"env": {"MICRO_EVAL_SECRET_PROBE": secret}}})
    result = _preview(project, draft, "--data-root", str(root / "data"))
    assert result.exit_code == 0, result.output
    assert secret not in result.stdout
    warnings = json.loads(result.stdout)["warnings"]
    assert any("[REDACTED:MICRO_EVAL_SECRET_PROBE]" in warning for warning in warnings), warnings


def test_an_outside_path_with_a_space_leaves_no_tail(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    project = _outside_symlink_project(root, "host private")
    result = _preview(project, _draft({"id": "a", "harness": "echo"}), "--data-root", str(root / "data"))
    assert result.exit_code == 0, result.output
    assert "private" not in result.stdout
    assert "secret.txt" not in result.stdout


def test_an_oversized_number_is_a_draft_error(tmp_path: Path) -> None:
    project = _project(tmp_path)
    result = _preview(project, _draft({"id": "a", "harness": "echo", "agent": {"timeout_s": 10**400}}))
    assert result.exit_code == PREVIEW_DRAFT_ERRORS_EXIT_CODE, result.output
    errors = json.loads(result.stdout)["errors"]
    assert errors == [{"path": "configurations[0]", "message": "invalid configuration entry (OverflowError)"}]


# ---------------------------------------------------------------------------
# GRO-1309: an outside directory whose own name holds a quote character
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["host'private", 'host"private', "host`private", "host'a b'private", "host' private", "host'private,tail"],
)
def test_an_outside_path_with_a_quote_in_its_name_leaves_no_tail(tmp_path: Path, name: str) -> None:
    root = tmp_path.resolve()
    project = _outside_symlink_project(root, name)
    result = _preview(project, _draft({"id": "a", "harness": "echo"}), "--data-root", str(root / "data"))
    assert result.exit_code == 0, result.output
    assert "private" not in result.stdout
    assert "secret.txt" not in result.stdout
    warnings = json.loads(result.stdout)["warnings"]
    assert any("<path outside the project>" in warning for warning in warnings), warnings


@pytest.mark.parametrize(
    "text",
    [
        "see the '/' key and 1/2 or and/or",
        "configurations[0].repetitions is 5",
        "relative/path/file.txt stays",
        "it's fine, 'quoted words' stay",
        "input_payload: '/' a/b",
        "input_payload: '/',a/b",
        "input_payload: '/';a/b",
    ],
)
def test_ordinary_text_is_not_rewritten_by_path_hiding(text: str) -> None:
    assert _hide_host_paths(text, Path("/nonexistent-project")) == text


def test_path_hiding_covers_quoted_and_embedded_quote_forms() -> None:
    project = Path("/nonexistent-project")
    placeholder = "<path outside the project>"
    assert _hide_host_paths("bad '/abs/dir with space/f.txt' here", project) == f"bad '{placeholder}' here"
    assert _hide_host_paths("bad /abs/host'private/f.txt (root)", project) == f"bad {placeholder} (root)"
    assert _hide_host_paths("bad '/abs/host'private/f.txt'", project) == f"bad '{placeholder}'"


# ---------------------------------------------------------------------------
# GRO-1286 round 3 / GRO-1309 round 1: the Unicode error path is redacted
# ---------------------------------------------------------------------------


def test_the_unicode_error_path_never_shows_a_secret_param_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    inline = '{"configurations": [{"id": "a", "harness": "echo", "agent": {"env": {"MICRO_EVAL_SECRET_PROBE": "sk-probe-secret"}}, "params": {"sk-probe-secret": "\\ud800"}}]}'
    monkeypatch.setenv("MICRO_EVAL_SECRET_CANARY", "canary-key-1286")
    host = '{"matrix": {"harnesses": ["claude-code"], "params": [{"canary-key-1286": "\\ud800"}]}}'
    undeclared = '{"configurations": [{"id": "a", "harness": "echo", "params": {"free-text-key": "\\ud800"}}]}'
    for raw_json, path in [
        (inline, "configurations[0].params"),
        (host, "matrix.params[0]"),
        (undeclared, "configurations[0].params"),
    ]:
        result = runner.invoke(app, ["config", "preview", "--project", str(project)], input=raw_json)
        assert result.exit_code == 3, result.output
        assert "sk-probe-secret" not in result.stdout and "canary-key-1286" not in result.stdout
        assert "free-text-key" not in result.stdout
        assert json.loads(result.stdout)["errors"][0]["path"] == path


def test_a_dangling_outside_symlink_target_leaves_no_tail(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    project = root / "workspace"
    (project / "tasks").mkdir(parents=True)
    (project / "shortcut").symlink_to(root / "host'private-nonexistent", target_is_directory=True)
    (project / "tasks" / "t1.yaml").write_text(
        "id: t1\ninput_payload: hi\nworkspace:\n  type: blank\n  fixtures:\n    - path: shortcut/secret.txt\n"
    )
    (root / "data").mkdir()
    result = _preview(project, _draft({"id": "a", "harness": "echo"}), "--data-root", str(root / "data"))
    assert result.exit_code == 0, result.output
    assert "private-nonexistent" not in result.stdout and "secret.txt" not in result.stdout


@pytest.mark.parametrize(
    "fixture",
    ["shortcut/host'a b'private/secret.txt", "shortcut/host' private/secret.txt",
     "shortcut/host private/secret.txt", "shortcut/host'private,tail/secret.txt"],
)
def test_an_outside_file_prefix_leaves_no_tail(tmp_path: Path, fixture: str) -> None:
    # GRO-1309 round 3: the existing part of the path is a file a symlink points at.
    root = tmp_path.resolve()
    (root / "outside-file").write_text("outside")
    project = root / "workspace"
    (project / "tasks").mkdir(parents=True)
    (project / "shortcut").symlink_to(root / "outside-file")
    (project / "tasks" / "t1.yaml").write_text(
        f"id: t1\ninput_payload: hi\nworkspace:\n  type: blank\n  fixtures:\n    - path: {fixture}\n"
    )
    (root / "data").mkdir()
    result = _preview(project, _draft({"id": "a", "harness": "echo"}), "--data-root", str(root / "data"))
    assert result.exit_code == 0, result.output
    assert "private" not in result.stdout and "secret.txt" not in result.stdout


@pytest.mark.parametrize("name", ["host' private-nonexistent", "host,private-nonexistent", "host private-nonexistent"])
def test_a_dangling_target_with_a_space_or_comma_leaves_no_tail(tmp_path: Path, name: str) -> None:
    root = tmp_path.resolve()
    project = root / "workspace"
    (project / "tasks").mkdir(parents=True)
    (project / "shortcut").symlink_to(root / name, target_is_directory=True)
    (project / "tasks" / "t1.yaml").write_text(
        "id: t1\ninput_payload: hi\nworkspace:\n  type: blank\n  fixtures:\n    - path: shortcut/secret.txt\n"
    )
    (root / "data").mkdir()
    result = _preview(project, _draft({"id": "a", "harness": "echo"}), "--data-root", str(root / "data"))
    assert result.exit_code == 0, result.output
    assert "private-nonexistent" not in result.stdout and "secret.txt" not in result.stdout


@pytest.mark.parametrize("kind", ["directory", "file"])
@pytest.mark.parametrize("quote", ["'", '"', "`"])
@pytest.mark.parametrize("separator", [" ", ",", ";"])
def test_a_quote_right_after_an_existing_prefix_leaves_no_tail(
    tmp_path: Path, kind: str, quote: str, separator: str
) -> None:
    # GRO-1309 round 5: "host" exists, "host' private" does not.
    root = tmp_path.resolve()
    prefix = root / "host"
    if kind == "directory":
        prefix.mkdir()
    else:
        prefix.write_text("outside")
    project = root / "workspace"
    (project / "tasks").mkdir(parents=True)
    (project / "shortcut").symlink_to(root / f"host{quote}{separator}private", target_is_directory=True)
    (project / "tasks" / "t1.yaml").write_text(
        "id: t1\ninput_payload: hi\nworkspace:\n  type: blank\n  fixtures:\n    - path: shortcut/secret.txt\n"
    )
    (root / "data").mkdir()
    result = _preview(project, _draft({"id": "a", "harness": "echo"}), "--data-root", str(root / "data"))
    assert result.exit_code == 0, result.output
    assert "private" not in result.stdout and "secret.txt" not in result.stdout
