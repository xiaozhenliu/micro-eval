"""GRO-1250: dict-built payloads must satisfy their describe-only shapes.

``micro_eval.models.dto_shapes`` is the Python-side shape source that the
zod parity test compares against (via the JSON Schema snapshot). These tests
keep the shapes honest: real payloads validate, and the fields a shape names
exist on the spec the producer dumps.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from micro_eval.config.editor import DRAFT_SCHEMA_VERSION, build_project_draft, show_raw_config
from micro_eval.models.configuration import AgentSpec, ConfigurationSpec, SubjectSpec
from micro_eval.models.dto_shapes import (
    AgentDraft,
    ConfigurationDraft,
    ProjectDraft,
    RawConfig,
    SetRawResult,
    SubjectDraft,
    TaskDraft,
)
from micro_eval.models.task import TaskSpec

GOLDEN = Path(__file__).parent / "golden"


def test_draft_schema_version_literal_matches_producer() -> None:
    assert ProjectDraft.model_fields["schema_version"].annotation.__args__ == (DRAFT_SCHEMA_VERSION,)  # type: ignore[union-attr]


def test_project_draft_golden_matches_shape() -> None:
    payload = json.loads((GOLDEN / "project-draft.json").read_text(encoding="utf-8"))
    draft = ProjectDraft.model_validate(payload)
    assert draft.configurations and draft.tasks and draft.tasks[0].task is not None


def test_draft_with_errors_matches_shape(tmp_path: Path) -> None:
    (tmp_path / "eval.yaml").write_text(
        "project_name: demo\n"
        "configurations:\n"
        "  - id: ok\n    name: ok\n    agent: {name: a, command: [cat]}\n"
        "  - id: broken\n    name: broken\n"
        "tasks:\n  - tasks/missing.yaml\n",
        encoding="utf-8",
    )
    draft = ProjectDraft.model_validate(build_project_draft(tmp_path))
    assert [e.id for e in draft.configuration_errors] == ["broken"]
    assert draft.configurations[0].id == "ok"
    assert any(entry.error and entry.task is None for entry in draft.tasks)


def test_raw_config_matches_shape(tmp_path: Path) -> None:
    (tmp_path / "eval.yaml").write_text("project_name: demo\n", encoding="utf-8")
    assert RawConfig.model_validate(show_raw_config(tmp_path)).redacted is False
    (tmp_path / "empty").mkdir()
    assert RawConfig.model_validate(show_raw_config(tmp_path / "empty")).content == ""


def test_draft_shape_fields_exist_on_dumped_specs() -> None:
    for shape, spec in (
        (ConfigurationDraft, ConfigurationSpec),
        (AgentDraft, AgentSpec),
        (SubjectDraft, SubjectSpec),
        (TaskDraft, TaskSpec),
    ):
        assert set(shape.model_fields) <= set(spec.model_fields), shape.__name__


def test_shapes_do_not_coerce_wrong_json_types(tmp_path: Path) -> None:
    (tmp_path / "eval.yaml").write_text("project_name: demo\n", encoding="utf-8")
    raw = show_raw_config(tmp_path)
    with pytest.raises(ValidationError):
        RawConfig.model_validate({**raw, "redacted": "false"})
    payload = json.loads((GOLDEN / "project-draft.json").read_text(encoding="utf-8"))
    payload["configurations"][0]["repetitions"] = "1"
    with pytest.raises(ValidationError):
        ProjectDraft.model_validate(payload)
    for wrong in (1, 1.0, "true", None):
        with pytest.raises(ValidationError):
            SetRawResult.model_validate({"saved": wrong})
    assert SetRawResult.model_validate({"saved": True}).saved is True
