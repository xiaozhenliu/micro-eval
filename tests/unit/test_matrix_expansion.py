"""Acceptance tests for ``matrix:`` expansion (GRO-1286).

Written after the implementation was verified by hand through the real CLI
(no TDD, per CLAUDE.md).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from micro_eval.cli.main import app
from micro_eval.config.editor import ConfigEditError, set_raw_config, upsert_configuration
from micro_eval.config.loader import ConfigError, parse_config_mapping
from micro_eval.config.matrix import MAX_MATRIX_COLUMNS, expand_matrix

runner = CliRunner()


def _doc(matrix: Any, **top: Any) -> dict[str, Any]:
    return {"project_name": "p", "matrix": matrix, "tasks": ["tasks/t1.yaml"], **top}


def _ids(matrix: Any) -> list[str]:
    return [column.item["id"] for column in expand_matrix(matrix)]


def _error(matrix: Any, **top: Any) -> ConfigError:
    with pytest.raises(ConfigError) as info:
        parse_config_mapping(_doc(matrix, **top), "eval.yaml")
    return info.value


SKILLS = [
    {"kind": "skill", "path": "skills/a"},
    {"kind": "skill", "path": "skills/b"},
]


def test_single_value_everywhere_uses_the_harness_id() -> None:
    assert _ids({"harnesses": ["echo"]}) == ["echo"]
    assert _ids({"harnesses": ["claude-code"], "models": ["opus"]}) == ["claude-code"]


def test_ids_follow_dimension_order_and_skip_single_valued_dimensions() -> None:
    matrix = {
        "harnesses": ["claude-code"],
        "models": [None, "claude-sonnet-5-5"],
        "subjects": [None, *SKILLS],
        "params": [{"id": "t10", "max_turns": 10}],
    }
    assert _ids(matrix) == [
        "default-none", "default-a", "default-b",
        "claude-sonnet-5-5-none", "claude-sonnet-5-5-a", "claude-sonnet-5-5-b",
    ]
    columns = expand_matrix({"harnesses": ["claude-code", "echo"]})
    assert [c.item["role"] for c in columns] == ["baseline", "candidate"]


def test_model_is_slugified_and_explicit_ids_win() -> None:
    assert _ids({"harnesses": ["claude-code"], "models": ["a/b c", "x"]}) == ["a-b-c", "x"]
    matrix = {
        "harnesses": ["claude-code"],
        "params": [{"id": "fast", "max_turns": 2}, {"id": "slow", "max_turns": 9}],
    }
    assert _ids(matrix) == ["fast", "slow"]


def test_matrix_equals_hand_written_configurations() -> None:
    matrix = {
        "harnesses": ["claude-code"],
        "models": ["m1", "m2"],
        "params": [{"max_turns": 4}],
        "repetitions": 3,
    }
    expanded = parse_config_mapping(_doc(matrix), "eval.yaml")
    by_hand = parse_config_mapping(
        {
            "project_name": "p",
            "tasks": ["tasks/t1.yaml"],
            "configurations": [
                {"id": "m1", "role": "baseline", "harness": "claude-code", "model": "m1",
                 "params": {"max_turns": 4}, "repetitions": 3},
                {"id": "m2", "role": "candidate", "harness": "claude-code", "model": "m2",
                 "params": {"max_turns": 4}, "repetitions": 3},
            ],
        },
        "eval.yaml",
    )
    assert expanded.config_hash == by_hand.config_hash
    assert [c.digest for c in expanded.configurations] == [c.digest for c in by_hand.configurations]


@pytest.mark.parametrize(
    ("matrix", "needle"),
    [
        ({"harness": ["echo"]}, "did you mean 'harnesses'"),
        ({"harnesses": ["echo"], "bogus": 1}, "matrix key entry 2"),
        ({}, "matrix.harnesses is required"),
        ({"harnesses": []}, "matrix.harnesses must not be empty"),
        ({"harnesses": "echo"}, "matrix.harnesses must be a list"),
        ({"harnesses": ["custom"]}, "matrix.harnesses[0]: harness: custom is not allowed"),
        ({"harnesses": ["nope"]}, "matrix.harnesses[0]"),
        ({"harnesses": ["echo"], "repetitions": 0}, "matrix.repetitions"),
        ({"harnesses": ["echo"], "repetitions": True}, "matrix.repetitions"),
        ({"harnesses": ["echo"], "environments": [{"id": "l"}]}, "not supported yet"),
        ({"harnesses": ["claude-code"], "models": ["a", "b"]}, "ok"),
        ({"harnesses": ["claude-code"], "params": [{"max_turns": 1}, {"max_turns": 2}]},
         "matrix.params[0] needs an explicit id"),
        ({"harnesses": ["claude-code"], "params": [{"id": "x"}, {"id": "x"}]},
         "matrix.params[1] has the same id as matrix.params[0]"),
        ({"harnesses": ["claude-code"], "params": [{"id": "a b"}, {"id": "c"}]}, "matrix.params[0].id"),
        ({"harnesses": ["claude-code"], "models": ["a b", "a-b"]},
         "matrix.models[1] has the same id as matrix.models[0]"),
        ({"harnesses": ["claude-code"], "models": ["  "]}, "matrix.models[0]"),
        ({"harnesses": ["claude-code"], "subjects": [{"kind": "skill", "path": "../x"}]}, "matrix.subjects[0]"),
        ({"harnesses": ["claude-code"], "params": [{"id": "p", "bogus": 1}]}, "matrix.params[0]"),
        ({"harnesses": ["echo"], "models": ["m"]}, "matrix.models[0]"),
    ],
)
def test_validation_errors_name_the_offending_value(matrix: dict[str, Any], needle: str) -> None:
    if needle == "ok":
        parse_config_mapping(_doc(matrix), "eval.yaml")
        return
    error = _error(matrix)
    assert needle in str(error)
    assert error.field is not None and error.field.startswith("matrix")


def test_unknown_key_text_is_never_echoed() -> None:
    error = _error({"harnesses": ["echo"], "MICRO_EVAL_SECRET_X=hunter2": 1})
    assert "hunter2" not in str(error)
    error = _error({"harnesses": ["claude-code"], "params": [{"id": "p", "hunter2": 1}]})
    assert "hunter2" not in str(error)


def test_generated_ids_that_collide_are_reported_with_both_combinations() -> None:
    subjects = [{"kind": "skill", "path": "x/s"}, {"kind": "skill", "path": "y/s"}]
    error = _error({"harnesses": ["echo"], "subjects": subjects})
    assert "matrix.subjects[1]" in str(error) or "subjects[1]" in str(error)
    # Cross-dimension collision: harness "echo" + model-less vs explicit id.
    error = _error({
        "harnesses": ["claude-code"],
        "models": ["a-b", "a"],
        "params": [{"id": "c"}, {"id": "b-c"}],
    })
    assert "same column id" in str(error) and "models[" in str(error)


def test_matrix_with_configurations_or_legacy_layout_is_rejected() -> None:
    assert "cannot both be set" in str(_error({"harnesses": ["echo"]}, configurations=[]))
    assert "legacy" in str(_error({"harnesses": ["echo"]}, baseline={}))
    assert "must be a mapping" in str(_error(["echo"]))


def test_column_count_is_capped() -> None:
    models = [f"m{i}" for i in range(MAX_MATRIX_COLUMNS + 1)]
    assert "limit" in str(_error({"harnesses": ["claude-code"], "models": models}))


# ---------------------------------------------------------------------------
# preview and editor
# ---------------------------------------------------------------------------


def _project(tmp_path: Path) -> Path:
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "t1.yaml").write_text("id: t1\ninput_payload: hello\nexpected_output: hello\n")
    return tmp_path


def _preview(project: Path, draft: Any):
    return runner.invoke(app, ["config", "preview", "--project", str(project)], input=json.dumps(draft))


def test_preview_expands_a_matrix_draft(tmp_path: Path) -> None:
    project = _project(tmp_path)
    draft = _doc({"harnesses": ["claude-code"], "models": ["m1", "m2"]})
    result = _preview(project, draft)
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["valid"] is True and payload["baseline_id"] == "m1"
    assert [c["id"] for c in payload["columns"]] == ["m1", "m2"]
    assert payload["columns"][1]["differing_dimensions"] == ["model"]
    assert "--model=m2" in payload["columns"][1]["argv"]


def test_preview_reports_matrix_errors_with_matrix_paths(tmp_path: Path) -> None:
    project = _project(tmp_path)
    cases = [
        (_doc({"harnesses": ["echo"], "models": ["m"]}), "matrix.models[0]"),
        (_doc({"harnesses": ["claude-code"], "params": [{"id": "a"}, {"id": "a"}]}), "matrix.params[1]"),
        (_doc({"harnesses": ["echo"], "bogus": 1}), "matrix"),
        (_doc({"harnesses": ["echo"]}, configurations=[]), "matrix"),
        (_doc({"harnesses": ["echo"], "subjects": [{"kind": "skill", "path": "skills/missing"}]}),
         "matrix.subjects[0]"),
    ]
    for draft, path in cases:
        result = _preview(project, draft)
        assert result.exit_code == 3, (draft, result.output)
        payload = json.loads(result.stdout)
        assert payload["valid"] is False
        assert payload["errors"][0]["path"] == path, payload["errors"]


def test_editor_text_save_validates_matrix_and_forms_refuse_it(tmp_path: Path) -> None:
    project = _project(tmp_path)
    good = yaml.safe_dump(_doc({"harnesses": ["echo"], "models": None}))
    with pytest.raises(ConfigEditError, match="matrix.models must be a list"):
        set_raw_config(project, good)
    ok = yaml.safe_dump(_doc({"harnesses": ["echo"]}))
    set_raw_config(project, ok)
    assert (project / "eval.yaml").read_text() == ok


# ---------------------------------------------------------------------------
# review round 1 (GRO-1286): legacy mix on save, per-column preview, slugs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["baseline", "candidate", "configurations"])
def test_editor_text_save_refuses_matrix_mixed_with_other_layouts(tmp_path: Path, key: str) -> None:
    project = _project(tmp_path)
    content = yaml.safe_dump(_doc({"harnesses": ["echo"]}, **{key: [] if key == "configurations" else {}}))
    with pytest.raises(ConfigEditError):
        set_raw_config(project, content)
    assert not (project / "eval.yaml").exists()


def test_preview_reports_every_broken_matrix_column_and_keeps_the_good_ones(tmp_path: Path) -> None:
    project = _project(tmp_path)
    params = [
        {"id": "bad1", "max_turns": 0},
        {"id": "ok", "max_turns": 2},
        {"id": "bad2", "permission_mode": "invalid"},
    ]
    result = _preview(project, _doc({"harnesses": ["claude-code"], "params": params}))
    assert result.exit_code == 3, result.output
    payload = json.loads(result.stdout)
    assert [error["path"] for error in payload["errors"]] == ["matrix.params[0]", "matrix.params[2]"]
    assert "matrix column 'bad1'" in payload["errors"][0]["message"]
    ok = [column for column in payload["columns"] if column["id"] == "ok"]
    assert ok and ok[0]["argv"] is not None


def test_a_single_model_without_a_slug_does_not_need_one() -> None:
    assert _ids({"harnesses": ["claude-code"], "models": ["中文"]}) == ["claude-code"]
    assert _ids({"harnesses": ["echo"], "subjects": [{"kind": "skill", "path": "skills/中文"}]}) == ["echo"]
    error = _error({"harnesses": ["claude-code"], "models": ["中文", "haiku"]})
    assert error.field == "matrix.models[0]"
    assert "no characters usable in a column id" in str(error)


# ---------------------------------------------------------------------------
# review round 2 (GRO-1286): unpaired surrogates and invalid UTF-8 input
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_json", "path"),
    [
        ('{"matrix": {"harnesses": ["claude-code"], "models": ["\\ud800"]}}', "matrix.models[0]"),
        ('{"configurations": [{"id": "a", "harness": "claude-code", "model": "\\ud800x"}]}',
         "configurations[0].model"),
        ('{"configurations": [{"id": "a", "harness": "echo", "params": {"\\ud800": 1}}]}',
         "configurations[0].params"),
    ],
)
def test_preview_refuses_unpaired_surrogates_as_a_draft_error(tmp_path: Path, raw_json: str, path: str) -> None:
    project = _project(tmp_path)
    result = runner.invoke(app, ["config", "preview", "--project", str(project)], input=raw_json)
    assert result.exit_code == 3, result.output
    assert json.loads(result.stdout)["errors"] == [
        {"path": path, "message": "text is not valid Unicode (unpaired surrogate)"}
    ]


def test_preview_rejects_invalid_utf8_stdin_without_a_traceback(tmp_path: Path) -> None:
    project = _project(tmp_path)
    result = runner.invoke(app, ["config", "preview", "--project", str(project)], input=b'{"a": "\xed\xa0\x80"}')
    assert result.exit_code == 1
    assert json.loads(result.stderr) == {"error": "stdin must be UTF-8 encoded JSON", "kind": "validation"}


def test_editor_text_save_refuses_unpaired_surrogates(tmp_path: Path) -> None:
    project = _project(tmp_path)
    with pytest.raises(ConfigEditError, match="unpaired surrogate"):
        set_raw_config(project, 'matrix:\n  harnesses: [echo]\n  models: ["\ud800"]\n')
    assert not (project / "eval.yaml").exists()


def test_surrogates_are_config_errors_in_the_loader_and_every_editor_write(tmp_path: Path) -> None:
    project = _project(tmp_path)
    with pytest.raises(ConfigError) as info:
        parse_config_mapping(_doc({"harnesses": ["claude-code"], "models": ["\ud800"]}), "eval.yaml")
    assert info.value.field == "matrix.models[0]"
    with pytest.raises(ConfigEditError, match="unpaired surrogate"):
        set_raw_config(project, 'matrix:\n  harnesses: [claude-code]\n  models: ["\\ud800"]\n')

    with pytest.raises(ConfigEditError, match="unpaired surrogate"):
        upsert_configuration(project, {"id": "a", "name": "a", "harness": "claude-code", "model": "\ud800"})
    assert not (project / "eval.yaml").exists()
    (project / "eval.yaml").write_text('configurations:\n  - {id: a, harness: claude-code, model: "\\ud800"}\n')
    result = runner.invoke(app, ["build-plan", "--workspace", str(project)])
    assert result.exit_code == 1 and "Traceback" not in result.output
    assert "unpaired surrogate" in result.output


def test_unknown_keys_never_enter_the_unicode_error_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:

    monkeypatch.setenv("MICRO_EVAL_SECRET_CANARY", "canary-surrogate-key")
    project = _project(tmp_path)
    with pytest.raises(ConfigEditError) as form:
        upsert_configuration(
            project, {"id": "a", "name": "a", "harness": "echo", "agent": {"name": "a"}, "canary-surrogate-key": "\ud800"}
        )
    escaped = "".join(f"\\u{ord(char):04x}" for char in "canary-surrogate-key")
    with pytest.raises(ConfigEditError) as text:
        set_raw_config(project, f'matrix:\n  harnesses: [echo]\n  "{escaped}": "\\ud800"\n')
    with pytest.raises(ConfigError) as load:
        parse_config_mapping(_doc({"harnesses": ["echo"], "canary-surrogate-key": "\ud800"}), "eval.yaml")
    for error in (form.value, text.value, load.value):
        assert "canary-surrogate-key" not in str(error)
    assert load.value.field == "matrix"


def test_a_yaml_alias_cycle_is_not_an_internal_error(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / "eval.yaml").write_text(
        "tasks: [tasks/t1.yaml]\nmatrix:\n  harnesses: [claude-code]\n  params:\n    - &loop {id: p, max_turns: *loop}\n"
    )
    for args in (["validate", "--config", str(project / "eval.yaml"), "--format", "json"],
                 ["build-plan", "--workspace", str(project)]):
        result = runner.invoke(app, args)
        assert result.exit_code == 1, result.output
        assert "RecursionError" not in result.output and "Traceback" not in result.output


def test_the_editor_reports_bad_text_next_to_an_alias_cycle_as_validation(tmp_path: Path) -> None:
    # GRO-1286 round 5: the secret scan runs first and must not recurse forever.
    project = _project(tmp_path)
    for content in (
        'description: "\\ud800"\nconfigurations: []\nextra: &loop {again: *loop}\n',
        'matrix:\n  harnesses: [echo]\n  bad_text: "\\ud800"\n  loop: &loop {again: *loop}\ntasks: [tasks/t1.yaml]\n',
    ):
        with pytest.raises(ConfigEditError) as caught:
            set_raw_config(project, content)
        assert "not valid Unicode" in str(caught.value)


def test_the_form_unicode_error_hides_a_secret_equal_to_a_field_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # GRO-1309 round 4: the path names schema fields only, but a declared
    # secret value can equal one of them.
    project = _project(tmp_path)
    monkeypatch.setenv("MICRO_EVAL_SECRET_FIELD", "models")
    with pytest.raises(ConfigEditError) as caught:
        upsert_configuration(project, {"id": "a", "name": "a", "harness": "echo", "agent": {"name": "a"}, "models": "\ud800"})
    assert "models" not in str(caught.value)
    assert "not valid Unicode" in str(caught.value)
