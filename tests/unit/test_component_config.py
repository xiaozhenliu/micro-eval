"""GRO-1285: component fields in eval.yaml (harness / model / params)."""

from __future__ import annotations

from pathlib import Path

import pytest

from micro_eval.config.dimensions import compute_dimension_digests
from micro_eval.config.editor import _upsert_configuration_locked, load_raw_eval_yaml
from micro_eval.config.loader import ConfigError, load_config, load_task_paths
from micro_eval.config.planner import build_run_plan
from micro_eval.decision.comparability import differing_dimensions
from micro_eval.engine.adapter import Redactor
from micro_eval.models.ids import canonical_digest

TASK = "id: t1\nname: t1\ninput_payload: hello\nexpected_output: hello\n"


def _project(tmp_path: Path, columns: str, extra: str = "") -> Path:
    (tmp_path / "tasks").mkdir(exist_ok=True)
    (tmp_path / "tasks" / "t1.yaml").write_text(TASK, encoding="utf-8")
    path = tmp_path / "eval.yaml"
    path.write_text(f"project_name: comp\nconfigurations:\n{columns}\ntasks_dir: tasks\n{extra}", encoding="utf-8")
    return path


def _digests(config, tmp_path: Path):
    tasks = load_task_paths(tmp_path / "eval.yaml", config)
    return compute_dimension_digests(
        config.configurations, tasks=tasks, subjects={}, redactor=Redactor({}),
    )


def test_component_column_derives_agent_and_defaults_names(tmp_path: Path) -> None:
    path = _project(tmp_path, "  - id: a\n    harness: claude-code\n    model: sonnet\n")
    spec = load_config(path).configurations[0]
    assert spec.harness == "claude-code" and spec.model == "sonnet"
    assert spec.agent.command[:6] == ["claude", "-p", "--setting-sources", "project", "--output-format", "json"]
    assert "--model=sonnet" in spec.agent.command
    assert spec.agent.name == "claude-code" and spec.name == "a"
    assert spec.result_format == "claude_json"


@pytest.mark.parametrize(
    ("agent_yaml", "message"),
    [
        ("agent: {command: [claude, -p]}", "configuration 'a': agent.command is only allowed for harness: custom"),
        ("agent: {input_mode: file}", "agent.input_mode is only allowed for harness: custom"),
        ("agent: {output_mode: directory}", "agent.output_mode is only allowed for harness: custom"),
        ("command: [claude]", "agent.command is only allowed for harness: custom"),
    ],
)
def test_agent_invocation_fields_are_custom_only(tmp_path: Path, agent_yaml: str, message: str) -> None:
    path = _project(tmp_path, f"  - id: a\n    harness: claude-code\n    {agent_yaml}\n")
    with pytest.raises(ConfigError, match=message):
        load_config(path)


@pytest.mark.parametrize("agent_yaml", [
    "agent: {command: [claude, -p, --setting-sources, project, --output-format, json, "
    "--permission-mode, acceptEdits, --max-turns, '10']}",
    "agent: {input_mode: stdin}",
    "agent: {output_mode: stdout}",
])
def test_user_yaml_cannot_author_a_value_equal_to_the_derived_one(tmp_path: Path, agent_yaml: str) -> None:
    path = _project(tmp_path, f"  - id: a\n    harness: claude-code\n    {agent_yaml}\n")
    with pytest.raises(ConfigError, match="agent.(command|input_mode|output_mode) is only allowed for harness: custom"):
        load_config(path)


@pytest.mark.parametrize("value", ["[]", "false", "0", "abc", "[1]"])
@pytest.mark.parametrize("harness", ["claude-code", "echo", "custom"])
def test_wrong_shaped_params_are_a_validation_error(tmp_path: Path, harness: str, value: str) -> None:
    agent = "    agent: {command: [cat]}\n" if harness == "custom" else ""
    path = _project(tmp_path, f"  - id: a\n    harness: {harness}\n{agent}    params: {value}\n")
    with pytest.raises(ConfigError, match="configuration 'a': params must be a mapping"):
        load_config(path)


def test_null_or_omitted_params_mean_defaults(tmp_path: Path) -> None:
    path = _project(tmp_path, "  - id: a\n    harness: claude-code\n    params: null\n  - id: b\n    harness: claude-code\n")
    assert [c.params for c in load_config(path).configurations] == [{}, {}]


