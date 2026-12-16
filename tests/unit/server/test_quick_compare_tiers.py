"""Quick compare tool permission tiers (GRO-1238): server-side contract.

Acceptance and regression tests for architecture Part I section 7: per-column
tiers, the one-difference rule, the server cap, confirmations, argv
derivation, sandbox settings, baseline roles, and byte-identical edit/edit
output. Driven through :func:`create_quick_compare` against a throwaway data
root, like the GRO-1064 tests.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from micro_eval.engine.claude_tool_tiers import BASE_ARGV, argv_for_tier, tier_from_argv
from micro_eval.models.configuration import ConfigurationSpec
from micro_eval.server import quick_compare as qc
from micro_eval.server.quick_compare import (
    BOTH_NONE_MESSAGE,
    CONFIRM_TOOLS_MESSAGE,
    QUICK_COMPARE_ARGV,
    SANDBOX_UNAVAILABLE_MESSAGE,
    TWO_DIMENSIONS_MESSAGE,
    QuickCompareError,
    assign_roles,
    create_quick_compare,
)
from micro_eval.server.quick_compare_tools import SIDECAR_NAME, read_sidecar
from tests.unit.server.test_quick_compare import (
    DEMO_ID,
    OTHER_ID,
    _data_root,
    _eval_yaml,
    _fixture_root,
    _workspaces,
)

COMMA_WEB = "WebSearch,WebFetch"
COMMA_SHELL = "WebSearch,WebFetch,Bash"


@pytest.fixture(autouse=True)
def _sandbox_available(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(qc, "local_os_policy_sandbox", lambda: "seatbelt")


def _root(tmp_path: Path, cap: str = "shell") -> Path:
    return _data_root(tmp_path, _fixture_root(tmp_path), quick_compare_max_tools=cap)


def _quick(data_root: Path, **overrides: object) -> dict:
    payload: dict[str, object] = {"a": None, "b": DEMO_ID, "prompt": "say hi"}
    payload.update(overrides)
    return create_quick_compare(data_root, "alice", payload)


def _refusal(data_root: Path, **overrides: object) -> QuickCompareError:
    with pytest.raises(QuickCompareError) as info:
        _quick(data_root, **overrides)
    assert info.value.kind == "validation"
    return info.value


def _task(data_root: Path, workspace_id: str) -> dict:
    return yaml.safe_load((data_root / "workspaces" / workspace_id / "tasks" / "prompt.yaml").read_text())


def _workspace_spec(data_root: Path, workspace_id: str) -> tuple[str, str | None]:
    """The isolation both columns share, read from ``defaults.environment``.

    The task itself carries no isolation field any more (GRO-1292): the
    generated task workspace stays at its defaults.
    """
    task_workspace = _task(data_root, workspace_id)["workspace"]
    assert task_workspace["isolation_level"] == "logical" and task_workspace.get("network_policy") is None
    columns = _eval_yaml(data_root, workspace_id)["configurations"]
    assert all("environment" not in column for column in columns)
    environment = (_eval_yaml(data_root, workspace_id).get("defaults") or {}).get("environment") or {}
    return environment.get("isolation_level", "logical"), environment.get("network_policy")


LOGICAL = ("logical", None)
SANDBOXED = ("os_policy", "full")


# --- argv derivation -------------------------------------------------------


def test_argv_derivation_is_constant_and_invertible() -> None:
    assert tuple(argv_for_tier("edit")) == BASE_ARGV == QUICK_COMPARE_ARGV
    assert argv_for_tier("web") == [*BASE_ARGV, "--allowedTools", COMMA_WEB]
    assert argv_for_tier("shell") == [*BASE_ARGV, "--allowedTools", COMMA_SHELL]
    for tier in ("edit", "web", "shell"):
        assert tier_from_argv(argv_for_tier(tier)) == tier
    assert tier_from_argv([*BASE_ARGV, "--allowedTools", "Bash(rm *)"]) is None
    assert tier_from_argv(["claude", "-p"]) is None
    assert all("bypassPermissions" not in part for part in argv_for_tier("shell"))


def test_component_argv_is_recognised_exactly_and_legacy_stays_byte_identical() -> None:
    from micro_eval.engine.claude_tool_tiers import component_argv_for_tier
    from micro_eval.harness.catalog import CLAUDE_BASE_ARGV

    for tier in ("edit", "web", "shell"):
        assert tier_from_argv(component_argv_for_tier(tier)) == tier
    # The component form comes from the catalog: base + fixed params + tools last.
    assert component_argv_for_tier("edit") == [
        *CLAUDE_BASE_ARGV, "--permission-mode", "acceptEdits", "--max-turns", "10",
    ]
    assert component_argv_for_tier("web")[-2:] == ["--allowedTools", COMMA_WEB]
    # Legacy argv and its recognition did not change.
    assert argv_for_tier("edit") == list(BASE_ARGV)
    web = component_argv_for_tier("web")
    near_misses = [
        [*web[: len(CLAUDE_BASE_ARGV)], "--model=sonnet", *web[len(CLAUDE_BASE_ARGV):]],
        [*web[:-4], "--max-turns", "11", *web[-2:]],
        [*web[:-1], "WebFetch,WebSearch"],
        [*web, "--dangerously-skip-permissions"],
        [*web[:-4], "--permission-mode", "plan", *web[-2:]],
    ]
    for argv in near_misses:
        assert tier_from_argv(argv) is None, argv


def test_generated_columns_use_component_fields_per_tier(tmp_path: Path) -> None:
    from micro_eval.engine.claude_tool_tiers import component_argv_for_tier

    data_root = _root(tmp_path)
    result = _quick(data_root, a=DEMO_ID, b=DEMO_ID, a_tools="web", b_tools="shell", confirm_tools=True)
    columns = _eval_yaml(data_root, result["workspace_id"])["configurations"]
    for column, tier, tools in zip(
        columns, ("web", "shell"), (["WebSearch", "WebFetch"], ["WebSearch", "WebFetch", "Bash"])
    ):
        assert column["harness"] == "claude-code"
        assert column["params"] == {"max_turns": 10, "permission_mode": "acceptEdits", "allowed_tools": tools}
        assert column["agent"] == {"timeout_s": 900}
        # No authored invocation keys, no model, no env, no secrets.
        assert not {"command", "input_mode", "output_mode", "env", "required_secrets"} & set(column["agent"])
        assert "model" not in column
        assert ConfigurationSpec(**column).agent.command == component_argv_for_tier(tier)
        assert tier_from_argv(ConfigurationSpec(**column).agent.command) == tier


def test_reordered_allowed_tools_derive_the_catalog_order_and_stay_recognised() -> None:
    column = {
        "id": "x", "harness": "claude-code",
        "params": {"max_turns": 10, "permission_mode": "acceptEdits", "allowed_tools": ["Bash", "WebSearch", "WebFetch"]},
    }
    assert tier_from_argv(ConfigurationSpec(**column).agent.command) == "shell"


# --- edit / edit regression -------------------------------------------------


def test_edit_edit_output_is_unchanged_and_has_no_sidecar(tmp_path: Path) -> None:
    data_root = _root(tmp_path, cap="edit")
    result = _quick(data_root, a=DEMO_ID, b=OTHER_ID)

    ws = data_root / "workspaces" / result["workspace_id"]
    raw = _eval_yaml(data_root, result["workspace_id"])
    assert [c["params"]["allowed_tools"] for c in raw["configurations"]] == [[], []]
    assert [c["harness"] for c in raw["configurations"]] == ["claude-code"] * 2
    assert _workspace_spec(data_root, result["workspace_id"]) == LOGICAL
    assert not (ws / SIDECAR_NAME).exists()
    assert "tools" not in result["configurations"][0]
    assert "isolation_level" not in result
    # Explicit edit tiers produce the same files as omitted ones.
    explicit = _quick(data_root, a=DEMO_ID, b=OTHER_ID, a_tools="edit", b_tools="edit")
    ws2 = data_root / "workspaces" / explicit["workspace_id"]
    assert (ws / "tasks" / "prompt.yaml").read_text() == (ws2 / "tasks" / "prompt.yaml").read_text()
    first = (ws / "eval.yaml").read_text().replace(result["workspace_name"], "N")
    second = (ws2 / "eval.yaml").read_text().replace(explicit["workspace_name"], "N")
    assert first == second


# --- one difference rule ----------------------------------------------------


def test_subject_and_tier_both_different_is_refused_without_files(tmp_path: Path) -> None:
    data_root = _root(tmp_path)
    error = _refusal(data_root, a=None, b=DEMO_ID, b_tools="web", confirm_tools=True)
    assert error.message == TWO_DIMENSIONS_MESSAGE
    assert _workspaces(data_root) == []


def test_both_none_same_tier_is_refused(tmp_path: Path) -> None:
    data_root = _root(tmp_path)
    assert _refusal(data_root, a=None, b=None).message == BOTH_NONE_MESSAGE
    error = _refusal(data_root, a=None, b=None, a_tools="web", b_tools="web", confirm_tools=True)
    assert error.message == BOTH_NONE_MESSAGE
    assert "skill" in error.message and "tool tier" in error.message
    assert _workspaces(data_root) == []


@pytest.mark.parametrize("subject", [None, DEMO_ID])
def test_tier_only_difference_is_accepted(tmp_path: Path, subject: str | None) -> None:
    data_root = _root(tmp_path)
    result = _quick(data_root, a=subject, b=subject, a_tools="edit", b_tools="web", confirm_tools=True)
    columns = _eval_yaml(data_root, result["workspace_id"])["configurations"]
    assert columns[0]["params"]["allowed_tools"] == []
    assert columns[1]["params"]["allowed_tools"] == ["WebSearch", "WebFetch"]
    assert [c["role"] for c in columns] == ["baseline", "candidate"]
    assert [c["tools"] for c in result["configurations"]] == ["edit", "web"]


def test_same_subject_same_nonedit_tier_is_still_allowed(tmp_path: Path) -> None:
    data_root = _root(tmp_path)
    result = _quick(data_root, a=DEMO_ID, b=DEMO_ID, a_tools="web", b_tools="web", confirm_tools=True)
    columns = _eval_yaml(data_root, result["workspace_id"])["configurations"]
    assert columns[0]["agent"] == columns[1]["agent"]


# --- baseline roles -----------------------------------------------------------


@pytest.mark.parametrize(
    ("a_tier", "b_tier", "roles"),
    [
        ("edit", "web", ("baseline", "candidate")),
        ("web", "edit", ("candidate", "baseline")),
        ("web", "shell", ("baseline", "candidate")),
        ("shell", "edit", ("candidate", "baseline")),
    ],
)
def test_lower_tier_is_baseline_when_only_tier_differs(a_tier: str, b_tier: str, roles: tuple[str, str]) -> None:
    assert assign_roles(True, True, a_tier=a_tier, b_tier=b_tier) == roles
    assert assign_roles(False, False, a_tier=a_tier, b_tier=b_tier) == roles


def test_subject_rules_unchanged_when_tiers_equal() -> None:
    assert assign_roles(True, False) == ("baseline", "candidate")
    assert assign_roles(False, True) == ("candidate", "baseline")
    assert assign_roles(False, False, a_tier="web", b_tier="web") == ("baseline", "candidate")


# --- server cap ----------------------------------------------------------------


@pytest.mark.parametrize("side_field", ["a_tools", "b_tools"])
def test_each_side_is_checked_against_the_cap(tmp_path: Path, side_field: str) -> None:
    data_root = _root(tmp_path, cap="edit")
    error = _refusal(data_root, a=DEMO_ID, b=DEMO_ID, confirm_tools=True, **{side_field: "web"})
    assert "above the server limit" in error.message and '"edit"' in error.message
    assert _workspaces(data_root) == []


def test_cap_web_allows_web_but_refuses_shell(tmp_path: Path) -> None:
    data_root = _root(tmp_path, cap="web")
    _quick(data_root, a=DEMO_ID, b=DEMO_ID, b_tools="web", confirm_tools=True)
    error = _refusal(data_root, a=DEMO_ID, b=DEMO_ID, b_tools="shell", confirm_tools=True)
    assert '"shell"' in error.message


def test_missing_or_damaged_cap_means_edit(tmp_path: Path) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path), quick_compare_max_tools="bogus")
    _refusal(data_root, a=DEMO_ID, b=DEMO_ID, b_tools="web", confirm_tools=True)


# --- confirmation -----------------------------------------------------------------


@pytest.mark.parametrize("confirm", [False, "true", 1, None])
def test_non_edit_tier_requires_a_strict_true_confirmation(tmp_path: Path, confirm: object) -> None:
    data_root = _root(tmp_path)
    payload: dict[str, object] = {"a": DEMO_ID, "b": DEMO_ID, "prompt": "x", "b_tools": "web"}
    if confirm is not False:
        payload["confirm_tools"] = confirm
    with pytest.raises(QuickCompareError) as info:
        create_quick_compare(data_root, "alice", payload)
    assert info.value.kind == "validation"
    if confirm is False:
        assert info.value.message == CONFIRM_TOOLS_MESSAGE
    assert _workspaces(data_root) == []


@pytest.mark.parametrize("field", ["a_tools", "b_tools"])
def test_unknown_tier_values_and_extra_keys_are_refused(tmp_path: Path, field: str) -> None:
    data_root = _root(tmp_path)
    _refusal(data_root, a=DEMO_ID, b=DEMO_ID, confirm_tools=True, **{field: "bypassPermissions"})
    _refusal(data_root, a=DEMO_ID, b=DEMO_ID, allowed_tools="Bash")
    assert _workspaces(data_root) == []


# --- shell: sandbox settings and sidecar ------------------------------------------


def test_shell_column_puts_the_whole_task_under_os_policy_full_network(tmp_path: Path) -> None:
    data_root = _root(tmp_path)
    result = _quick(data_root, a=DEMO_ID, b=DEMO_ID, b_tools="shell", confirm_tools=True)
    assert _workspace_spec(data_root, result["workspace_id"]) == SANDBOXED
    assert result["isolation_level"] == "os_policy"
    columns = _eval_yaml(data_root, result["workspace_id"])["configurations"]
    assert columns[1]["params"]["allowed_tools"] == ["WebSearch", "WebFetch", "Bash"]
    sidecar = read_sidecar(data_root / "workspaces" / result["workspace_id"])
    assert sidecar is not None and sidecar.tiers == {"a": "edit", "b": "shell"}
    assert sidecar.provenance.confirmed_tools is True
    assert sidecar.provenance.confirmed_unsandboxed is False
    assert sidecar.provenance.max_tools_at_submit == "shell"


def test_web_only_keeps_logical_isolation(tmp_path: Path) -> None:
    data_root = _root(tmp_path)
    result = _quick(data_root, a=DEMO_ID, b=DEMO_ID, b_tools="web", confirm_tools=True)
    assert _workspace_spec(data_root, result["workspace_id"]) == LOGICAL
    assert result["isolation_level"] == "logical"


def test_shell_without_sandbox_needs_a_second_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(qc, "local_os_policy_sandbox", lambda: None)
    data_root = _root(tmp_path)
    error = _refusal(data_root, a=DEMO_ID, b=DEMO_ID, b_tools="shell", confirm_tools=True)
    assert error.message == SANDBOX_UNAVAILABLE_MESSAGE
    assert _workspaces(data_root) == []

    result = _quick(
        data_root, a=DEMO_ID, b=DEMO_ID, b_tools="shell", confirm_tools=True, confirm_unsandboxed=True,
    )
    # The confirmed run is queued as logical, so no silent degrade can happen.
    assert _workspace_spec(data_root, result["workspace_id"]) == LOGICAL
    assert result["isolation_level"] == "logical"
    sidecar = read_sidecar(data_root / "workspaces" / result["workspace_id"])
    assert sidecar is not None
    assert sidecar.provenance.confirmed_unsandboxed is True
    assert sidecar.provenance.sandbox_available_at_submit is False


def test_confirm_unsandboxed_is_not_recorded_when_a_sandbox_exists(tmp_path: Path) -> None:
    data_root = _root(tmp_path)
    result = _quick(
        data_root, a=DEMO_ID, b=DEMO_ID, b_tools="shell", confirm_tools=True, confirm_unsandboxed=True,
    )
    sidecar = read_sidecar(data_root / "workspaces" / result["workspace_id"])
    assert sidecar is not None and sidecar.provenance.confirmed_unsandboxed is False
    assert _workspace_spec(data_root, result["workspace_id"]) == SANDBOXED


# --- no user text in argv ------------------------------------------------------------


def test_prompt_never_enters_argv(tmp_path: Path) -> None:
    data_root = _root(tmp_path)
    prompt = "rm -rf ~ ; $(whoami) --allowedTools Bash"
    result = _quick(data_root, a=DEMO_ID, b=DEMO_ID, b_tools="shell", confirm_tools=True, prompt=prompt)
    for column in _eval_yaml(data_root, result["workspace_id"])["configurations"]:
        # The derived argv and every written component field stay free of user text.
        command = ConfigurationSpec(**column).agent.command
        assert all(prompt not in part and "whoami" not in part for part in command)
        assert "whoami" not in json.dumps(column)
    assert prompt in json.dumps(_task(data_root, result["workspace_id"]))


# --- cap re-check at enqueue ---------------------------------------------------------


def test_lowering_the_cap_blocks_a_kept_workspace(tmp_path: Path) -> None:
    from micro_eval.server.enqueue import EnqueueRefused, enqueue_workspace_run
    from micro_eval.server.workspace import WorkspaceManager

    data_root = _root(tmp_path)
    result = _quick(data_root, a=DEMO_ID, b=DEMO_ID, b_tools="web", confirm_tools=True)
    server_json = data_root / "server.json"
    config = json.loads(server_json.read_text())
    config["quick_compare_max_tools"] = "edit"
    server_json.write_text(json.dumps(config))

    with pytest.raises(EnqueueRefused) as info:
        enqueue_workspace_run(WorkspaceManager(data_root), result["workspace_id"], "alice")
    assert info.value.kind == "plan_build_failed"
    assert "exceeds the server limit" in info.value.payload["detail"]


def test_admission_freezes_confirmations_into_the_plan(tmp_path: Path) -> None:
    """Cap and confirmations come from the frozen plan, not later file state."""
    from micro_eval.server.enqueue import enqueue_workspace_run, preview_workspace_run
    from micro_eval.server.quick_compare_tools import cap_violation
    from micro_eval.server.queue import QueueDB
    from micro_eval.server.worker import _attach_server_provenance
    from micro_eval.models.run import RunPlan
    from micro_eval.server.workspace import WorkspaceManager

    data_root = _root(tmp_path)
    result = _quick(data_root, a=None, b=None, b_tools="shell", confirm_tools=True)
    ws = data_root / "workspaces" / result["workspace_id"]
    db = QueueDB(data_root / "queue.db")
    try:
        plan = RunPlan.model_validate_json(db.get_job(result["job_id"])["plan_json"])
    finally:
        db.close()
    assert plan.tool_permissions is not None and plan.tool_permissions.confirmed_tools is True

    job = {"job_id": "job-20260101T000000Z-aaaaaaaa", "workspace_id": result["workspace_id"], "owner": "alice"}
    attached = _attach_server_provenance(plan, job, None, "s")
    assert attached.server_context.tool_permissions == plan.tool_permissions

    # Editing the files after admission changes nothing for the frozen plan...
    (ws / "eval.yaml").write_text((ws / "eval.yaml").read_text() + "# edited\n")
    assert cap_violation(plan, data_root) is None
    config = json.loads((data_root / "server.json").read_text())
    config["quick_compare_max_tools"] = "edit"
    (data_root / "server.json").write_text(json.dumps(config))
    # ...and the lowered cap still stops it.
    assert cap_violation(plan, data_root) is not None

    # A freshly admitted plan from the edited workspace is an ordinary
    # project: no stamp, no claimed confirmations, no cap.
    assert read_sidecar(ws) is None
    manager = WorkspaceManager(data_root)
    previewed = preview_workspace_run(manager, result["workspace_id"])
    assert previewed["plan"]["tool_permissions"] is None
    assert enqueue_workspace_run(manager, result["workspace_id"], "alice")["job_id"]


def test_generated_files_that_are_not_regular_files_detach_the_sidecar(tmp_path: Path) -> None:
    import os

    data_root = _root(tmp_path)
    result = _quick(data_root, a=None, b=None, b_tools="web", confirm_tools=True)
    ws = data_root / "workspaces" / result["workspace_id"]
    assert read_sidecar(ws) is not None
    (ws / "eval.yaml").unlink()
    os.mkfifo(ws / "eval.yaml")
    assert read_sidecar(ws) is None  # returns instead of blocking on the FIFO
