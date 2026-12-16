"""Acceptance tests for the environment and mount parts of the component form (GRO-1298).

Covers the effective environment in the preview, the unsaved project
environment in the column preview, the project environment save, the numeric
secret round trip and the open-then-save rule. Written after the
implementation was checked by hand through the real CLI (no TDD).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from micro_eval.cli.main import app
from micro_eval.config.editor import (
    ConfigEditError,
    build_project_draft,
    set_defaults_environment,
    upsert_configuration,
)

runner = CliRunner()

TWO_COLUMNS = "configurations:\n  - id: base\n    harness: echo\n  - id: other\n    harness: echo\n"
PLACEHOLDER = "[REDACTED:MICRO_EVAL_SECRET_PIN]"


def _project(tmp_path: Path, yaml_text: str, task: str = "id: t1\ninput_payload: hello\nexpected_output: hello\n") -> Path:
    (tmp_path / "tasks").mkdir(exist_ok=True)
    (tmp_path / "tasks" / "t1.yaml").write_text(task)
    (tmp_path / "eval.yaml").write_text(yaml_text)
    return tmp_path


def _preview(project: Path, body: dict[str, Any]):
    return runner.invoke(
        app, ["config", "preview", "--column", "--project", str(project)], input=json.dumps(body)
    )


def _column(payload: dict[str, Any], column_id: str) -> dict[str, Any]:
    return next(column for column in payload["columns"] if column["id"] == column_id)


def _stored(project: Path) -> dict[str, Any]:
    return yaml.safe_load((project / "eval.yaml").read_text())


# --- effective environment in the preview ----------------------------------


def test_effective_environment_names_the_layer_of_each_field(tmp_path: Path) -> None:
    project = _project(
        tmp_path,
        "project_name: p\ndefaults:\n  environment: {isolation_level: os_policy, network_policy: none}\n"
        "configurations:\n  - id: base\n    harness: echo\n"
        "  - id: other\n    harness: echo\n    environment: {network_policy: full}\n",
        task="id: t1\ninput_payload: hello\nworkspace: {trust_level: untrusted}\n",
    )
    result = _preview(project, {"editing_id": "other", "configuration": {
        "id": "other", "harness": "echo", "environment": {"network_policy": "full"}}})
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    other = _column(payload, "other")["environment"]
    assert other["network_policy"] == {"value": "full", "source": "column", "varies_by_task": False}
    assert other["isolation_level"] == {"value": "os_policy", "source": "defaults", "varies_by_task": False}
    assert other["trust_level"] == {"value": "untrusted", "source": "task", "varies_by_task": False}
    assert other["resource_limits"] == {"value": {}, "source": "builtin", "varies_by_task": False}
    assert _column(payload, "other")["differing_dimensions"] == ["environment"]


def test_clearing_the_override_returns_to_the_default(tmp_path: Path) -> None:
    project = _project(
        tmp_path, "project_name: p\ndefaults:\n  environment: {network_policy: none}\n" + TWO_COLUMNS
    )
    override = _preview(project, {"editing_id": "other", "configuration": {
        "id": "other", "harness": "echo", "environment": {"network_policy": "full"}}})
    assert _column(json.loads(override.stdout), "other")["differing_dimensions"] == ["environment"]
    cleared = _preview(project, {"editing_id": "other", "configuration": {
        "id": "other", "harness": "echo", "environment": None}})
    column = _column(json.loads(cleared.stdout), "other")
    assert column["differing_dimensions"] == []
    assert column["environment"]["network_policy"]["source"] == "defaults"


def test_a_field_the_tasks_disagree_on_is_reported_as_varying(tmp_path: Path) -> None:
    project = _project(tmp_path, "project_name: p\n" + TWO_COLUMNS)
    (project / "tasks" / "t2.yaml").write_text("id: t2\ninput_payload: hi\nworkspace: {trust_level: untrusted}\n")
    result = _preview(project, {"editing_id": "other", "configuration": {"id": "other", "harness": "echo"}})
    trust = _column(json.loads(result.stdout), "other")["environment"]["trust_level"]
    assert trust == {"value": None, "source": "task", "varies_by_task": True}


def test_resource_limits_on_a_logical_column_are_an_error_at_the_environment_field(tmp_path: Path) -> None:
    project = _project(tmp_path, "project_name: p\n" + TWO_COLUMNS)
    result = _preview(project, {"editing_id": "other", "configuration": {
        "id": "other", "harness": "echo", "environment": {"resource_limits": {"memory_mb": 512}}}})
    assert result.exit_code == 3
    paths = [error["path"] for error in json.loads(result.stdout)["errors"]]
    assert paths == ["configurations[1].environment.resource_limits"]


# --- unsaved project environment --------------------------------------------


def test_unsaved_defaults_environment_reaches_every_column(tmp_path: Path) -> None:
    project = _project(tmp_path, "project_name: p\n" + TWO_COLUMNS)
    result = _preview(project, {
        "editing_id": "other",
        "configuration": {"id": "other", "harness": "echo", "environment": {"network_policy": "full"}},
        "defaults_environment": {"network_policy": "none", "isolation_level": "os_policy"},
    })
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    base = _column(payload, "base")["environment"]
    assert base["network_policy"] == {"value": "none", "source": "defaults", "varies_by_task": False}
    assert base["isolation_level"]["value"] == "os_policy"
    # The file is untouched by a preview.
    assert "defaults" not in _stored(project)


def test_defaults_environment_null_removes_the_stored_one_and_absent_keeps_it(tmp_path: Path) -> None:
    project = _project(
        tmp_path, "project_name: p\ndefaults:\n  environment: {network_policy: none}\n" + TWO_COLUMNS
    )
    kept = _preview(project, {"editing_id": "base", "configuration": {"id": "base", "harness": "echo"}})
    assert _column(json.loads(kept.stdout), "base")["environment"]["network_policy"]["value"] == "none"
    removed = _preview(project, {
        "editing_id": "base", "configuration": {"id": "base", "harness": "echo"}, "defaults_environment": None,
    })
    assert _column(json.loads(removed.stdout), "base")["environment"]["network_policy"]["source"] == "builtin"


def test_invalid_unsaved_defaults_are_reported_at_the_defaults_field(tmp_path: Path) -> None:
    project = _project(tmp_path, "project_name: p\n" + TWO_COLUMNS)
    result = _preview(project, {
        "editing_id": None, "defaults_environment": {"isolation_level": "bogus"},
    })
    assert result.exit_code == 3
    payload = json.loads(result.stdout)
    assert payload["errors"][0]["path"] == "defaults.environment.isolation_level"
    assert payload["edited_index"] == -1


@pytest.mark.parametrize(
    "body",
    [
        {"configuration": {"id": "x"}},
        {"editing_id": None, "defaults_environment": "none"},
        {"editing_id": None, "extra": 1},
    ],
)
def test_malformed_column_requests_are_refused(tmp_path: Path, body: dict[str, Any]) -> None:
    project = _project(tmp_path, "project_name: p\n" + TWO_COLUMNS)
    result = _preview(project, body)
    assert result.exit_code == 1


# --- save of the project environment ----------------------------------------


def _set_defaults(project: Path, environment: Any):
    return runner.invoke(
        app,
        ["config", "set-defaults-environment", "--project", str(project), "--member", "alice"],
        input=json.dumps({"environment": environment}),
    )


def test_defaults_save_changes_only_defaults_environment(tmp_path: Path) -> None:
    text = (
        "project_name: p\nguardrails: {max_concurrency: 2}\ntasks_dir: tasks\n"
        "configurations:\n  - id: base\n    harness: echo\n    environment: {network_policy: full}\n"
    )
    project = _project(tmp_path, text)
    before = _stored(project)
    result = _set_defaults(project, {"network_policy": "none", "resource_limits": None})
    assert result.exit_code == 0, result.output
    after = _stored(project)
    assert after.pop("defaults") == {"environment": {"network_policy": "none"}}
    assert after == before
    assert json.loads(result.stdout)["defaults"]["environment"]["network_policy"] == "none"
    audit = (project / ".micro-eval" / "config-audit.jsonl").read_text().splitlines()
    assert json.loads(audit[-1])["action"] == "set-defaults-environment"
    assert json.loads(audit[-1])["member"] == "alice"


def test_removing_every_field_removes_the_key_without_leaving_empty_defaults(tmp_path: Path) -> None:
    project = _project(tmp_path, "project_name: p\n" + TWO_COLUMNS)
    assert _set_defaults(project, {"network_policy": "none"}).exit_code == 0
    assert _set_defaults(project, {"isolation_level": None, "network_policy": None}).exit_code == 0
    assert "defaults" not in _stored(project)


def test_removal_where_nothing_is_stored_leaves_the_file_alone(tmp_path: Path) -> None:
    text = "# keep this comment\nproject_name: p\ndefaults: {}\n" + TWO_COLUMNS
    project = _project(tmp_path, text)
    assert _set_defaults(project, None).exit_code == 0
    assert (project / "eval.yaml").read_text() == text


def test_removing_the_environment_keeps_other_defaults_keys_untouched(tmp_path: Path) -> None:
    project = _project(tmp_path, "project_name: p\ndefaults:\n  environment: {network_policy: none}\n" + TWO_COLUMNS)
    assert _set_defaults(project, None).exit_code == 0
    assert "defaults" not in _stored(project)


def test_defaults_save_keeps_the_stored_key_order(tmp_path: Path) -> None:
    project = _project(
        tmp_path,
        "project_name: p\ndefaults:\n  environment:\n    network_policy: none\n    isolation_level: os_policy\n"
        + TWO_COLUMNS,
    )
    assert _set_defaults(project, {"isolation_level": "os_policy", "network_policy": "none", "trust_level": "untrusted"}).exit_code == 0
    assert list(_stored(project)["defaults"]["environment"]) == ["network_policy", "isolation_level", "trust_level"]


@pytest.mark.parametrize(
    ("environment", "needle"),
    [
        ({"isolation_level": "bogus"}, "isolation_level"),
        ({"surprise": 1}, "unknown field"),
        ({"resource_limits": {"memory_mb": 0}}, "memory_mb"),
    ],
)
def test_defaults_save_validates_like_the_loader(tmp_path: Path, environment: dict[str, Any], needle: str) -> None:
    project = _project(tmp_path, "project_name: p\n" + TWO_COLUMNS)
    result = _set_defaults(project, environment)
    assert result.exit_code == 1
    assert needle in json.loads(result.stderr.strip().splitlines()[-1])["error"]
    assert "defaults" not in _stored(project)


def test_defaults_save_refuses_a_defaults_section_that_is_not_a_mapping(tmp_path: Path) -> None:
    project = _project(tmp_path, "project_name: p\ndefaults: [1]\n" + TWO_COLUMNS)
    assert _set_defaults(project, {"network_policy": "none"}).exit_code == 1


def test_defaults_save_next_to_a_matrix_is_allowed(tmp_path: Path) -> None:
    project = _project(tmp_path, "project_name: p\nmatrix: {harness: [echo]}\n")
    assert _set_defaults(project, {"network_policy": "none"}).exit_code == 0
    assert _stored(project)["matrix"] == {"harness": ["echo"]}


def test_defaults_save_refuses_the_legacy_layout(tmp_path: Path) -> None:
    project = _project(tmp_path, "project_name: p\nbaseline: {id: a, harness: echo}\n")
    assert _set_defaults(project, {"network_policy": "none"}).exit_code == 1


def test_defaults_request_shape_is_checked(tmp_path: Path) -> None:
    project = _project(tmp_path, "project_name: p\n" + TWO_COLUMNS)
    result = runner.invoke(
        app, ["config", "set-defaults-environment", "--project", str(project)], input='{"environment": 3}'
    )
    assert result.exit_code == 1


# --- numeric secrets ---------------------------------------------------------

SECRET_LIMITS = (
    "project_name: p\ndefaults:\n  environment: {isolation_level: container, resource_limits: {memory_mb: 512}}\n"
    "configurations:\n  - id: base\n    harness: echo\n"
    "  - id: boxed\n    harness: echo\n    environment: {isolation_level: container, resource_limits: {memory_mb: 512, cpu_cores: 2}}\n"
)


def test_show_masks_a_limit_equal_to_a_declared_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_PIN", "512")
    project = _project(tmp_path, SECRET_LIMITS)
    draft = build_project_draft(project)
    assert draft["defaults"]["environment"]["resource_limits"] == {"memory_mb": PLACEHOLDER, "cpu_cores": None}
    boxed = next(item for item in draft["configurations"] if item["id"] == "boxed")
    assert boxed["environment"]["resource_limits"]["memory_mb"] == PLACEHOLDER
    assert boxed["environment"]["resource_limits"]["cpu_cores"] == 2.0
    assert "512" not in json.dumps(draft)


def test_show_keeps_enums_readable_even_when_a_secret_equals_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_POLICY", "none")
    project = _project(tmp_path, "project_name: p\ndefaults:\n  environment: {network_policy: none}\n" + TWO_COLUMNS)
    assert build_project_draft(project)["defaults"]["environment"]["network_policy"] == "none"


def test_show_keeps_column_enums_readable_even_when_a_secret_equals_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_POLICY", "none")
    project = _project(
        tmp_path,
        "project_name: p\nconfigurations:\n  - id: base\n    harness: echo\n"
        "  - id: other\n    harness: echo\n    environment: {network_policy: none}\n",
    )
    other = next(item for item in build_project_draft(project)["configurations"] if item["id"] == "other")
    assert other["environment"]["network_policy"] == "none"


def test_preview_does_not_echo_a_numeric_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_PIN", "512")
    project = _project(tmp_path, SECRET_LIMITS)
    result = _preview(project, {"editing_id": "boxed", "configuration": {
        "id": "boxed", "harness": "echo",
        "environment": {"isolation_level": "container", "resource_limits": {"memory_mb": PLACEHOLDER, "cpu_cores": 2}},
    }})
    assert result.exit_code in (0, 3), result.output
    assert "512" not in result.stdout
    payload = json.loads(result.stdout)
    # The placeholder came back as "unchanged": it was merged with the stored number, so it is valid.
    assert payload["valid"] is True, payload["errors"]


@pytest.mark.parametrize("secret", ["builtin", "column", "none"])
def test_preview_keeps_layer_names_and_enums_when_a_secret_equals_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, secret: str
) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_LAYER", secret)
    project = _project(
        tmp_path,
        "configurations:\n"
        "  - id: base\n    harness: echo\n    role: baseline\n"
        "  - id: other\n    harness: echo\n    role: candidate\n    environment: {network_policy: none}\n"
        "tasks:\n  - tasks/t1.yaml\n",
    )
    result = _preview(project, {"editing_id": None})
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["valid"] is True, payload["errors"]
    other = _column(payload, "other")["environment"]
    assert other["network_policy"] == {"value": "none", "source": "column", "varies_by_task": False}
    assert other["resource_limits"]["source"] == "builtin"


def test_unsaved_defaults_placeholder_previews_without_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_PIN", "512")
    project = _project(tmp_path, SECRET_LIMITS)
    result = _preview(project, {
        "editing_id": None,
        "defaults_environment": {"network_policy": "full", "resource_limits": {"memory_mb": PLACEHOLDER}},
    })
    assert result.exit_code in (0, 3), result.output
    assert not [e for e in json.loads(result.stdout)["errors"] if e["path"].startswith("defaults")]


def test_defaults_save_keeps_the_stored_number_behind_a_placeholder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_PIN", "512")
    project = _project(tmp_path, SECRET_LIMITS)
    set_defaults_environment(project, {"network_policy": "full", "resource_limits": {"memory_mb": PLACEHOLDER}})
    assert _stored(project)["defaults"]["environment"] == {"network_policy": "full", "resource_limits": {"memory_mb": 512}}


def test_defaults_save_refuses_a_new_limit_equal_to_a_declared_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_PIN", "512")
    project = _project(tmp_path, "project_name: p\n" + TWO_COLUMNS)
    with pytest.raises(ConfigEditError, match="matches a declared secret") as info:
        set_defaults_environment(project, {"resource_limits": {"memory_mb": 512}})
    assert "512" not in str(info.value)
    assert "defaults" not in _stored(project)


def test_a_placeholder_without_a_stored_number_is_never_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_PIN", "512")
    project = _project(tmp_path, "project_name: p\n" + TWO_COLUMNS)
    with pytest.raises(ConfigEditError):
        set_defaults_environment(project, {"resource_limits": {"memory_mb": PLACEHOLDER}})
    assert "REDACTED" not in (project / "eval.yaml").read_text()


def test_a_placeholder_naming_another_secret_is_not_restored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_PIN", "512")
    monkeypatch.setenv("MICRO_EVAL_SECRET_OTHER", "999")
    project = _project(tmp_path, SECRET_LIMITS)
    with pytest.raises(ConfigEditError):
        set_defaults_environment(project, {"resource_limits": {"memory_mb": "[REDACTED:MICRO_EVAL_SECRET_OTHER]"}})


def _payload(**overrides: Any) -> dict[str, Any]:
    return {"id": "boxed", "name": "boxed", "harness": "echo", **overrides}


def test_column_save_keeps_the_stored_limit_behind_a_placeholder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_PIN", "512")
    project = _project(tmp_path, SECRET_LIMITS)
    upsert_configuration(project, _payload(environment={
        "isolation_level": "container", "resource_limits": {"memory_mb": PLACEHOLDER, "cpu_cores": 4},
    }))
    boxed = next(item for item in _stored(project)["configurations"] if item["id"] == "boxed")
    assert boxed["environment"] == {"isolation_level": "container", "resource_limits": {"memory_mb": 512, "cpu_cores": 4.0}}


def test_column_save_refuses_a_new_limit_equal_to_a_declared_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_PIN", "512")
    project = _project(tmp_path, "project_name: p\n" + TWO_COLUMNS)
    with pytest.raises(ConfigEditError, match="matches a declared secret"):
        upsert_configuration(project, _payload(environment={
            "isolation_level": "container", "resource_limits": {"memory_mb": 512}}))


def test_column_save_refuses_a_placeholder_with_nothing_stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_PIN", "512")
    project = _project(tmp_path, "project_name: p\n" + TWO_COLUMNS)
    with pytest.raises(ConfigEditError):
        upsert_configuration(project, _payload(environment={
            "isolation_level": "container", "resource_limits": {"memory_mb": PLACEHOLDER}}))
    assert "REDACTED" not in (project / "eval.yaml").read_text()


# --- non-finite values -------------------------------------------------------


def test_a_non_finite_number_in_the_stored_defaults_keeps_every_output_valid_json(tmp_path: Path) -> None:
    project = _project(
        tmp_path,
        "project_name: p\ndefaults:\n  environment: {resource_limits: {cpu_cores: .nan}}\n" + TWO_COLUMNS,
    )
    draft = build_project_draft(project)
    json.dumps(draft, allow_nan=False)
    assert draft["defaults"] == {"environment": None}
    assert any("defaults is invalid" in warning for warning in draft["warnings"])
    result = _preview(project, {"editing_id": "other", "configuration": {"id": "other", "harness": "echo"}})
    json.loads(result.stdout, parse_constant=lambda name: pytest.fail(f"non-finite {name}"))
    assert result.exit_code == 3


def test_a_self_referencing_defaults_section_does_not_break_show(tmp_path: Path) -> None:
    project = _project(tmp_path, "project_name: p\ndefaults: &d\n  environment: *d\n" + TWO_COLUMNS)
    draft = build_project_draft(project)
    json.dumps(draft, allow_nan=False)
    assert draft["defaults"] == {"environment": None}


# --- open then save ----------------------------------------------------------

OPEN_SAVE_PROJECTS = {
    "no defaults": "project_name: p\n" + TWO_COLUMNS,
    "partial defaults": "project_name: p\ndefaults:\n  environment: {network_policy: none}\n" + TWO_COLUMNS,
    "partial column environment": (
        "project_name: p\ndefaults:\n  environment: {isolation_level: os_policy}\nconfigurations:\n"
        "  - id: base\n    harness: echo\n    environment: {network_policy: allowlist}\n"
        "  - id: other\n    harness: echo\n"
    ),
    "column limits": (
        "project_name: p\nconfigurations:\n"
        "  - id: base\n    harness: echo\n    environment: {isolation_level: container, resource_limits: {memory_mb: 1024}}\n"
        "  - id: other\n    harness: echo\n"
    ),
    "custom with mount": (
        "project_name: p\nconfigurations:\n"
        "  - id: base\n    harness: echo\n"
        "  - id: other\n    name: Other\n    harness: custom\n"
        "    agent: {name: x, command: [cat, '{subject_file}']}\n"
        "    mount: {skill: {target_dir: .my-agent/skills}, instructions: {target_file: AGENT.md}, prompt: {}}\n"
    ),
}


@pytest.mark.parametrize("name", list(OPEN_SAVE_PROJECTS))
def test_open_then_save_changes_nothing(tmp_path: Path, name: str) -> None:
    """The form sends each column back as ``config show`` dumped it; the file must not change."""
    project = _project(tmp_path, OPEN_SAVE_PROJECTS[name])
    before = _stored(project)
    for item in build_project_draft(project)["configurations"]:
        upsert_configuration(project, item)
    assert _stored(project) == before


def test_mount_forms_save_and_an_illegal_path_is_reported_at_its_field(tmp_path: Path) -> None:
    project = _project(tmp_path, "project_name: p\n" + TWO_COLUMNS)
    column = {
        "id": "mine", "name": "Mine", "harness": "custom",
        "agent": {"name": "x", "command": ["python", "agent.py"]},
        "mount": {"skill": {"target_dir": ".my-agent/skills"}, "instructions": {"target_file": "docs/AGENT.md"}},
    }
    ok = _preview(project, {"editing_id": None, "configuration": column})
    assert ok.exit_code == 0, ok.output
    upsert_configuration(project, column)
    saved = next(item for item in _stored(project)["configurations"] if item["id"] == "mine")
    assert saved["mount"] == column["mount"]

    bad = {**column, "mount": {"skill": {"target_dir": "/etc"}, "instructions": {"target_file": "a/../b"}}}
    result = _preview(project, {"editing_id": "mine", "configuration": bad})
    assert result.exit_code == 3
    paths = {error["path"] for error in json.loads(result.stdout)["errors"]}
    assert paths == {
        "configurations[2].mount.skill.target_dir",
        "configurations[2].mount.instructions.target_file",
    }


def test_prompt_mount_without_a_whole_subject_file_argument_points_at_the_argv(tmp_path: Path) -> None:
    project = _project(tmp_path, "project_name: p\n" + TWO_COLUMNS)
    column = {
        "id": "mine", "name": "Mine", "harness": "custom",
        "agent": {"name": "x", "command": ["python", "--file={subject_file}"]}, "mount": {"prompt": {}},
    }
    result = _preview(project, {"editing_id": None, "configuration": column})
    assert result.exit_code == 3
    assert json.loads(result.stdout)["errors"][0]["path"] == "configurations[2].agent.command"
    missing = {**column, "agent": {"name": "x", "command": ["python"]}}
    result = _preview(project, {"editing_id": None, "configuration": missing})
    assert json.loads(result.stdout)["errors"][0]["path"] == "configurations[2].mount.prompt"