def test_unknown_param_name_is_never_echoed(tmp_path: Path) -> None:
    for name in ("review-secret-1285", "x y", "reviewsecret1285"):
        path = _project(tmp_path, f"  - id: a\n    harness: claude-code\n    params: {{'{name}': 1}}\n")
        with pytest.raises(ConfigError) as caught:
            load_config(path)
        assert name not in str(caught.value), str(caught.value)
        assert "params entry 1 is not a parameter of harness: claude-code" in str(caught.value)


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ("params: {max_turns: lots}", "configuration 'a': params.max_turns must be an integer"),
        ("params: {nope: 1}", "params entry 1 is not a parameter of harness: claude-code"),
        ("model: ''", "configuration 'a': model must be a non-empty string"),
        ("harness: gemini-cli", "configuration 'a': harness must be one of"),
    ],
)
def test_invalid_component_fields_name_the_field(tmp_path: Path, fields: str, message: str) -> None:
    base = "harness: claude-code" if "harness:" not in fields else ""
    path = _project(tmp_path, f"  - id: a\n    {base}\n    {fields}\n")
    with pytest.raises(ConfigError, match=message):
        load_config(path)


def test_model_and_params_are_rejected_on_custom_and_argv_columns(tmp_path: Path) -> None:
    custom = "agent: {name: w, command: [cat]}"
    for harness_line in ("harness: custom", ""):
        path = _project(tmp_path, f"  - id: a\n    {harness_line}\n    {custom}\n    model: sonnet\n")
        with pytest.raises(ConfigError, match="model is not supported for harness: custom"):
            load_config(path)
    path = _project(tmp_path, f"  - id: a\n    {custom}\n    params: {{max_turns: 1}}\n")
    with pytest.raises(ConfigError, match="params entry 1 is not a parameter of harness: custom"):
        load_config(path)


def test_argv_column_is_read_as_custom_without_rewriting(tmp_path: Path) -> None:
    path = _project(tmp_path, "  - id: a\n    name: a\n    agent: {name: x, command: [cat]}\n")
    config = load_config(path)
    spec = config.configurations[0]
    assert spec.harness is None and spec.model is None and spec.params == {}
    assert spec.agent.command == ["cat"]
    digests = _digests(config, tmp_path)["a"]
    # Transitional rule kept: the empty-input digests of a custom column.
    assert digests["model"] == canonical_digest("")
    assert digests["params"] == canonical_digest({})


def test_explicit_custom_has_the_same_digests_as_an_argv_column(tmp_path: Path) -> None:
    argv = _project(tmp_path, "  - id: a\n    name: a\n    agent: {name: x, command: [cat]}\n")
    argv_digests = _digests(load_config(argv), tmp_path)["a"]
    explicit = _project(tmp_path, "  - id: a\n    name: a\n    harness: custom\n    agent: {name: x, command: [cat]}\n")
    assert _digests(load_config(explicit), tmp_path)["a"] == argv_digests


def _two(tmp_path: Path, a: str, b: str):
    path = _project(tmp_path, f"  - id: a\n    harness: claude-code\n    {a}\n  - id: b\n    harness: claude-code\n    {b}\n")
    digests = _digests(load_config(path), tmp_path)
    return digests["a"], digests["b"]


def test_columns_differing_only_in_model(tmp_path: Path) -> None:
    left, right = _two(tmp_path, "model: sonnet", "model: opus")
    assert differing_dimensions(left, right) == ["model"]


def test_columns_differing_only_in_params(tmp_path: Path) -> None:
    left, right = _two(tmp_path, "params: {max_turns: 3}", "params: {max_turns: 4}")
    assert differing_dimensions(left, right) == ["params"]


def test_model_is_not_normalized(tmp_path: Path) -> None:
    left, right = _two(tmp_path, "model: sonnet", "model: Sonnet")
    assert differing_dimensions(left, right) == ["model"]


def test_default_params_written_explicitly_do_not_differ(tmp_path: Path) -> None:
    left, right = _two(tmp_path, "params: {}", "params: {max_turns: 10, permission_mode: acceptEdits}")
    assert differing_dimensions(left, right) == []


def test_different_harnesses_fold_into_agent(tmp_path: Path) -> None:
    path = _project(tmp_path, "  - id: a\n    harness: claude-code\n  - id: b\n    harness: echo\n")
    digests = _digests(load_config(path), tmp_path)
    assert differing_dimensions(digests["a"], digests["b"]) == ["agent"]


