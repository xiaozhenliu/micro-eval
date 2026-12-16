"""GRO-1292: column-level environment (resolution, validation, snapshot, digests).

Acceptance and regression coverage for architecture.md section 3.4.2:
the four lookup layers, per-cell environments in the plan, the validation
errors, digest stability for legacy projects and the environment dimension.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from micro_eval.config.loader import ConfigError, load_config, load_task_paths
from micro_eval.config.planner import build_run_plan
from micro_eval.decision.comparability import differing_dimensions
from micro_eval.models.column_environment import EffectiveEnvironment
from micro_eval.models.task import IsolationLevel, NetworkPolicy, TrustLevel

ECHO = "{python}"


def _project(
    root: Path,
    *,
    task_workspace: str = "  type: blank\n",
    defaults: str = "",
    columns: str,
    extra: str = "",
) -> Path:
    (root / "tasks").mkdir(parents=True, exist_ok=True)
    (root / "tasks" / "t1.yaml").write_text(
        f"id: t1\nname: t1\ninput_payload: hi\nworkspace:\n{task_workspace}", encoding="utf-8"
    )
    (root / "eval.yaml").write_text(
        f"project_name: env-test\n{defaults}configurations:\n{columns}{extra}tasks_dir: tasks\n",
        encoding="utf-8",
    )
    return root / "eval.yaml"


def _plan(path: Path):
    config = load_config(path)
    tasks = load_task_paths(path, config)
    return config, tasks, build_run_plan(config, tasks, project_root=path.parent)


def _env(plan, configuration_id: str) -> EffectiveEnvironment:
    cells = [cell for cell in plan.cells if cell.configuration.id == configuration_id]
    assert cells
    return cells[0].environment


TWO_ECHO = "  - id: a\n    harness: echo\n  - id: b\n    harness: echo\n"


# --- the four lookup layers -------------------------------------------------


def test_builtin_default_is_logical_trusted_no_policy(tmp_path: Path) -> None:
    _, _, plan = _plan(_project(tmp_path, columns=TWO_ECHO))
    env = _env(plan, "a")
    assert env.isolation_level == IsolationLevel.logical
    assert env.trust_level == TrustLevel.trusted
    assert env.network_policy is None
    assert env.resource_limits == {}


def test_legacy_task_fields_still_apply(tmp_path: Path) -> None:
    workspace = "  type: blank\n  network_policy: none\n  trust_level: untrusted\n"
    _, _, plan = _plan(_project(tmp_path, task_workspace=workspace, columns=TWO_ECHO))
    for column in ("a", "b"):
        env = _env(plan, column)
        assert env.network_policy == NetworkPolicy.none
        assert env.trust_level == TrustLevel.untrusted
        assert env.isolation_level == IsolationLevel.logical


def test_defaults_environment_beats_the_task_fields(tmp_path: Path) -> None:
    workspace = "  type: blank\n  network_policy: none\n  trust_level: untrusted\n"
    defaults = "defaults:\n  environment: {network_policy: full}\n"
    _, _, plan = _plan(_project(tmp_path, task_workspace=workspace, defaults=defaults, columns=TWO_ECHO))
    env = _env(plan, "a")
    assert env.network_policy == NetworkPolicy.full
    # A field defaults.environment does not set still falls through to the task.
    assert env.trust_level == TrustLevel.untrusted
    assert any("overridden by defaults.environment" in c for c in plan.same_start_snapshot.caveats)


def test_column_environment_beats_defaults_and_task_per_field(tmp_path: Path) -> None:
    workspace = "  type: blank\n  network_policy: none\n  trust_level: untrusted\n"
    defaults = "defaults:\n  environment: {network_policy: full, trust_level: semi_trusted}\n"
    columns = (
        "  - id: a\n    harness: echo\n    environment: {network_policy: allowlist}\n"
        "  - id: b\n    harness: echo\n"
    )
    _, _, plan = _plan(_project(tmp_path, task_workspace=workspace, defaults=defaults, columns=columns))
    a, b = _env(plan, "a"), _env(plan, "b")
    assert a.network_policy == NetworkPolicy.allowlist
    assert a.trust_level == TrustLevel.semi_trusted  # from defaults
    assert b.network_policy == NetworkPolicy.full  # b does not inherit a's setting
    assert b.trust_level == TrustLevel.semi_trusted


def test_columns_differing_only_in_environment_get_their_own_cells(tmp_path: Path) -> None:
    columns = (
        "  - id: open\n    harness: echo\n    environment: {network_policy: full}\n"
        "  - id: closed\n    harness: echo\n    environment: {network_policy: none}\n"
    )
    _, _, plan = _plan(_project(tmp_path, columns=columns))
    assert _env(plan, "open").network_policy == NetworkPolicy.full
    assert _env(plan, "closed").network_policy == NetworkPolicy.none
    snapshot = plan.same_start_snapshot
    assert snapshot.environments["open"]["t1"].network_policy == NetworkPolicy.full
    assert snapshot.environments["closed"]["t1"].network_policy == NetworkPolicy.none
    # No "mixed" summary any more: the summary is empty when columns differ.
    assert snapshot.network_policy is None
    digests = snapshot.dimension_digests
    assert differing_dimensions(digests["open"], digests["closed"]) == ["environment"]


def test_effective_workspace_applies_the_cell_environment(tmp_path: Path) -> None:
    columns = (
        "  - id: open\n    harness: echo\n    environment: {network_policy: full}\n"
        "  - id: closed\n    harness: echo\n    environment: {network_policy: none}\n"
    )
    _, _, plan = _plan(_project(tmp_path, columns=columns))
    by_id = {cell.configuration.id: cell for cell in plan.cells}
    assert by_id["open"].effective_workspace().network_policy == NetworkPolicy.full
    assert by_id["closed"].effective_workspace().network_policy == NetworkPolicy.none
    # The shared task object is never rewritten.
    assert by_id["closed"].task.workspace.model_fields_set == by_id["open"].task.workspace.model_fields_set


# --- validation -------------------------------------------------------------


def test_conversational_task_with_non_logical_environment_is_rejected(tmp_path: Path) -> None:
    path = _project(
        tmp_path,
        columns="  - id: a\n    harness: echo\n    environment: {isolation_level: os_policy}\n",
        extra="judge: {enabled: true, provider: deepeval_conversational}\n",
    )
    (tmp_path / "tasks" / "t1.yaml").write_text(
        "id: t1\nname: t1\ninput_payload: hi\nscenario: sc\nworkspace:\n  type: blank\n", encoding="utf-8"
    )
    config = load_config(path)
    tasks = load_task_paths(path, config)
    with pytest.raises(ConfigError) as excinfo:
        build_run_plan(config, tasks, project_root=tmp_path)
    assert excinfo.value.reason == "conversational_requires_logical"


def test_conversational_task_with_legacy_non_logical_task_field_is_rejected(tmp_path: Path) -> None:
    path = _project(
        tmp_path,
        task_workspace="  type: blank\n  isolation_level: os_policy\n",
        columns=TWO_ECHO,
        extra="judge: {enabled: true, provider: deepeval_conversational}\n",
    )
    (tmp_path / "tasks" / "t1.yaml").write_text(
        "id: t1\nname: t1\ninput_payload: hi\nscenario: sc\nworkspace:\n  type: blank\n  isolation_level: os_policy\n",
        encoding="utf-8",
    )
    config = load_config(path)
    tasks = load_task_paths(path, config)
    with pytest.raises(ConfigError) as excinfo:
        build_run_plan(config, tasks, project_root=tmp_path)
    assert excinfo.value.reason == "conversational_requires_logical"


@pytest.mark.parametrize("level", ["logical", "os_policy", "vm"])
def test_resource_limits_without_an_enforcing_provider_are_rejected(tmp_path: Path, level: str) -> None:
    columns = (
        f"  - id: a\n    harness: echo\n    environment: {{isolation_level: {level}, "
        "resource_limits: {memory_mb: 512}}\n"
    )
    path = _project(tmp_path, columns=columns)
    config = load_config(path)
    tasks = load_task_paths(path, config)
    with pytest.raises(ConfigError) as excinfo:
        build_run_plan(config, tasks, project_root=tmp_path)
    assert excinfo.value.reason == "resource_limit_not_enforced"


def test_container_resource_limits_are_accepted_and_recorded(tmp_path: Path) -> None:
    columns = (
        "  - id: a\n    harness: echo\n    environment: {isolation_level: container, "
        "resource_limits: {memory_mb: 512, cpu_cores: 1.5}}\n"
    )
    _, _, plan = _plan(_project(tmp_path, columns=columns))
    assert _env(plan, "a").resource_limits == {"memory_mb": 512, "cpu_cores": 1.5}


@pytest.mark.parametrize(
    "environment",
    ["{bogus: 1}", "{resource_limits: {disk_gb: 4}}", "{isolation_level: nope}", "{resource_limits: {memory_mb: 0}}"],
)
def test_invalid_environment_is_a_validation_error(tmp_path: Path, environment: str) -> None:
    path = _project(tmp_path, columns=f"  - id: a\n    harness: echo\n    environment: {environment}\n")
    with pytest.raises(ConfigError):
        load_config(path)


def test_unknown_environment_key_is_not_echoed(tmp_path: Path) -> None:
    path = _project(tmp_path, columns="  - id: a\n    harness: echo\n    environment: {sk-secret-123: 1}\n")
    with pytest.raises(ConfigError) as excinfo:
        load_config(path)
    assert "sk-secret-123" not in str(excinfo.value)


def test_unknown_defaults_key_is_rejected(tmp_path: Path) -> None:
    path = _project(tmp_path, defaults="defaults:\n  bogus: 1\n", columns=TWO_ECHO)
    with pytest.raises(ConfigError):
        load_config(path)


# --- digests and legacy compatibility ---------------------------------------


def test_legacy_project_hash_and_digests_ignore_the_new_fields(tmp_path: Path) -> None:
    path = _project(tmp_path, columns=TWO_ECHO)
    config = load_config(path)
    assert config.defaults is None
    assert all(column.environment is None for column in config.configurations)
    # Declaring the same value through defaults changes the config hash: the
    # hash only covers defaults when the project declares it.
    with_defaults = _project(
        tmp_path / "other", defaults="defaults:\n  environment: {network_policy: none}\n", columns=TWO_ECHO
    )
    assert load_config(with_defaults).config_hash != config.config_hash


def test_environment_digest_is_stable_without_limits(tmp_path: Path) -> None:
    _, tasks, plan = _plan(_project(tmp_path, columns=TWO_ECHO))
    digests = plan.same_start_snapshot.dimension_digests
    assert digests["a"]["environment"] == digests["b"]["environment"]
    assert "resource_limits" not in _env(plan, "a").digest_material()


def test_environment_dimension_differs_when_only_limits_differ(tmp_path: Path) -> None:
    columns = (
        "  - id: a\n    harness: echo\n    environment: {isolation_level: container}\n"
        "  - id: b\n    harness: echo\n    environment: {isolation_level: container, "
        "resource_limits: {memory_mb: 512}}\n"
    )
    _, _, plan = _plan(_project(tmp_path, columns=columns))
    digests = plan.same_start_snapshot.dimension_digests
    assert differing_dimensions(digests["a"], digests["b"]) == ["environment"]


# --- snapshot gate ----------------------------------------------------------


def _snapshot(environments: dict[str, dict[str, EffectiveEnvironment]]):
    from micro_eval.models.environment import SameStartSnapshot

    return SameStartSnapshot(
        workspace_type="blank", config_hash="h", python_version="3", timestamp="t",
        environments=environments,
    )


def _failed_setup_cell():
    from micro_eval.models.environment import CellSnapshot

    return CellSnapshot(
        workspace_path="/tmp/x", git_commit=None, dirty=None, setup_exit_code=1,
        timestamp="t", cleanup_status="cleaned",
    )


def test_gate_does_not_flag_a_setup_failure_when_environments_differ() -> None:
    from micro_eval.engine.workspace import evaluate_snapshot_gate

    intended = _snapshot({
        "open": {"t1": EffectiveEnvironment(network_policy=NetworkPolicy.full)},
        "closed": {"t1": EffectiveEnvironment(network_policy=NetworkPolicy.none)},
    })
    result = evaluate_snapshot_gate(intended, _failed_setup_cell(), task_id="t1", configuration_id="closed")
    assert "setup_exit_code" not in result.mismatch_fields
    assert any("setup failed in this column's own environment" in c for c in result.caveats)


def test_gate_still_flags_a_setup_failure_when_environments_are_equal() -> None:
    from micro_eval.engine.workspace import evaluate_snapshot_gate

    same = EffectiveEnvironment(network_policy=NetworkPolicy.none)
    intended = _snapshot({"a": {"t1": same}, "b": {"t1": same.model_copy()}})
    result = evaluate_snapshot_gate(intended, _failed_setup_cell(), task_id="t1", configuration_id="a")
    assert "setup_exit_code" in result.mismatch_fields


# --- editor / preview -------------------------------------------------------


def test_preview_validates_defaults_environment(tmp_path: Path) -> None:
    from micro_eval.config.preview import preview_draft

    document = {
        "project_name": "p",
        "defaults": {"environment": {"network_policy": "bogus"}},
        "configurations": [{"id": "a", "harness": "echo"}],
        "tasks_dir": "tasks",
    }
    result = preview_draft(document, tmp_path)
    assert result["valid"] is False
    assert any("defaults" in json_text for json_text in map(str, result.get("errors", [])))


# --- decision ---------------------------------------------------------------


def test_role_less_columns_with_declared_environment_differences_stay_comparable_on_isolation() -> None:
    import json

    from micro_eval.decision.summary import _declared_environments_differ
    from micro_eval.models.run import RunRecord

    golden = Path(__file__).resolve().parents[1] / "contract" / "golden" / "run-environments.json"
    record = RunRecord.model_validate(json.loads(golden.read_text(encoding="utf-8")))
    assert record.configuration_roles == {}
    assert _declared_environments_differ(record) is True
    snapshot = record.same_start_snapshot
    same = snapshot.dimension_digests["a"]["environment"]
    snapshot.dimension_digests["b"]["environment"] = same
    assert _declared_environments_differ(record) is False


# --- review regressions: same-column setup, undeclared network summary ------


def _ok_setup_cell():
    from micro_eval.models.environment import CellSnapshot

    return CellSnapshot(
        workspace_path="/tmp/x", git_commit=None, dirty=None, setup_exit_code=0,
        timestamp="t", cleanup_status="cleaned",
    )


def _differing_columns():
    return _snapshot({
        "a": {"t1": EffectiveEnvironment(network_policy=NetworkPolicy.full)},
        "b": {"t1": EffectiveEnvironment(network_policy=NetworkPolicy.none)},
    })


def test_gate_flags_a_setup_failure_when_a_sibling_of_the_same_column_succeeded() -> None:
    from micro_eval.engine.workspace import evaluate_snapshot_gate

    result = evaluate_snapshot_gate(
        _differing_columns(), _failed_setup_cell(), task_id="t1", configuration_id="b",
        sibling_setup_failed=[False],
    )
    assert "setup_exit_code" in result.mismatch_fields


def test_gate_flags_a_success_when_a_sibling_of_the_same_column_failed() -> None:
    from micro_eval.engine.workspace import evaluate_snapshot_gate

    result = evaluate_snapshot_gate(
        _differing_columns(), _ok_setup_cell(), task_id="t1", configuration_id="b",
        sibling_setup_failed=[True],
    )
    assert "setup_exit_code" in result.mismatch_fields


def test_gate_excuses_a_column_whose_cells_all_fail_setup() -> None:
    from micro_eval.engine.workspace import evaluate_snapshot_gate

    result = evaluate_snapshot_gate(
        _differing_columns(), _failed_setup_cell(), task_id="t1", configuration_id="b",
        sibling_setup_failed=[True, True],
    )
    assert result.mismatch_fields == []


def _network_summary(environments):
    from micro_eval.engine.workspace import build_same_start_snapshot
    from micro_eval.models.task import TaskSpec, WorkspaceSpec

    task = TaskSpec(id="t1", name="t1", input_payload="", workspace=WorkspaceSpec())
    return build_same_start_snapshot(
        project_root=Path("."), tasks=[task], config_hash="h", configuration_digests={},
        task_revisions={"t1": "r"}, python_version="3", guardrails_digest="g",
        timestamp="t", environments=environments,
    ).network_policy


def test_network_summary_is_empty_when_one_column_leaves_it_undeclared() -> None:
    declared = EffectiveEnvironment(network_policy=NetworkPolicy.none)
    undeclared = EffectiveEnvironment()
    assert _network_summary({"a": {"t1": undeclared}, "b": {"t1": declared}}) is None
    assert _network_summary({"a": {"t1": declared}, "b": {"t1": declared.model_copy()}}) == "none"
    assert _network_summary({"a": {"t1": undeclared}, "b": {"t1": undeclared.model_copy()}}) is None
