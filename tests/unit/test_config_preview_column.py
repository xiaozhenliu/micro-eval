"""Acceptance tests for `micro-eval config preview --column` (GRO-1297).

The component form sends only the edited column; Python builds the would-be
eval.yaml from the stored file and previews it. Written after the
implementation was checked by hand through the real CLI (no TDD).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from micro_eval.cli.main import app

runner = CliRunner()

STORED_COLUMNS = "configurations:\n  - id: base\n    harness: echo\n  - id: other\n    harness: echo\n"


def _project(tmp_path: Path, yaml_text: str) -> Path:
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "t1.yaml").write_text("id: t1\ninput_payload: hello\nexpected_output: hello\n")
    (tmp_path / "eval.yaml").write_text(yaml_text)
    return tmp_path


def _column_preview(project: Path, editing_id: str | None, configuration: Any):
    return runner.invoke(
        app,
        ["config", "preview", "--column", "--project", str(project)],
        input=json.dumps({"editing_id": editing_id, "configuration": configuration}),
    )


def test_inherits_project_defaults_and_reports_environment_difference(tmp_path: Path) -> None:
    project = _project(
        tmp_path,
        "project_name: p\ndefaults:\n  environment: {isolation_level: os_policy, network_policy: none}\n"
        + STORED_COLUMNS,
    )
    result = _column_preview(
        project, "other", {"id": "other", "harness": "echo", "environment": {"network_policy": "full"}}
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["valid"] is True
    assert payload["edited_index"] == 1
    assert payload["configuration_ids"] == ["base", "other"]
    other = next(column for column in payload["columns"] if column["id"] == "other")
    assert other["differing_dimensions"] == ["environment"]


def test_secret_valued_network_policy_still_previews_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_POLICY", "none")
    project = _project(
        tmp_path,
        "project_name: p\ndefaults:\n  environment: {isolation_level: os_policy, network_policy: none}\n"
        + STORED_COLUMNS,
    )
    result = _column_preview(project, "other", {"id": "other", "harness": "echo"})
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["valid"] is True


def test_numeric_secret_in_stored_guardrails_is_not_echoed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_PIN", "123456")
    project = _project(tmp_path, "project_name: p\nguardrails: {timeout_s: 123456}\n" + STORED_COLUMNS)
    result = _column_preview(project, "other", {"id": "other", "harness": "echo", "model": "m-123456"})
    assert result.exit_code in (0, 3), result.output
    assert "123456" not in result.stdout


def test_non_finite_numbers_in_the_stored_file_keep_the_output_valid_json(tmp_path: Path) -> None:
    project = _project(
        tmp_path,
        "project_name: p\nguardrails: {max_concurrency: .inf}\njudge: {threshold: .nan}\n" + STORED_COLUMNS,
    )
    result = _column_preview(project, "other", {"id": "other", "harness": "echo", "params": {"x": float("inf")}})
    assert result.exit_code in (0, 3), result.output
    # json.loads accepts NaN/Infinity; a strict parse does not.
    json.loads(result.stdout, parse_constant=lambda name: pytest.fail(f"non-finite {name} in output"))


def test_self_referencing_alias_is_a_document_error(tmp_path: Path) -> None:
    project = _project(tmp_path, "project_name: p\njudge: &j\n  loop: *j\n" + STORED_COLUMNS)
    result = _column_preview(project, "other", {"id": "other", "harness": "echo"})
    assert result.exit_code == 3, result.output
    payload = json.loads(result.stdout)
    assert payload["valid"] is False
    assert payload["errors"][0]["path"] == "" and "self-referencing" in payload["errors"][0]["message"]
    assert payload["edited_index"] == -1


def test_placeholder_env_value_is_merged_with_the_stored_value(tmp_path: Path) -> None:
    secret = "sk-stored-secret-value-9f3"
    project = _project(
        tmp_path,
        "project_name: p\nconfigurations:\n  - id: base\n    harness: echo\n"
        f"  - id: other\n    agent: {{name: x, command: [cat], env: {{MICRO_EVAL_SECRET_KEY: {secret}}}}}\n",
    )
    configuration = {
        "id": "other",
        "agent": {"name": "x", "command": ["cat"], "env": {"MICRO_EVAL_SECRET_KEY": "[REDACTED:MICRO_EVAL_SECRET_KEY]"}},
    }
    result = _column_preview(project, "other", configuration)
    assert result.exit_code == 0, result.output
    assert secret not in result.stdout
    assert json.loads(result.stdout)["valid"] is True


def test_a_new_column_is_appended(tmp_path: Path) -> None:
    project = _project(tmp_path, "project_name: p\n" + STORED_COLUMNS)
    result = _column_preview(project, None, {"id": "fresh", "harness": "echo"})
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["edited_index"] == 2
    assert payload["configuration_ids"] == ["base", "other", "fresh"]


def test_missing_eval_yaml_previews_the_column_alone(tmp_path: Path) -> None:
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "t1.yaml").write_text("id: t1\ninput_payload: hello\n")
    result = _column_preview(tmp_path, None, {"id": "fresh", "harness": "echo"})
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["configuration_ids"] == ["fresh"]


@pytest.mark.parametrize(
    "extra", ["baseline: {id: a, harness: echo}\n", "matrix: {harness: [echo]}\n"]
)
def test_legacy_and_matrix_layouts_are_a_document_error(tmp_path: Path, extra: str) -> None:
    project = _project(tmp_path, "project_name: p\n" + extra)
    result = _column_preview(project, None, {"id": "fresh", "harness": "echo"})
    assert result.exit_code == 3, result.output
    payload = json.loads(result.stdout)
    assert payload["valid"] is False and payload["errors"][0]["path"] == ""
    assert "forms cannot edit" in payload["errors"][0]["message"]


@pytest.mark.parametrize(
    ("extra", "secret"),
    [
        ("baseline: {id: a, harness: echo}\n", "baseline/candidate"),
        ("matrix: {harness: [echo]}\n", "Advanced tab"),
        ("judge: &j\n  loop: *j\n" + STORED_COLUMNS, "self-referencing alias"),
    ],
)
def test_document_errors_pass_the_redactor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: str, secret: str
) -> None:
    # A declared secret that happens to equal part of the fixed message.
    monkeypatch.setenv("MICRO_EVAL_SECRET_PHRASE", secret)
    project = _project(tmp_path, "project_name: p\n" + extra)
    result = _column_preview(project, None, {"id": "fresh", "harness": "echo"})
    assert result.exit_code == 3, result.output
    assert secret not in result.stdout
    assert "[REDACTED:MICRO_EVAL_SECRET_PHRASE]" in json.loads(result.stdout)["errors"][0]["message"]


def test_indices_count_unreadable_stored_entries(tmp_path: Path) -> None:
    project = _project(
        tmp_path,
        "project_name: p\nconfigurations:\n  - just-a-string\n  - {id: 5, harness: echo}\n"
        "  - {id: ok, harness: echo}\n",
    )
    result = _column_preview(project, "ok", {"id": "ok", "harness": "echo"})
    payload = json.loads(result.stdout)
    assert payload["edited_index"] == 2
    assert payload["configuration_ids"] == [None, None, "ok"]
    assert result.exit_code == 3 and payload["valid"] is False


def test_an_id_equal_to_a_declared_secret_is_redacted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_ID", "leaky-id-value")
    project = _project(tmp_path, "project_name: p\n" + STORED_COLUMNS)
    result = _column_preview(project, None, {"id": "leaky-id-value", "harness": "echo"})
    assert "leaky-id-value" not in result.stdout


@pytest.mark.parametrize(
    "payload",
    [[], {"configuration": {}}, {"editing_id": 3, "configuration": {}}, {"editing_id": None, "configuration": []}],
)
def test_bad_column_input_is_a_usage_failure(tmp_path: Path, payload: Any) -> None:
    project = _project(tmp_path, "project_name: p\n" + STORED_COLUMNS)
    result = runner.invoke(
        app, ["config", "preview", "--column", "--project", str(project)], input=json.dumps(payload)
    )
    assert result.exit_code == 1
