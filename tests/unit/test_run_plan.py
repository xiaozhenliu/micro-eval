"""Acceptance tests for RunPlan expansion."""

from pathlib import Path

import pytest

from micro_eval.config.loader import ConfigError, load_config, load_task_paths
from micro_eval.config.planner import build_run_plan

FIXTURES = Path(__file__).parent.parent / "fixtures"


def test_matrix_config_expands_tasks_configurations_repetitions():
    config_path = FIXTURES / "configs" / "eval_matrix.yaml"
    config = load_config(config_path)
    tasks = load_task_paths(config_path, config)

    plan = build_run_plan(config, tasks, max_concurrency=3)

    assert len(plan.cells) == 3
    assert plan.guardrails.max_concurrency == 3
    assert plan.replay_canonical is not None
    assert plan.replay_canonical.digest
    assert all(cell.cell_id.startswith(plan.run_id) for cell in plan.cells)


def test_replay_digest_includes_guardrails_digest():
    config_path = FIXTURES / "configs" / "eval_matrix.yaml"
    config = load_config(config_path)
    tasks = load_task_paths(config_path, config)
    first = build_run_plan(config, tasks)
    changed = config.model_copy(deep=True)
    changed.guardrails.timeout_s = config.guardrails.timeout_s + 1
    changed.config_hash = config.config_hash
    second = build_run_plan(changed, tasks)

    assert first.same_start_snapshot is not None
    assert second.same_start_snapshot is not None
    assert first.replay_canonical is not None
    assert second.replay_canonical is not None
    assert first.same_start_snapshot.guardrails_digest != second.same_start_snapshot.guardrails_digest
    assert first.replay_canonical.guardrails_digest != second.replay_canonical.guardrails_digest
    assert first.replay_canonical.digest != second.replay_canonical.digest


def test_legacy_config_bridge_expands_to_two_configurations():
    config_path = FIXTURES / "configs" / "eval_legacy.yaml"
    config = load_config(config_path)
    tasks = load_task_paths(config_path, config)
    plan = build_run_plan(config, tasks)

    assert [configuration.id for configuration in config.configurations] == ["baseline", "candidate"]
    assert len(plan.cells) == 2
    assert config.migration_warnings


# ---------------------------------------------------------------------------
# Subject plan-time evidence and replay stability (GRO-1062)
# ---------------------------------------------------------------------------


def _subject_project(tmp_path: Path, subject_yaml: str):
    import shutil

    fixtures = Path(__file__).parent.parent / "fixtures"
    shutil.copytree(fixtures / "subjects" / "marker-skill", tmp_path / "skills" / "marker-skill")
    (tmp_path / "tasks").mkdir(parents=True, exist_ok=True)
    (tmp_path / "tasks" / "t.yaml").write_text(
        "id: t\nname: T\ninput_payload: x\nworkspace:\n  type: blank\n", encoding="utf-8",
    )
    (tmp_path / "eval.yaml").write_text(
        "project_name: s\n"
        "configurations:\n"
        "  - id: a\n"
        "    name: a\n"
        "    agent: {name: echo, command: [cat]}\n"
        + subject_yaml,
        encoding="utf-8",
    )
    config = load_config(tmp_path / "eval.yaml")
    tasks = load_task_paths(tmp_path / "eval.yaml", config)
    return config, tasks


def test_snapshot_subjects_has_key_per_configuration(tmp_path: Path) -> None:
    config_path = FIXTURES / "configs" / "eval_matrix.yaml"
    config = load_config(config_path)
    tasks = load_task_paths(config_path, config)
    plan = build_run_plan(config, tasks)
    assert plan.same_start_snapshot is not None
    assert set(plan.same_start_snapshot.subjects) == {
        configuration.id for configuration in config.configurations
    }
    assert all(value is None for value in plan.same_start_snapshot.subjects.values())


def test_replay_digest_without_subject_matches_legacy_formula(tmp_path: Path) -> None:
    from micro_eval.models.ids import canonical_digest

    config_path = FIXTURES / "configs" / "eval_matrix.yaml"
    config = load_config(config_path)
    tasks = load_task_paths(config_path, config)
    plan = build_run_plan(config, tasks)
    replay = plan.replay_canonical
    assert replay is not None
    snapshot = plan.same_start_snapshot
    assert snapshot is not None
    legacy = canonical_digest({
        "tool_version": replay.tool_version,
        "config_hash": replay.config_hash,
        "task_ids": replay.task_ids,
        "task_revisions": replay.task_revisions,
        "configuration_ids": replay.configuration_ids,
        "configuration_digests": replay.configuration_digests,
        "workspace_fingerprint": replay.workspace_fingerprint,
        "guardrails_digest": replay.guardrails_digest,
        "max_concurrency": replay.max_concurrency,
        "setup_commands_digest": snapshot.setup_commands_digest,
    })
    assert replay.digest == legacy


def test_subject_replay_digest_changes_and_evidence_recorded(tmp_path: Path) -> None:
    from micro_eval.models.configuration import SubjectSpec

    config, tasks = _subject_project(tmp_path, "    subject: {kind: skill, path: skills/marker-skill}\n")
    plan = build_run_plan(config, tasks, project_root=tmp_path)
    assert plan.same_start_snapshot is not None
    assert plan.same_start_snapshot.subjects["a"] is not None

    stripped = config.model_copy(deep=True)
    stripped.configurations[0].subject = None
    stripped_plan = build_run_plan(stripped, tasks, project_root=tmp_path)
    assert stripped_plan.replay_canonical is not None
    assert plan.replay_canonical is not None
    assert plan.replay_canonical.digest != stripped_plan.replay_canonical.digest


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        ("symlink", "subject_symlink"),
        ("kind", "subject_kind_unsupported"),
    ],
)
def test_unsafe_subject_fails_plan_with_stable_reason(
    tmp_path: Path, mutation: str, reason: str
) -> None:
    import os as _os

    from micro_eval.models.configuration import SubjectSpec

    config, tasks = _subject_project(tmp_path, "    subject: {kind: skill, path: skills/marker-skill}\n")
    if mutation == "symlink":
        real = tmp_path / "skills" / "real"
        (tmp_path / "skills" / "marker-skill").rename(real)
        _os.symlink(real, tmp_path / "skills" / "marker-skill", target_is_directory=True)
    else:
        config.configurations[0] = config.configurations[0].model_copy(update={
            "subject": SubjectSpec(kind="prompt", path="skills/marker-skill"),
        })
    with pytest.raises(ConfigError) as excinfo:
        build_run_plan(config, tasks, project_root=tmp_path)
    assert excinfo.value.reason == reason
    assert str(tmp_path) not in str(excinfo.value)


def test_verify_inside_root_defense_reports_outside_root(tmp_path: Path) -> None:
    # The fd walk rejects symlinks first; the post-walk resolve comparison is
    # defense in depth and is exercised directly here.
    from micro_eval.engine.subjects import SubjectRoot, _verify_inside_root

    secret_dir = tmp_path / "outside"
    secret_dir.mkdir()
    (secret_dir / "SKILL.md").write_text("---\n---\n")
    inside = tmp_path / "inside"
    inside.mkdir()
    (inside / "linked").symlink_to(secret_dir, target_is_directory=True)

    root = SubjectRoot("project", inside.resolve())
    with pytest.raises(Exception) as excinfo:
        _verify_inside_root(root, __import__(
            "micro_eval.models.configuration", fromlist=["SubjectSpec"]
        ).SubjectSpec(kind="skill", path="linked"))
    assert getattr(excinfo.value, "reason", "") != "subject_not_found"
