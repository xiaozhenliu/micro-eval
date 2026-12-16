"""Mount rules of a custom column (GRO-1296): model, plan checks and mount.

Acceptance and regression protection for ``models/column_mount.py``, the
``ConfigurationSpec`` mount rules, ``engine/subjects.py`` rule selection and the
digest neutrality of the legacy-equivalent form.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path, PurePosixPath

import pytest
from pydantic import ValidationError

from micro_eval.config.dimensions import compute_dimension_digests
from micro_eval.config.loader import ConfigError, _configuration_hash_material, parse_config_mapping
from micro_eval.engine.adapter import Redactor
from micro_eval.engine.execution import ExecutionContext
from micro_eval.engine.providers.base import IsolationLevel, WorkspaceHandle
from micro_eval.engine.providers.git_worktree import GitWorktreeProvider
from micro_eval.engine.providers.remote_files import CONTROL_NAMES
from micro_eval.engine.subjects import (
    MOUNT_BASE, SubjectError, SubjectRoot, harness_mount_warning, mount_rule_for, mount_subject,
    resolve_plan_subjects,
)
from micro_eval.models.column_mount import MOUNT_PROTECTED_NAMES, MountSpec, validate_mount_path
from micro_eval.models.configuration import AgentSpec, ConfigurationSpec, SubjectKind, SubjectSpec
from micro_eval.models.task import WorkspaceType

COMMAND = ["python", "agent.py"]
PROMPT_COMMAND = ["python", "agent.py", "--prompt-file", "{subject_file}"]


def column(**extra: object) -> dict:
    """One configuration entry as the loader reads it."""
    entry: dict = {"id": "c", "name": "c", "agent": {"name": "a", "command": COMMAND}}
    entry.update(extra)
    return entry


def spec(**extra: object) -> ConfigurationSpec:
    project = parse_config_mapping(
        {"project_name": "p", "configurations": [column(**extra)], "tasks": []}, "eval.yaml",
    )
    return project.configurations[0]


def reason(exc: pytest.ExceptionInfo) -> str:
    return str(exc.value)


# ---------------------------------------------------------------------------
# Path rule and shape
# ---------------------------------------------------------------------------

# Shared table: tests/contract/mount-path-cases.json, which the zod mirror in
# ui/src/lib/__tests__/project-schema.test.ts runs as well.
PATH_CASES = [
    tuple(case)
    for case in json.loads(
        (Path(__file__).resolve().parents[1] / "contract" / "mount-path-cases.json").read_text(encoding="utf-8")
    )["cases"]
]


@pytest.mark.parametrize(("value", "ok"), PATH_CASES)
def test_mount_path_rule(value: str, ok: bool) -> None:
    if ok:
        assert validate_mount_path(value, "mount.skill.target_dir") == value
        return
    with pytest.raises(ValueError) as exc:
        validate_mount_path(value, "mount.skill.target_dir")
    # The offending value is never echoed (a protected name is part of the
    # fixed message listing all of them).
    assert value not in str(exc.value) or value == "" or value.lower() in MOUNT_PROTECTED_NAMES


def test_protected_names_match_the_engine_constant() -> None:
    assert MOUNT_PROTECTED_NAMES == CONTROL_NAMES


def test_unknown_keys_are_validation_errors_without_echo() -> None:
    for mount in (
        {"sklil": {}},
        {"skill": {"target_dir": "a", "typo": 1}},
        {"instructions": {"target_file": "a", "typo": 1}},
        {"prompt": {"typo": 1}},
    ):
        with pytest.raises(ValidationError):
            MountSpec.model_validate(mount)
        # Through the loader the key never reaches the message.
        with pytest.raises(ConfigError) as exc:
            spec(harness="custom", mount=mount)
        assert "sklil" not in str(exc.value) and "typo" not in str(exc.value)
        assert "unknown field" in str(exc.value)


def test_a_rule_without_its_path_is_an_error_and_an_empty_mount_is_unset() -> None:
    with pytest.raises(ValidationError):
        MountSpec.model_validate({"skill": {}})
    assert spec(harness="custom", mount={}).mount is None
    assert MountSpec.model_validate({"prompt": {}}).has_rule("prompt")


def test_mount_is_refused_on_a_catalog_harness() -> None:
    for harness in ("claude-code", "codex-cli", "echo"):
        with pytest.raises(ConfigError) as exc:
            spec(harness=harness, agent={}, mount={"skill": {"target_dir": ".agent/skills"}})
        assert "mount is only allowed for harness: custom" in str(exc.value)


def test_prompt_rule_needs_a_separate_subject_file_argument() -> None:
    with pytest.raises(ConfigError) as exc:
        spec(harness="custom", mount={"prompt": {}})
    assert "mount.prompt requires agent.command to contain {subject_file}" in str(exc.value)
    ok = spec(harness="custom", agent={"name": "a", "command": PROMPT_COMMAND}, mount={"prompt": {}})
    assert ok.mount is not None and ok.mount.prompt is not None


@pytest.mark.parametrize("element", ["--prompt={subject_file}", "{subject_file}.md", "x{subject_file}"])
def test_subject_file_inside_a_longer_argument_is_an_error(element: str) -> None:
    with pytest.raises(ConfigError) as exc:
        spec(harness="custom", agent={"name": "a", "command": ["python", element]},
             mount={"prompt": {}})
    assert "only as a whole argument" in str(exc.value)


def test_paths_are_validated_when_a_column_is_loaded() -> None:
    for bad in ("../x", "/etc", ".agents/skills", "a/../b"):
        with pytest.raises((ConfigError, ValidationError)):
            spec(harness="custom", mount={"skill": {"target_dir": bad}})
        with pytest.raises((ConfigError, ValidationError)):
            spec(harness="custom", mount={"instructions": {"target_file": bad}})


# ---------------------------------------------------------------------------
# Plan-time rule requirement
# ---------------------------------------------------------------------------


def _roots(tmp_path: Path) -> list[SubjectRoot]:
    project = tmp_path / "project"
    skill = project / "skills" / "demo"
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text("---\nname: demo\n---\nbody\n", encoding="utf-8")
    (project / "subjects").mkdir(exist_ok=True)
    (project / "subjects" / "a.md").write_text("subject text\n", encoding="utf-8")
    return [SubjectRoot(alias="project", path=project.resolve())]


SKILL_SUBJECT = {"kind": "skill", "path": "skills/demo"}
INSTR_SUBJECT = {"kind": "instructions", "path": "subjects/a.md"}
PROMPT_SUBJECT = {"kind": "prompt", "path": "subjects/a.md"}


def test_explicit_custom_column_needs_a_rule_for_its_subject_kind(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    for subject in (SKILL_SUBJECT, INSTR_SUBJECT):
        bare = spec(harness="custom", subject=subject)
        with pytest.raises(SubjectError) as exc:
            resolve_plan_subjects([bare], roots)
        assert exc.value.reason == "subject_kind_unsupported"
        assert f"needs a mount rule; declare mount.{subject['kind']}" in str(exc.value)
    # A rule for another kind does not help.
    wrong = spec(harness="custom", subject=SKILL_SUBJECT,
                 mount={"instructions": {"target_file": "AGENT.md"}})
    with pytest.raises(SubjectError):
        resolve_plan_subjects([wrong], roots)
    right = spec(harness="custom", subject=SKILL_SUBJECT, mount={"skill": {"target_dir": ".agent/skills"}})
    evidence, _ = resolve_plan_subjects([right], roots)
    assert evidence["c"] is not None


def test_argv_style_column_keeps_the_implicit_skill_rule_and_nothing_else(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    legacy = spec(subject=SKILL_SUBJECT)
    evidence, warnings = resolve_plan_subjects([legacy], roots)
    assert evidence["c"] is not None
    # The I9.1 transition warning stays.
    assert any("subject is mounted at .claude/skills/demo/ (Claude Code rule)" in w for w in warnings)
    for subject in (INSTR_SUBJECT, PROMPT_SUBJECT):
        with pytest.raises(SubjectError) as exc:
            resolve_plan_subjects([spec(subject=subject)], roots)
        assert "is not supported on a custom column; only 'skill' is supported there" in str(exc.value)


def test_transition_warning_follows_the_effective_skill_directory(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    explicit_claude = spec(harness="custom", subject=SKILL_SUBJECT,
                           mount={"skill": {"target_dir": ".claude/skills"}})
    other = spec(harness="custom", subject=SKILL_SUBJECT, mount={"skill": {"target_dir": ".agent/skills"}})
    _, claude_warnings = resolve_plan_subjects([explicit_claude], roots)
    _, other_warnings = resolve_plan_subjects([other], roots)
    assert any("(Claude Code rule)" in w for w in claude_warnings)
    assert other_warnings == []
    # A file subject on a custom column never gets the skill-directory text.
    assert harness_mount_warning(
        spec(harness="custom", subject=INSTR_SUBJECT, mount={"instructions": {"target_file": "A.md"}}),
        redactor=Redactor({}),
    ) is None


# ---------------------------------------------------------------------------
# Mounting
# ---------------------------------------------------------------------------


def _context(tmp_path: Path, *, remote: bool = False) -> ExecutionContext:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    handle = WorkspaceHandle(
        workspace, "git_worktree", IsolationLevel.logical, workspace_type=WorkspaceType.blank,
        is_remote=remote,
    )
    return ExecutionContext(GitWorktreeProvider(tmp_path), handle)


def _mount(tmp_path: Path, subject: dict, harness: str | None, mount: dict | None, context=None):
    context = context or _context(tmp_path)
    mount_spec = None if mount is None else MountSpec.model_validate(mount)
    record = asyncio.run(mount_subject(
        SubjectSpec(kind=SubjectKind(subject["kind"]), path=subject["path"]), _roots(tmp_path), context,
        byte_limit=1 << 20, harness=harness, mount=mount_spec,
    ))
    return record, context


def test_skill_instructions_and_prompt_land_where_the_column_declares(tmp_path: Path) -> None:
    record, _ = _mount(tmp_path / "s", SKILL_SUBJECT, "custom", {"skill": {"target_dir": ".agent/skills"}})
    assert record.mount_path == ".agent/skills/demo"
    assert (tmp_path / "s" / "workspace" / ".agent/skills/demo/SKILL.md").is_file()

    (tmp_path / "i" / "workspace").mkdir(parents=True)
    (tmp_path / "i" / "workspace" / "AGENT.md").write_text("repo original\n", encoding="utf-8")
    record, _ = _mount(tmp_path / "i", INSTR_SUBJECT, "custom", {"instructions": {"target_file": "AGENT.md"}})
    assert record.mount_path == "AGENT.md" and record.replaced is True
    assert record.replaced_sha256 == hashlib.sha256(b"repo original\n").hexdigest()
    assert (tmp_path / "i" / "workspace" / "AGENT.md").read_text(encoding="utf-8") == "subject text\n"


def test_protected_prefix_exemption_is_never_widened_for_custom(tmp_path: Path) -> None:
    rule = mount_rule_for("custom", MountSpec.model_validate({"skill": {"target_dir": ".agent/skills"}}))
    assert rule.protected_prefix is None
    # Bypassing the load-time check (a stored or hand-built spec) still fails
    # at write time: the protected name is refused and nothing is written.
    forged = MountSpec.model_construct(
        skill=type("S", (), {"target_dir": ".agents/skills"})(), instructions=None, prompt=None,
    )
    context = _context(tmp_path)
    with pytest.raises(SubjectError) as exc:
        asyncio.run(mount_subject(
            SubjectSpec(kind=SubjectKind.skill, path="skills/demo"), _roots(tmp_path), context,
            byte_limit=1 << 20, harness="custom", mount=forged,
        ))
    assert exc.value.reason == "subject_mount_target_unsafe"
    assert not (tmp_path / "workspace" / ".agents").exists()


@pytest.mark.parametrize(
    ("kind", "target"),
    [("skill", ".GIT/hooks"), ("skill", ".Agents/skills"), ("instructions", ".MICRO-EVAL/x"),
     ("instructions", "docs/.Codex"), ("instructions", ".SCRATCH")],
)
def test_case_variants_of_protected_names_are_refused_at_write_time(
    tmp_path: Path, kind: str, target: str,
) -> None:
    # A forged spec skips load-time validation; the engine still refuses the
    # case variant before touching the workspace.
    rule_obj = (
        type("S", (), {"target_dir": target})() if kind == "skill" else type("I", (), {"target_file": target})()
    )
    forged = MountSpec.model_construct(**{kind: rule_obj})
    subject = SKILL_SUBJECT if kind == "skill" else INSTR_SUBJECT
    context = _context(tmp_path)
    with pytest.raises(SubjectError) as exc:
        asyncio.run(mount_subject(
            SubjectSpec(kind=SubjectKind(kind), path=subject["path"]), _roots(tmp_path), context,
            byte_limit=1 << 20, harness="custom", mount=forged,
        ))
    assert exc.value.reason == "subject_mount_target_unsafe"
    assert "protected directory name" in str(exc.value)
    assert list((tmp_path / "workspace").iterdir()) == []


def test_symlinked_parent_or_target_is_refused_and_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    # A symlinked parent directory of the skill target.
    context = _context(tmp_path / "a")
    (tmp_path / "a" / "workspace" / ".agent").symlink_to(outside)
    with pytest.raises(SubjectError) as exc:
        _mount(tmp_path / "a", SKILL_SUBJECT, "custom", {"skill": {"target_dir": ".agent/skills"}}, context)
    assert exc.value.reason == "subject_mount_target_unsafe"
    # A symlinked instructions file.
    context = _context(tmp_path / "b")
    (outside / "x.md").write_text("OUT", encoding="utf-8")
    (tmp_path / "b" / "workspace" / "AGENT.md").symlink_to(outside / "x.md")
    with pytest.raises(SubjectError) as exc:
        _mount(tmp_path / "b", INSTR_SUBJECT, "custom", {"instructions": {"target_file": "AGENT.md"}}, context)
    assert exc.value.reason == "subject_mount_target_unsafe"
    assert (outside / "x.md").read_text(encoding="utf-8") == "OUT"
    assert list(outside.iterdir()) == [outside / "x.md"]


def test_missing_rule_and_remote_file_kinds_are_fixed_errors(tmp_path: Path) -> None:
    for kind_subject, kind in ((SKILL_SUBJECT, "skill"), (INSTR_SUBJECT, "instructions"), (PROMPT_SUBJECT, "prompt")):
        with pytest.raises(SubjectError) as exc:
            _mount(tmp_path / kind, kind_subject, "custom", None)
        assert exc.value.reason == "subject_kind_unsupported"
        assert f"declares no mount rule for kind '{kind}'" in str(exc.value)
    for kind_subject, mount in (
        (INSTR_SUBJECT, {"instructions": {"target_file": "AGENT.md"}}),
        (PROMPT_SUBJECT, {"prompt": {}}),
    ):
        remote = tmp_path / ("r-" + kind_subject["kind"])
        remote.mkdir()
        with pytest.raises(SubjectError) as exc:
            _mount(tmp_path / ("m-" + kind_subject["kind"]), kind_subject, "custom", mount,
                   _context(remote, remote=True))
        assert exc.value.reason == "subject_kind_unsupported" and "remote providers" in str(exc.value)
        assert not any((remote / "workspace").iterdir())


def test_explicit_claude_skills_rule_equals_the_implicit_legacy_rule(tmp_path: Path) -> None:
    implicit, _ = _mount(tmp_path / "i", SKILL_SUBJECT, None, None)
    explicit, _ = _mount(tmp_path / "e", SKILL_SUBJECT, None, {"skill": {"target_dir": ".claude/skills"}})
    explicit_custom, _ = _mount(
        tmp_path / "c", SKILL_SUBJECT, "custom", {"skill": {"target_dir": ".claude/skills"}},
    )
    assert implicit.model_dump() == explicit.model_dump() == explicit_custom.model_dump()
    assert implicit.mount_path == str(MOUNT_BASE / "demo")
    for name in ("i", "e", "c"):
        tree = sorted(p.relative_to(tmp_path / name / "workspace").as_posix()
                      for p in (tmp_path / name / "workspace").rglob("*"))
        assert tree == [".claude", ".claude/skills", ".claude/skills/demo", ".claude/skills/demo/SKILL.md"]
    assert mount_rule_for(None, None).skill_base == PurePosixPath(".claude/skills")


# ---------------------------------------------------------------------------
# Digests
# ---------------------------------------------------------------------------


def _digests(configuration: ConfigurationSpec) -> dict:
    return compute_dimension_digests([configuration], tasks=[], subjects={}, redactor=Redactor({}))["c"]


def test_legacy_columns_and_their_explicit_form_keep_every_digest() -> None:
    plain = spec(subject=SKILL_SUBJECT)
    explicit = spec(subject=SKILL_SUBJECT, mount={"skill": {"target_dir": ".claude/skills"}})
    assert plain.digest == explicit.digest
    assert _digests(plain) == _digests(explicit)
    assert _configuration_hash_material(plain) == _configuration_hash_material(explicit)
    assert "mount" not in plain.digest_material() and "mount" not in explicit.digest_material()
    # A column without mount hashes exactly like before the field existed.
    assert "mount" not in _configuration_hash_material(plain)


def test_the_admission_digest_is_neutral_for_the_legacy_equivalent_mount(tmp_path: Path) -> None:
    from micro_eval.config.planner import build_workspace_plan
    from micro_eval.server.enqueue import plan_admission_digest

    ws_dir = tmp_path / "ws"
    (ws_dir / "tasks").mkdir(parents=True)
    (ws_dir / "skills" / "demo").mkdir(parents=True)
    (ws_dir / "skills" / "demo" / "SKILL.md").write_text("---\nname: demo\ndescription: d\n---\nbody\n")
    (ws_dir / "tasks" / "t.yaml").write_text('id: t\nname: T\ninput_payload: "x"\n')

    def digest(column_lines: str) -> str:
        (ws_dir / "eval.yaml").write_text(
            "project_name: p\nconfigurations:\n  - id: a\n    agent: {name: a, command: [cat]}\n"
            "    subject: {kind: skill, path: skills/demo}\n" + column_lines + "tasks:\n  - tasks/t.yaml\n"
        )
        return plan_admission_digest(build_workspace_plan(ws_dir, strict_paths=True), ws_dir)

    plain = digest("")
    explicit = digest("    mount: {skill: {target_dir: .claude/skills}}\n")
    other = digest("    mount: {skill: {target_dir: .agent/skills}}\n")
    # No mount and the explicit legacy form hash like a pre-GRO-1296 plan, which
    # never had a mount key; a different declared target is a visible change.
    assert plain == explicit
    assert other != plain


def test_a_declared_custom_mount_enters_the_digests() -> None:
    bare = spec(harness="custom")
    one = spec(harness="custom", mount={"skill": {"target_dir": ".agent/skills"}})
    two = spec(harness="custom", mount={"skill": {"target_dir": ".other/skills"}})
    assert len({bare.digest, one.digest, two.digest}) == 3
    assert len({_digests(bare)["harness"], _digests(one)["harness"], _digests(two)["harness"]}) == 3
    assert _digests(bare)["model"] == _digests(one)["model"]
    # A legacy-form mount on an explicit custom column is not neutral.
    assert spec(harness="custom", mount={"skill": {"target_dir": ".claude/skills"}}).digest != bare.digest
    assert json.dumps(_configuration_hash_material(one)["mount"], sort_keys=True) == \
        '{"skill": {"target_dir": ".agent/skills"}}'


# ---------------------------------------------------------------------------
# Editor round trip
# ---------------------------------------------------------------------------


def test_editor_round_trips_mount_and_keeps_other_columns_free_of_it(tmp_path: Path) -> None:
    from micro_eval.config.editor import _upsert_configuration_locked, load_raw_eval_yaml
    from micro_eval.config.loader import load_config

    path = tmp_path / "eval.yaml"
    path.write_text(
        "project_name: p\nconfigurations:\n"
        "  - id: a\n    harness: custom\n    agent: {name: a, command: [cat, '{subject_file}']}\n"
        "    mount: {skill: {target_dir: .agent/skills}, prompt: {}}\n"
        "  - id: b\n    name: b\n    agent: {name: b, command: [cat]}\ntasks: []\n",
        encoding="utf-8",
    )
    for config_id in ("a", "b"):
        config = load_config(path)
        payload = next(c for c in config.configurations if c.id == config_id).model_dump(mode="json")
        _upsert_configuration_locked(tmp_path, payload)
    raw = {entry["id"]: entry for entry in load_raw_eval_yaml(tmp_path)["configurations"]}
    assert raw["a"]["mount"] == {"skill": {"target_dir": ".agent/skills"}, "prompt": {}}
    assert "mount" not in raw["b"]
    reloaded = {c.id: c for c in load_config(path).configurations}
    assert reloaded["a"].mount is not None and reloaded["a"].mount.has_rule("skill")
    assert reloaded["b"].mount is None


@pytest.mark.parametrize("command", [["agent", "--prompt={subject_file}"], ["agent"]])
def test_argv_style_column_with_a_prompt_rule_follows_the_same_argv_rules(command: list[str]) -> None:
    # Review fix: an argv-style column (no ``harness``) that declares
    # ``mount.prompt`` gets the whole-argument rule of an explicit custom column.
    with pytest.raises(ValueError):
        ConfigurationSpec(
            id="legacy", name="legacy",
            agent=AgentSpec(name="a", command=command),
            subject={"kind": "prompt", "path": "p.md"},
            mount={"prompt": {}},
        )
