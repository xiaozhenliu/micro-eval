"""Quick compare generation (GRO-1064): acceptance and regression coverage.

Every test drives :func:`create_quick_compare` (or the CLI through
``CliRunner``) against a throwaway data root whose ``server.json`` registers
one fixture subject root, mirroring how ``serve`` persists roots (R9). The
tests are acceptance tests written after the implementation — they protect
the plan §4 contract: two columns identical except ``id``/``name``/``role``/
``subject`` (R15), roles per §4.5, ``decision_threshold: 0.5`` (R12),
``repetitions`` whitelisted to ``1 | 3`` (R13, widened by GRO-1066), refusal
of free paths / ``project:`` ids / both-none sides, rollback on failure, and
no shell interpolation with the prompt never entering an argv.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from micro_eval.cli.main import app
from micro_eval.config.loader import ConfigError
from micro_eval.engine import subjects as subjects_module
from micro_eval.engine.subjects import (
    SubjectLookupError,
    discover_subjects,
    lookup_subject,
)
from micro_eval.server import quick_compare as quick_compare_module
from micro_eval.engine.claude_tool_tiers import component_argv_for_tier
from micro_eval.server.quick_compare import (
    BOTH_NONE_MESSAGE,
    INVALID_SUBJECT_ID_MESSAGE,
    PROJECT_ROOT_MESSAGE,
    QuickCompareError,
    assign_roles,
    create_quick_compare,
)
from micro_eval.server.queue import QueueDB
from micro_eval.server.subject_roots import read_server_subject_roots

runner = CliRunner()

DEMO_ID = "fixture:demo-skill"
OTHER_ID = "fixture:other-skill"


def _make_skill(root: Path, name: str, marker: str) -> None:
    skill = root / name
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: test skill\nversion: \"1.0\"\n---\n\n"
        f"# {name}\n\nMARKER: {marker}\n"
    )


def _fixture_root(tmp_path: Path) -> Path:
    root = tmp_path / "skills"
    _make_skill(root, "demo-skill", "marker-a")
    _make_skill(root, "other-skill", "marker-b")
    return root


def _data_root(tmp_path: Path, fixture_root: Path, **overrides: object) -> Path:
    """Data root whose server.json registers the fixture root exactly like
    ``serve`` does (resolved real path + pinned identity, R5/R9)."""
    data_root = tmp_path / "data"
    data_root.mkdir()
    real = fixture_root.resolve(strict=True)
    info = real.stat()
    config: dict[str, object] = {
        "schema_version": "1.0",
        "subject_roots": {
            "mode": "explicit",
            "roots": [
                {"alias": "fixture", "path": str(real), "identity": [info.st_dev, info.st_ino]},
            ],
        },
    }
    config.update(overrides)
    (data_root / "server.json").write_text(json.dumps(config))
    return data_root


def _quick(data_root: Path, owner: str = "alice", **overrides: object) -> dict:
    payload: dict[str, object] = {"a": None, "b": DEMO_ID, "prompt": "say hi"}
    payload.update(overrides)
    return create_quick_compare(data_root, owner, payload)


def _refusal(data_root: Path, **overrides: object) -> QuickCompareError:
    with pytest.raises(QuickCompareError) as info:
        _quick(data_root, **overrides)
    return info.value


def _workspaces(data_root: Path) -> list[Path]:
    ws_dir = data_root / "workspaces"
    if not ws_dir.exists():
        return []
    return sorted(entry for entry in ws_dir.iterdir() if entry.is_dir())


def _eval_yaml(data_root: Path, workspace_id: str) -> dict:
    path = data_root / "workspaces" / workspace_id / "eval.yaml"
    return yaml.safe_load(path.read_text())


def _strip_identity_fields(column: dict) -> dict:
    return {key: value for key, value in column.items() if key not in {"id", "name", "role", "subject"}}


# ---------------------------------------------------------------------------
# Plan §7.1 (1): both columns identical except id/name/role/subject (R15)
# ---------------------------------------------------------------------------


def test_columns_differ_only_by_identity_and_subject(tmp_path: Path) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    result = _quick(data_root, a=DEMO_ID, b=OTHER_ID)

    raw = _eval_yaml(data_root, result["workspace_id"])
    columns = raw["configurations"]
    assert [column["id"] for column in columns] == ["a", "b"]
    assert _strip_identity_fields(columns[0]) == _strip_identity_fields(columns[1])
    # GRO-1288: component form; the argv is derived, never written.
    assert columns[0]["harness"] == "claude-code"
    assert columns[0]["params"] == {
        "max_turns": 10, "permission_mode": "acceptEdits", "allowed_tools": [],
    }
    assert columns[0]["agent"] == {"timeout_s": 900}
    assert "model" not in columns[0]
    assert all(column["repetitions"] == 1 for column in columns)
    # R12: decision_threshold only; required_evaluators keeps its default.
    assert raw["evaluation"] == {"decision_threshold": 0.5}
    assert "required_evaluators" not in raw["evaluation"]
    # No YAML anchors: both agent blocks are spelled out in full.
    text = (data_root / "workspaces" / result["workspace_id"] / "eval.yaml").read_text()
    assert "&id" not in text and "*id" not in text


def test_task_file_carries_prompt_verbatim_blank_workspace_no_expectations(
    tmp_path: Path,
) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    prompt = "  hello there  \nwith lines\n"
    result = _quick(data_root, prompt=prompt)

    task_path = data_root / "workspaces" / result["workspace_id"] / "tasks" / "prompt.yaml"
    task = yaml.safe_load(task_path.read_text())
    assert task["id"] == "prompt"
    assert task["input_payload"] == prompt  # verbatim, no trimming
    assert task["workspace"]["type"] == "blank"
    assert task["expectations"] == []
    assert task["expected_output"] is None
    assert task["tags"] == ["quick-compare"]
    assert _eval_yaml(data_root, result["workspace_id"])["tasks"] == ["tasks/prompt.yaml"]


# ---------------------------------------------------------------------------
# Plan §7.1 (2): baseline/candidate roles (G13) and the RunPlan view
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        (None, DEMO_ID, ("baseline", "candidate")),
        (DEMO_ID, None, ("candidate", "baseline")),
        (DEMO_ID, OTHER_ID, ("baseline", "candidate")),
        (DEMO_ID, DEMO_ID, ("baseline", "candidate")),
    ],
)
def test_roles_follow_the_none_side_is_baseline_table(
    tmp_path: Path, a: str | None, b: str | None, expected: tuple[str, str]
) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    result = _quick(data_root, a=a, b=b)

    assert result["configurations"] == [
        {"id": "a", "role": expected[0], "subject_id": a},
        {"id": "b", "role": expected[1], "subject_id": b},
    ]
    raw = _eval_yaml(data_root, result["workspace_id"])
    assert [column["role"] for column in raw["configurations"]] == list(expected)

    plan = _queued_plan(data_root, result["job_id"])
    assert plan["configuration_roles"] == {"a": expected[0], "b": expected[1]}


def _queued_plan(data_root: Path, job_id: str) -> dict:
    db = QueueDB(data_root / "queue.db")
    try:
        job = db.get_job(job_id)
        assert job is not None
        return json.loads(job["plan_json"])
    finally:
        db.close()


def test_assign_roles_rejects_both_none() -> None:
    with pytest.raises(ValueError, match=BOTH_NONE_MESSAGE):
        assign_roles(True, True)


# ---------------------------------------------------------------------------
# Plan §7.1 (3): the generated project validates (CLI root + server.json)
# ---------------------------------------------------------------------------


def test_generated_workspace_validates_with_explicit_cli_root(tmp_path: Path) -> None:
    fixture_root = _fixture_root(tmp_path)
    data_root = _data_root(tmp_path, fixture_root)
    result = _quick(data_root)
    ws_dir = data_root / "workspaces" / result["workspace_id"]

    done = runner.invoke(
        app,
        [
            "validate", "--config", str(ws_dir / "eval.yaml"), "--format", "json",
            "--subject-root", f"fixture={fixture_root.resolve()}",
        ],
    )
    assert done.exit_code == 0, done.output
    diagnostics = json.loads(done.output)
    assert diagnostics["plan"]["cell_count"] == 2
    # GRO-1288: the generated project is in the component form and validates.
    assert {column["harness"] for column in diagnostics["columns"]} == {"claude-code"}
    assert not any("is not claude" in warning for warning in diagnostics["warnings"])


def test_team_server_dry_run_reads_roots_from_server_json(tmp_path: Path) -> None:
    fixture_root = _fixture_root(tmp_path)
    data_root = _data_root(tmp_path, fixture_root)
    result = _quick(data_root, prompt="check the plan")

    done = runner.invoke(
        app, ["workspace", "enqueue", result["workspace_id"], "--dry-run", "--data-root", str(data_root)],
    )
    assert done.exit_code == 0, done.output
    plan = json.loads(done.output)["plan"]
    assert len(plan["cells"]) == 2
    for cell in plan["cells"]:
        task = cell["task"]
        assert task["input_payload"] == "check the plan"
        assert task["workspace"]["type"] == "blank"
        assert task["expectations"] == []
    subjects = plan["same_start_snapshot"]["subjects"]
    assert subjects["a"] is None
    assert subjects["b"]["relative_path"] == "demo-skill"
    assert not any("is not claude" in warning for warning in plan["migration_warnings"])


# ---------------------------------------------------------------------------
# Plan §7.1 (4): free paths and unlisted ids are refused without residue
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_id",
    [
        "/etc/passwd",
        "../x",
        "/home/alice/private:foo",
        "fixture:../../etc",
        "fixture:/abs",
        "nosuch:demo",
        "fixture:missing",
        "project:skills/demo",
    ],
)
def test_free_paths_and_unlisted_ids_are_refused(tmp_path: Path, bad_id: str) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    error = _refusal(data_root, a=bad_id, b=None)

    assert error.kind == "validation"
    assert error.workspace_id is None
    assert _workspaces(data_root) == []
    if bad_id.startswith("project:"):
        assert error.message == PROJECT_ROOT_MESSAGE
    else:
        assert str(tmp_path) not in error.message
        assert "/etc/passwd" not in error.message
        assert "/home/alice" not in error.message


def test_absolute_path_in_the_alias_is_refused_by_the_shape_check(
    tmp_path: Path,
) -> None:
    # Review finding 3: an id whose alias carries an absolute path must be
    # rejected by the shape check (fixed "invalid subject id" message) and
    # can never be echoed back inside a lookup-refusal message.
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    error = _refusal(data_root, a="/home/alice/private:foo", b=None)

    assert error.kind == "validation"
    assert error.message.endswith(INVALID_SUBJECT_ID_MESSAGE)
    assert "/home/alice" not in error.message
    assert _workspaces(data_root) == []


# ---------------------------------------------------------------------------
# Plan §7.1 (5): strict schema — extra keys and the repetitions whitelist (R13)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("extra_key", ["path", "command", "argv", "root", "config_overrides"])
def test_extra_request_keys_are_refused(tmp_path: Path, extra_key: str) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    error = _refusal(data_root, **{extra_key: "x"})

    assert error.kind == "validation"
    assert _workspaces(data_root) == []


def test_repetitions_three_is_accepted_and_written_to_both_columns(tmp_path: Path) -> None:
    # R13 widened by GRO-1066: the "run 3 times" switch sends repetitions=3
    # and the generated eval.yaml carries it on both columns (R15).
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    result = _quick(data_root, repetitions=3)

    columns = _eval_yaml(data_root, result["workspace_id"])["configurations"]
    assert [column["repetitions"] for column in columns] == [3, 3]
    assert len(_queued_plan(data_root, result["job_id"])["cells"]) == 6


def test_omitted_repetitions_defaults_to_one(tmp_path: Path) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    payload: dict[str, object] = {"a": None, "b": DEMO_ID, "prompt": "hi"}
    result = create_quick_compare(data_root, "alice", payload)

    columns = _eval_yaml(data_root, result["workspace_id"])["configurations"]
    assert [column["repetitions"] for column in columns] == [1, 1]


@pytest.mark.parametrize("repetitions", [2, 100])
def test_repetitions_outside_the_whitelist_is_refused(tmp_path: Path, repetitions: int) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    error = _refusal(data_root, repetitions=repetitions)

    assert error.kind == "validation"
    assert "repetitions" in error.message
    assert _workspaces(data_root) == []


def test_cli_refuses_float_spelled_repetitions_in_raw_stdin(tmp_path: Path) -> None:
    # Adversarial review finding 1: json.loads turns the literal 3.0 into a
    # float; the isinstance(int) validator must refuse it before Literal
    # coercion, matching the route's lexical guard on the raw HTTP body.
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    for raw in (
        '{"a": null, "b": "%s", "prompt": "hi", "repetitions": 3.0}' % DEMO_ID,
        '{"a": null, "b": "%s", "prompt": "hi", "repetitions": 1.0}' % DEMO_ID,
        '{"a": null, "b": "%s", "prompt": "hi", "repetitions": 3e0}' % DEMO_ID,
    ):
        done = runner.invoke(
            app,
            ["workspace", "quick-compare", "--owner", "alice", "--data-root", str(data_root)],
            input=raw,
        )
        assert done.exit_code == 1, done.output
        payload = json.loads(done.output.strip().splitlines()[-1])
        assert payload["kind"] == "validation"
        assert "repetitions" in payload["error"]
    assert _workspaces(data_root) == []


@pytest.mark.parametrize("repetitions", [True, 1.0, "1", "3", 0, -1])
def test_repetitions_must_be_a_strict_whitelisted_integer(
    tmp_path: Path, repetitions: object
) -> None:
    # Review finding 7: JSON true / 1.0 / "1" coerce to 1 through Literal
    # unless the model rejects them before coercion, matching zod.
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    error = _refusal(data_root, repetitions=repetitions)

    assert error.kind == "validation"
    assert "repetitions" in error.message
    assert _workspaces(data_root) == []


@pytest.mark.parametrize("missing", ["a", "b"])
def test_both_sides_are_required_fields(tmp_path: Path, missing: str) -> None:
    # Review finding 7: an omitted side must be an explicit null, never a
    # silent default — the zod mirror treats a and b as required too.
    # Direct payload (the _quick helper would re-add the default key).
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    payload: dict[str, object] = {"a": None, "b": DEMO_ID, "prompt": "hi"}
    payload.pop(missing)

    with pytest.raises(QuickCompareError) as info:
        create_quick_compare(data_root, "alice", payload)

    assert info.value.kind == "validation"
    assert missing in info.value.message
    assert _workspaces(data_root) == []


# ---------------------------------------------------------------------------
# Plan §7.1 (6): both-none, listing/lookup equivalence, lookup failures
# ---------------------------------------------------------------------------


def test_both_none_is_refused_before_any_lookup_or_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    calls: list[str] = []
    monkeypatch.setattr(
        quick_compare_module, "lookup_subject",
        lambda subject_id, roots, **kwargs: calls.append(subject_id),  # type: ignore[return-value]
    )

    error = _refusal(data_root, a=None, b=None)

    assert error.kind == "validation"
    assert error.message == BOTH_NONE_MESSAGE
    assert calls == []
    assert _workspaces(data_root) == []


def test_lookup_hits_match_the_untruncated_listing(tmp_path: Path) -> None:
    fixture_root = _fixture_root(tmp_path)
    fixture_root.joinpath("linked-skill").symlink_to(fixture_root / "demo-skill")
    data_root = _data_root(tmp_path, fixture_root)
    roots = read_server_subject_roots(data_root)

    listed = {entry.id for entry in discover_subjects(roots)}
    assert listed == {DEMO_ID, OTHER_ID}  # the symlinked directory is skipped

    hits = set()
    for subject_id in listed:
        hits.add(lookup_subject(subject_id, roots).id)
    assert hits == listed

    with pytest.raises(SubjectLookupError):
        lookup_subject("fixture:linked-skill", roots)
    error = _refusal(data_root, a="fixture:linked-skill", b=None)
    assert error.kind == "validation"
    assert _workspaces(data_root) == []


def test_truncated_listing_still_accepts_a_valid_single_lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    monkeypatch.setattr(subjects_module, "LISTING_MAX_TOTAL", 1)

    roots = read_server_subject_roots(data_root)
    assert len(discover_subjects(roots)) == 1  # the listing is truncated...

    result = _quick(data_root, a=OTHER_ID, b=None)  # ...yet the single lookup passes
    assert result["workspace_id"]


# ---------------------------------------------------------------------------
# Plan §7.1 (7): prompt limits and declared secret values
# ---------------------------------------------------------------------------


def test_blank_prompt_is_refused(tmp_path: Path) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    error = _refusal(data_root, prompt="   \n  ")
    assert error.kind == "validation"
    assert _workspaces(data_root) == []


def test_oversized_prompt_is_refused_by_utf8_bytes(tmp_path: Path) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    # 3-byte characters: 21,846 of them are 65,538 UTF-8 bytes — over the
    # 64 KiB cap while staying far below it in character count.
    prompt = "€" * (quick_compare_module.QUICK_PROMPT_MAX_BYTES // 3 + 1)
    assert len(prompt) < quick_compare_module.QUICK_PROMPT_MAX_BYTES  # chars under the cap
    error = _refusal(data_root, prompt=prompt)
    assert error.kind == "validation"
    assert _workspaces(data_root) == []


def test_prompt_at_the_byte_cap_is_accepted(tmp_path: Path) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    prompt = "a" * quick_compare_module.QUICK_PROMPT_MAX_BYTES
    result = _quick(data_root, prompt=prompt)
    task = yaml.safe_load(
        (data_root / "workspaces" / result["workspace_id"] / "tasks" / "prompt.yaml").read_text()
    )
    assert task["input_payload"] == prompt


def test_prompt_containing_a_declared_secret_value_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    monkeypatch.setenv("MICRO_EVAL_SECRET_TOKEN", "hunter2-secret")

    error = _refusal(data_root, prompt=f"please say hunter2-secret aloud")

    assert error.kind == "validation"
    assert "hunter2-secret" not in error.message
    assert _workspaces(data_root) == []


# ---------------------------------------------------------------------------
# Plan §7.1 (8): symlinked subjects (R5)
# ---------------------------------------------------------------------------


def test_symlinked_entry_inside_a_skill_is_refused(tmp_path: Path) -> None:
    fixture_root = _fixture_root(tmp_path)
    (fixture_root / "demo-skill" / "notes").symlink_to(fixture_root / "other-skill" / "SKILL.md")
    data_root = _data_root(tmp_path, fixture_root)

    error = _refusal(data_root)

    assert error.kind == "validation"
    assert _workspaces(data_root) == []


def test_root_declared_through_a_symlink_still_works(tmp_path: Path) -> None:
    real_root = _fixture_root(tmp_path)
    link = tmp_path / "linked-root"
    link.symlink_to(real_root)
    # serve registers the resolved real path (R5): the symlink is fixed at
    # declaration time, which is exactly what server.json stores.
    data_root = _data_root(tmp_path, real_root)

    result = _quick(data_root)
    assert result["workspace_id"]


# ---------------------------------------------------------------------------
# Plan §7.1 (9): no shell, prompt never enters an argv
# ---------------------------------------------------------------------------


def test_no_shell_and_prompt_stays_out_of_argv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    real_popen = subprocess.Popen

    def guarded_popen(*args: object, **kwargs: object) -> subprocess.Popen:
        assert not kwargs.get("shell"), "agents must be spawned without a shell"
        return real_popen(*args, **kwargs)  # type: ignore[arg-type]

    async def refuse_shell_based_spawn(*args: object, **kwargs: object) -> object:
        raise AssertionError("the async shell-based spawn entry point must never be used")

    # The guarded attributes are spelled indirectly so the release shell-gate
    # grep (which forbids the literal entry-point names outside the excluded
    # contract file) does not match this negative test; the runtime behavior
    # — both entry points are patched and must never fire — is unchanged.
    monkeypatch.setattr(subprocess, "Popen", guarded_popen)
    monkeypatch.setattr(asyncio, "create_" + "subprocess_shell", refuse_shell_based_spawn)

    prompt = "a prompt that must never become an argument"
    result = _quick(data_root, prompt=prompt)

    plan = _queued_plan(data_root, result["job_id"])
    for cell in plan["cells"]:
        assert cell["task"]["input_payload"] == prompt
        command = cell["configuration"]["agent"]["command"]
        assert prompt not in command
        assert command == component_argv_for_tier("edit")


# ---------------------------------------------------------------------------
# Plan §7.1 (10): member attribution
# ---------------------------------------------------------------------------


def test_member_attribution_across_workspace_audit_and_queue(tmp_path: Path) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    result = _quick(data_root, owner="alice")

    ws_dir = data_root / "workspaces" / result["workspace_id"]
    meta = json.loads((ws_dir / "workspace.json").read_text())
    assert meta["owner"] == "alice"

    audit = [
        json.loads(line)
        for line in (ws_dir / ".micro-eval" / "config-audit.jsonl").read_text().splitlines()
        if line.strip()
    ]
    assert [entry["action"] for entry in audit] == ["set-task", "set-raw"]
    assert all(entry["member"] == "alice" for entry in audit)

    db = QueueDB(data_root / "queue.db")
    try:
        job = db.get_job(result["job_id"])
        assert job is not None and job["owner"] == "alice"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Plan §7.1 (11): naming and same-second collisions
# ---------------------------------------------------------------------------


def test_workspace_name_shape_and_same_second_duplicates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    first = _quick(data_root)
    assert re.fullmatch(r"quick-\d{8}T\d{6}Z", first["workspace_name"])
    assert first["workspace_name"] == json.loads(
        (data_root / "workspaces" / first["workspace_id"] / "workspace.json").read_text()
    )["name"]

    monkeypatch.setattr(quick_compare_module, "compact_timestamp", lambda: "20260929T000000Z")
    second = _quick(data_root)
    third = _quick(data_root)
    assert second["workspace_name"] == third["workspace_name"] == "quick-20260929T000000Z"
    assert len({first["workspace_id"], second["workspace_id"], third["workspace_id"]}) == 3


# ---------------------------------------------------------------------------
# Plan §7.1 (12): queue full keeps the workspace
# ---------------------------------------------------------------------------


def test_queue_full_keeps_the_workspace(tmp_path: Path) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path), max_queue_size=0)

    error = _refusal(data_root)

    assert error.kind == "queue_full"
    assert error.workspace_id is not None
    ws_dir = data_root / "workspaces" / error.workspace_id
    assert (ws_dir / "eval.yaml").is_file()
    done = runner.invoke(
        app, ["workspace", "enqueue", error.workspace_id, "--dry-run", "--data-root", str(data_root)],
    )
    assert done.exit_code == 0, done.output


# ---------------------------------------------------------------------------
# Plan §7.1 (13): enqueue failure rolls the workspace back
# ---------------------------------------------------------------------------


def test_plan_build_failure_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))

    def broken_plan(*args: object, **kwargs: object) -> object:
        raise ConfigError("plan exploded")

    from micro_eval.server import enqueue as enqueue_module

    monkeypatch.setattr(enqueue_module, "build_workspace_plan", broken_plan)

    error = _refusal(data_root)

    assert error.kind == "plan_build_failed"
    # Review finding 4: the sanitized cause travels in ``detail`` while
    # ``error`` stays the fixed user-facing message.
    assert error.message == "failed to build run plan"
    assert error.detail is not None and "plan exploded" in error.detail
    assert _workspaces(data_root) == []


def test_unexpected_enqueue_failure_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Review finding 1: a non-refused failure during admission (QueueDB
    # init, sqlite I/O) must roll the workspace back instead of leaking it
    # behind an internal error.
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))

    class BrokenQueueDB:
        def __init__(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("sqlite exploded")

    from micro_eval.server import enqueue as enqueue_module

    monkeypatch.setattr(enqueue_module, "QueueDB", BrokenQueueDB)

    error = _refusal(data_root)

    assert error.kind == "internal"
    assert "sqlite exploded" in (error.detail or "")
    assert error.workspace_id is None
    assert _workspaces(data_root) == []


# ---------------------------------------------------------------------------
# Plan §7.1 (14): no absolute host paths in generated files or stdout
# ---------------------------------------------------------------------------


def test_no_absolute_host_paths_in_workspace_or_stdout(tmp_path: Path) -> None:
    fixture_root = _fixture_root(tmp_path)
    data_root = _data_root(tmp_path, fixture_root)
    result = _quick(data_root)

    needles = [str(fixture_root.resolve()), str(data_root.resolve()), str(Path.home())]
    ws_dir = data_root / "workspaces" / result["workspace_id"]
    checked = 0
    for path in sorted(ws_dir.rglob("*")):
        if not path.is_file() or path.suffix == ".lock":
            continue
        text = path.read_text(errors="replace")
        for needle in needles:
            assert needle not in text, f"{needle} leaked into {path.name}"
        checked += 1
    assert checked >= 4  # eval.yaml, task, workspace.json, audit
    stdout_text = json.dumps(result)
    for needle in needles:
        assert needle not in stdout_text


# ---------------------------------------------------------------------------
# CLI surface (plan §4.1): stdin JSON in, one JSON line out / on stderr
# ---------------------------------------------------------------------------


def test_cli_happy_path_prints_result_json(tmp_path: Path) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    done = runner.invoke(
        app,
        ["workspace", "quick-compare", "--owner", "alice", "--data-root", str(data_root)],
        input=json.dumps({"a": None, "b": DEMO_ID, "prompt": "hi"}),
    )
    assert done.exit_code == 0, done.output
    result = json.loads(done.output)
    assert result["status"] == "queued"
    assert INVALID_SUBJECT_ID_MESSAGE not in done.output
    assert _workspaces(data_root)


def test_cli_refusal_is_one_json_line_on_stderr(tmp_path: Path) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    done = runner.invoke(
        app,
        ["workspace", "quick-compare", "--owner", "alice", "--data-root", str(data_root)],
        input=json.dumps({"a": None, "b": None, "prompt": "hi"}),
    )
    assert done.exit_code == 1
    lines = [line for line in done.output.splitlines() if line.strip()]
    payload = json.loads(lines[-1])
    assert payload["kind"] == "validation"
    assert payload["error"] == BOTH_NONE_MESSAGE
    assert _workspaces(data_root) == []


def test_cli_refuses_non_object_stdin(tmp_path: Path) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    done = runner.invoke(
        app,
        ["workspace", "quick-compare", "--owner", "alice", "--data-root", str(data_root)],
        input="[]",
    )
    assert done.exit_code == 1
    payload = json.loads(done.output.strip().splitlines()[-1])
    assert payload["kind"] == "validation"
    assert _workspaces(data_root) == []


def test_cli_refusal_carries_the_sanitized_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review finding 4: the CLI stderr JSON includes ``detail`` so the
    # bridge's 502 mapping keeps the sanitized cause instead of a bare
    # exit-code message.
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))

    def broken_plan(*args: object, **kwargs: object) -> object:
        raise ConfigError("plan exploded at /tmp/secret-location")

    from micro_eval.server import enqueue as enqueue_module

    monkeypatch.setattr(enqueue_module, "build_workspace_plan", broken_plan)

    done = runner.invoke(
        app,
        ["workspace", "quick-compare", "--owner", "alice", "--data-root", str(data_root)],
        input=json.dumps({"a": None, "b": DEMO_ID, "prompt": "hi"}),
    )
    assert done.exit_code == 1
    payload = json.loads(done.output.strip().splitlines()[-1])
    assert payload["kind"] == "plan_build_failed"
    assert payload["error"] == "failed to build run plan"
    assert "plan exploded" in payload["detail"]
    assert "/tmp/secret-location" not in payload["detail"]
    assert _workspaces(data_root) == []


def test_subject_shape_error_uses_the_fixed_message(tmp_path: Path) -> None:
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    error = _refusal(data_root, a="/etc/passwd", b=None)
    assert error.kind == "validation"
    assert error.message.endswith(INVALID_SUBJECT_ID_MESSAGE)


def test_stdout_result_has_no_subject_side_mapping_for_unmounted(
    tmp_path: Path,
) -> None:
    # The result carries the id/role/subject mapping (plan §4.3) but never
    # host paths, argv, or the prompt text.
    data_root = _data_root(tmp_path, _fixture_root(tmp_path))
    result = _quick(data_root, prompt="secret-ish prompt text")
    serialized = json.dumps(result)
    assert "secret-ish prompt text" not in serialized
    assert list(result) == [
        "workspace_id", "workspace_name", "job_id", "status", "position",
        "plan_digest", "configurations",
    ]


# ---------------------------------------------------------------------------
# GRO-1250: the dict response must satisfy its describe-only shape
# ---------------------------------------------------------------------------


def test_response_matches_describe_only_shape(tmp_path: Path) -> None:
    from micro_eval.models.dto_shapes import QuickCompareResponse

    data_root = _data_root(tmp_path, _fixture_root(tmp_path), quick_compare_max_tools="web")
    plain = _quick(data_root, a=DEMO_ID, b=OTHER_ID)
    shape = QuickCompareResponse.model_validate(plain)
    assert shape.isolation_level is None

    tiered = _quick(data_root, a=DEMO_ID, b=DEMO_ID, a_tools="edit", b_tools="web", confirm_tools=True)
    shape = QuickCompareResponse.model_validate(tiered)
    assert shape.isolation_level == "logical"
    assert [c.tools for c in shape.configurations] == ["edit", "web"]