def test_agent_env_still_distinguishes_component_columns(tmp_path: Path) -> None:
    left, right = _two(tmp_path, "", "agent: {env: {MODE: fast}}")
    assert differing_dimensions(left, right) == ["agent"]


def test_plan_records_redacted_derived_argv_for_component_columns_only(tmp_path: Path) -> None:
    path = _project(
        tmp_path,
        "  - id: a\n    harness: claude-code\n    model: sonnet\n"
        "  - id: b\n    name: b\n    agent: {name: x, command: [cat]}\n",
    )
    config = load_config(path)
    plan = build_run_plan(config, load_task_paths(path, config), project_root=tmp_path)
    assert set(plan.derived_argv) == {"a"}
    assert plan.derived_argv["a"] == config.configurations[0].agent.command


def test_declared_secret_in_model_or_params_fails_the_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_TOKEN", "sk-live-0123456789")
    path = _project(tmp_path, "  - id: a\n    harness: claude-code\n    model: sk-live-0123456789\n")
    config = load_config(path)
    with pytest.raises(ConfigError, match="MICRO_EVAL_SECRET_TOKEN") as exc:
        build_run_plan(config, load_task_paths(path, config), project_root=tmp_path)
    assert "sk-live-0123456789" not in str(exc.value)


def test_unsupported_subject_kind_is_a_plan_error(tmp_path: Path) -> None:
    path = _project(
        tmp_path,
        "  - id: a\n    harness: echo\n    subject: {kind: prompt, path: p.md}\n",
    )
    config = load_config(path)
    with pytest.raises(ConfigError, match="harness echo does not support subject kind 'prompt'"):
        build_run_plan(config, load_task_paths(path, config), project_root=tmp_path)


def test_bash_with_logical_isolation_warns(tmp_path: Path) -> None:
    path = _project(tmp_path, "  - id: a\n    harness: claude-code\n    params: {allowed_tools: [Bash]}\n")
    config = load_config(path)
    plan = build_run_plan(config, load_task_paths(path, config), project_root=tmp_path)
    assert any("allowed_tools includes Bash" in caveat for caveat in plan.same_start_snapshot.caveats)


def test_component_skill_column_has_no_transitional_mount_warning(tmp_path: Path) -> None:
    skill = tmp_path / "skills" / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: demo\n---\nbody\n", encoding="utf-8")
    path = _project(tmp_path, "  - id: a\n    harness: echo\n    subject: {kind: skill, path: skills/demo}\n")
    config = load_config(path)
    plan = build_run_plan(config, load_task_paths(path, config), project_root=tmp_path)
    assert not any("may not read it" in caveat for caveat in plan.same_start_snapshot.caveats)


def test_editor_never_writes_the_derived_argv_back(tmp_path: Path) -> None:
    path = _project(tmp_path, "  - id: a\n    harness: claude-code\n    model: sonnet\n    params: {max_turns: 4}\n")
    config = load_config(path)
    payload = config.configurations[0].model_dump(mode="json")
    _upsert_configuration_locked(tmp_path, payload)
    entry = load_raw_eval_yaml(tmp_path)["configurations"][0]
    assert entry["harness"] == "claude-code" and entry["model"] == "sonnet" and entry["params"] == {"max_turns": 4}
    # A column that never wrote an agent block gets none (GRO-1298: open then save changes nothing),
    # and in no case the derived argv or the modes.
    assert not set(entry.get("agent", {})) & {"command", "input_mode", "output_mode"}
    # The file still loads, to the same configuration.
    assert load_config(path).configurations[0].agent.command == config.configurations[0].agent.command


def test_editor_keeps_argv_columns_free_of_component_keys(tmp_path: Path) -> None:
    path = _project(tmp_path, "  - id: a\n    name: a\n    agent: {name: x, command: [cat]}\n")
    payload = load_config(path).configurations[0].model_dump(mode="json")
    _upsert_configuration_locked(tmp_path, payload)
    entry = load_raw_eval_yaml(tmp_path)["configurations"][0]
    assert not {"harness", "model", "params"} & set(entry)
    assert entry["agent"]["command"] == ["cat"]


