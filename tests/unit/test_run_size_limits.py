"""Acceptance tests for the repetitions and cell-count limits (GRO-1309).

Written after the implementation was verified by hand through the real CLI
(no TDD, per CLAUDE.md). The limits apply to newly authored configuration
only; artifacts written before the limits existed must keep loading.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from micro_eval.cli.main import app
from micro_eval.config.editor import ConfigEditError, set_raw_config, upsert_configuration
from micro_eval.config.loader import ConfigError, parse_config_mapping
from micro_eval.config.matrix import MatrixError, expand_matrix
from micro_eval.models.configuration import MAX_REPETITIONS, MAX_RUN_CELLS, ConfigurationSpec
from micro_eval.models.run import RunPlan

runner = CliRunner()


def _project(tmp_path: Path, tasks: int = 1) -> Path:
    (tmp_path / "tasks").mkdir()
    for index in range(tasks):
        (tmp_path / "tasks" / f"t{index}.yaml").write_text(
            f"id: t{index}\ninput_payload: hello\nexpected_output: hello\n"
        )
    return tmp_path


def _doc(tasks: int = 1, **top: Any) -> dict[str, Any]:
    return {"project_name": "p", "tasks": [f"tasks/t{i}.yaml" for i in range(tasks)], **top}


def _columns(*repetitions: int) -> list[dict[str, Any]]:
    return [
        {"id": f"c{i}", "harness": "echo", "repetitions": value} for i, value in enumerate(repetitions)
    ]


def _write(project: Path, doc: dict[str, Any]) -> Path:
    config = project / "eval.yaml"
    config.write_text(yaml.safe_dump(doc))
    return config


def _preview(project: Path, draft: dict[str, Any]):
    return runner.invoke(
        app, ["config", "preview", "--project", str(project)], input=json.dumps(draft)
    )


# ---------------------------------------------------------------------------
# per-column repetitions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", [MAX_REPETITIONS + 1, 10**9])
def test_hand_written_repetitions_over_the_cap_is_a_field_error(value: int) -> None:
    started = time.monotonic()
    with pytest.raises(ConfigError) as info:
        parse_config_mapping(_doc(configurations=_columns(1, value)), "eval.yaml")
    assert info.value.field == "repetitions"
    assert str(MAX_REPETITIONS) in str(info.value)
    assert time.monotonic() - started < 2


def test_the_cap_itself_is_accepted() -> None:
    project = parse_config_mapping(_doc(configurations=_columns(MAX_REPETITIONS)), "eval.yaml")
    assert project.configurations[0].repetitions == MAX_REPETITIONS


@pytest.mark.parametrize("value", [MAX_REPETITIONS + 1, 10**9])
def test_matrix_repetitions_over_the_cap_fails_before_expansion(value: int) -> None:
    with pytest.raises(MatrixError) as info:
        expand_matrix({"harnesses": ["echo"], "repetitions": value})
    assert info.value.field == "matrix.repetitions"
    assert str(MAX_REPETITIONS) in str(info.value)


def test_preview_reports_repetitions_with_field_paths(tmp_path: Path) -> None:
    project = _project(tmp_path)
    for draft, path in [
        (_doc(configurations=_columns(1, 10**9)), "configurations[1].repetitions"),
        (_doc(matrix={"harnesses": ["echo"], "repetitions": 101}), "matrix.repetitions"),
    ]:
        result = _preview(project, draft)
        assert result.exit_code == 3, result.output
        errors = json.loads(result.stdout)["errors"]
        assert [error["path"] for error in errors] == [path]


# ---------------------------------------------------------------------------
# total cells per run
# ---------------------------------------------------------------------------


def test_total_over_the_limit_is_refused_by_validate_and_build_plan(tmp_path: Path) -> None:
    project = _project(tmp_path, tasks=3)
    # 3 tasks x (100 + 100 + 100 + 100 + 100 + 100 + 100) = 2100 > 2000
    config = _write(project, _doc(tasks=3, configurations=_columns(*[100] * 7)))
    started = time.monotonic()
    result = runner.invoke(app, ["validate", "--config", str(config), "--format", "json"])
    assert result.exit_code == 1, result.output
    assert "2100" in result.output and str(MAX_RUN_CELLS) in result.output
    result = runner.invoke(app, ["build-plan", "--workspace", str(project)])
    assert result.exit_code != 0
    assert "2100" in result.output and str(MAX_RUN_CELLS) in result.output
    result = runner.invoke(app, ["run", "--config", str(config)])
    assert result.exit_code != 0
    assert "2100" in result.output
    assert time.monotonic() - started < 10


def test_total_at_the_limit_builds_a_plan(tmp_path: Path) -> None:
    project = _project(tmp_path, tasks=2)
    config = _write(project, _doc(tasks=2, configurations=_columns(*[100] * 10)))
    result = runner.invoke(app, ["validate", "--config", str(config), "--format", "json"])
    assert result.exit_code == 0, result.output


def test_preview_total_is_a_draft_error_with_the_computed_total(tmp_path: Path) -> None:
    project = _project(tmp_path, tasks=2)
    result = _preview(project, _doc(tasks=2, configurations=_columns(*[100] * 11)))
    assert result.exit_code == 3, result.output
    error = json.loads(result.stdout)["errors"][0]
    assert error["path"] == "configurations"
    assert "2200" in error["message"] and str(MAX_RUN_CELLS) in error["message"]
    matrix = _doc(tasks=21, matrix={"harnesses": ["echo"], "repetitions": 100})
    other = tmp_path / "other"
    other.mkdir()
    result = _preview(_project(other, tasks=21), matrix)
    assert result.exit_code == 3, result.output
    assert json.loads(result.stdout)["errors"][0]["path"] == "matrix"


# ---------------------------------------------------------------------------
# editor forms
# ---------------------------------------------------------------------------


def test_editor_rejects_over_cap_repetitions(tmp_path: Path) -> None:
    project = _project(tmp_path)
    payload = {"id": "c0", "name": "c0", "harness": "echo", "repetitions": MAX_REPETITIONS + 1,
               "agent": {"name": "c0"}}
    with pytest.raises(ConfigEditError, match="at most 100"):
        upsert_configuration(project, payload)
    text = yaml.safe_dump(_doc(configurations=_columns(10**9)))
    with pytest.raises(ConfigEditError, match="configurations\\[0\\]: repetitions"):
        set_raw_config(project, text)


# ---------------------------------------------------------------------------
# stored artifacts stay readable
# ---------------------------------------------------------------------------


def test_the_spec_model_still_reads_large_stored_repetitions() -> None:
    spec = ConfigurationSpec.model_validate(
        {"id": "old", "name": "old", "harness": "echo", "repetitions": 500, "agent": {"name": "old"}}
    )
    assert spec.repetitions == 500


def test_a_stored_plan_with_many_cells_still_loads(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, _doc(configurations=_columns(3)))
    result = runner.invoke(app, ["build-plan", "--workspace", str(project)])
    assert result.exit_code == 0, result.output
    stored = json.loads(result.stdout)
    for cell in stored["cells"]:
        cell["configuration"]["repetitions"] = 500
    assert RunPlan.model_validate(stored).cells[0].configuration.repetitions == 500


def test_form_side_caps_match_the_python_constants() -> None:
    # The zod editor schema mirrors the two numbers; keep them in lockstep.
    source = (Path(__file__).parents[2] / "ui" / "src" / "lib" / "project-schema.ts").read_text()
    import re

    assert int(re.search(r"export const MAX_REPETITIONS = (\d+);", source).group(1)) == MAX_REPETITIONS
    assert int(re.search(r"export const MAX_RUN_CELLS = (\d+);", source).group(1)) == MAX_RUN_CELLS


@pytest.mark.parametrize("value", ["1e400", "sk-pasted-text", [3], {"n": 3}])
def test_a_non_integer_repetitions_is_a_field_error_without_the_value(value: Any) -> None:
    doc = _doc(configurations=[{"id": "a", "harness": "echo", "repetitions": value}])
    with pytest.raises(ConfigError) as info:
        parse_config_mapping(doc, "eval.yaml")
    assert info.value.field == "repetitions"
    assert str(info.value) == "repetitions must be an integer"


def test_over_cap_messages_never_echo_the_authored_number(tmp_path: Path) -> None:
    # The number may equal a numeric secret; every cap message names only the limit.
    project = _project(tmp_path)
    payload = {"id": "c0", "name": "c0", "harness": "echo", "repetitions": 12345, "agent": {"name": "c0"}}
    with pytest.raises(ConfigEditError) as edit:
        upsert_configuration(project, payload)
    with pytest.raises(ConfigError) as load:
        parse_config_mapping(_doc(configurations=_columns(12345)), "eval.yaml")
    with pytest.raises(MatrixError) as matrix:
        expand_matrix({"harnesses": ["echo"], "repetitions": 12345})
    for error in (edit.value, load.value, matrix.value):
        assert "12345" not in str(error)