def test_editor_rejects_an_edited_argv_on_a_component_column(tmp_path: Path) -> None:
    path = _project(tmp_path, "  - id: a\n    harness: claude-code\n")
    payload = load_config(path).configurations[0].model_dump(mode="json")
    payload["agent"]["command"] = ["claude", "--dangerously-skip-permissions"]
    with pytest.raises(Exception, match="agent.command is only allowed for harness: custom"):
        _upsert_configuration_locked(tmp_path, payload)


def test_raw_yaml_save_rejects_an_authored_argv_on_a_component_column(tmp_path: Path) -> None:
    # Hand-edited eval.yaml text goes through the same rule as the loader: no
    # agent.command on a derived harness, even one equal to the derived argv.
    from micro_eval.config.editor import ConfigEditError, _set_raw_config_locked

    path = _project(tmp_path, "  - id: a\n    harness: claude-code\n")
    derived = load_config(path).configurations[0].agent.command
    content = (
        "project_name: comp\nconfigurations:\n  - id: a\n    harness: claude-code\n"
        f"    agent:\n      command: {derived!r}\ntasks_dir: tasks\n"
    ).replace("'", '"')
    with pytest.raises(ConfigEditError, match="agent.command is only allowed for harness: custom"):
        _set_raw_config_locked(tmp_path, content)
    assert "command" not in path.read_text(encoding="utf-8")


def test_codex_columns_differing_only_in_model(tmp_path: Path) -> None:
    path = _project(
        tmp_path,
        "  - id: a\n    harness: codex-cli\n    model: gpt-a\n  - id: b\n    harness: codex-cli\n    model: gpt-b\n",
    )
    digests = _digests(load_config(path), tmp_path)
    assert differing_dimensions(digests["a"], digests["b"]) == ["model"]


def test_codex_columns_differing_only_in_sandbox(tmp_path: Path) -> None:
    path = _project(
        tmp_path,
        "  - id: a\n    harness: codex-cli\n    params: {sandbox: read-only}\n"
        "  - id: b\n    harness: codex-cli\n    params: {sandbox: workspace-write}\n",
    )
    digests = _digests(load_config(path), tmp_path)
    assert differing_dimensions(digests["a"], digests["b"]) == ["params"]


def test_claude_code_versus_codex_cli_folds_into_agent(tmp_path: Path) -> None:
    path = _project(tmp_path, "  - id: a\n    harness: claude-code\n  - id: b\n    harness: codex-cli\n")
    digests = _digests(load_config(path), tmp_path)
    assert differing_dimensions(digests["a"], digests["b"]) == ["agent"]


def test_codex_column_derives_file_output_and_survives_a_dump_roundtrip(tmp_path: Path) -> None:
    from micro_eval.models.configuration import ConfigurationSpec

    spec = load_config(_project(tmp_path, "  - id: a\n    harness: codex-cli\n")).configurations[0]
    assert spec.agent.input_mode.value == "stdin" and spec.agent.output_mode.value == "file"
    assert "{output_file}" in spec.agent.command
    again = ConfigurationSpec.model_validate(spec.model_dump(mode="json"))
    assert again.agent.command == spec.agent.command and again.digest == spec.digest


def test_codex_column_with_a_prompt_subject_is_a_plan_error(tmp_path: Path) -> None:
    (tmp_path / "subjects").mkdir()
    (tmp_path / "subjects" / "p.md").write_text("be terse\n", encoding="utf-8")
    path = _project(tmp_path, "  - id: a\n    harness: codex-cli\n    subject: {kind: prompt, path: subjects/p.md}\n")
    config = load_config(path)
    with pytest.raises(ConfigError, match="harness codex-cli does not support subject kind 'prompt'"):
        build_run_plan(config, load_task_paths(path, config), project_root=tmp_path)


def test_codex_column_states_the_isolation_caveat_for_any_isolation_level(tmp_path: Path) -> None:
    path = _project(tmp_path, "  - id: a\n    harness: codex-cli\n")
    config = load_config(path)
    for workspace in ("workspace: {type: blank, isolation_level: os_policy}\n", ""):
        (tmp_path / "tasks" / "t1.yaml").write_text(TASK + workspace, encoding="utf-8")
        plan = build_run_plan(config, load_task_paths(path, config), project_root=tmp_path)
        caveats = plan.same_start_snapshot.caveats
        # Codex now runs under os_policy (isolated homes); no start-failure warning remains.
        assert not any("failed to start" in caveat for caveat in caveats)
        assert sum("isolated CODEX_HOME" in caveat for caveat in caveats) == 1
