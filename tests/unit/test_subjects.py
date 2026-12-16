"""Subject resolution, validation, and mounting (GRO-1062).

Acceptance and regression tests for the engine's subjects module. Every
case maps to the plan's verification list: digest rules, symlink/hardlink/
special-file rejection, control names, frontmatter handling, R3 warnings,
and mount behaviour through the bounded ExecutionContext API.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import stat
from pathlib import Path

import pytest

from micro_eval.engine.execution import ExecutionContext
from micro_eval.engine.providers.base import WorkspaceHandle, IsolationLevel
from micro_eval.engine.providers.git_worktree import GitWorktreeProvider
from micro_eval.engine.subjects import (
    SubjectError,
    SubjectRoot,
    build_subject_redactor,
    default_subject_roots,
    harness_mount_warning,
    mount_subject,
    resolve_plan_subjects,
    resolve_subject,
)
from micro_eval.models.configuration import AgentSpec, ConfigurationSpec, SubjectKind, SubjectSpec
from micro_eval.models.environment import SubjectEvidence
from micro_eval.models.task import WorkspaceType

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
MARKER_SKILL = FIXTURES / "subjects" / "marker-skill"


def make_skill(root: Path, name: str = "demo-skill", *, body: str = "hello\n") -> Path:
    skill = root / "skills" / name
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: %s\nversion: \"1.0\"\n---\n\nbody\n" % name,
        encoding="utf-8",
    )
    (skill / "extra.txt").write_text(body, encoding="utf-8")
    return skill


def expected_digest(files: dict[str, bytes]) -> str:
    hasher = hashlib.sha256(b"micro-eval-subject-v1\x00")
    for relative in sorted(files, key=lambda path: path.encode("utf-8")):
        data = files[relative]
        hasher.update(relative.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(str(len(data)).encode("ascii"))
        hasher.update(b"\x00")
        hasher.update(data)
    return hasher.hexdigest()


def roots_for(root: Path) -> list[SubjectRoot]:
    # GRO-1063: default roots also read the operator home; tests inject a
    # home that does not exist so only the project root is registered and the
    # assertions stay machine-independent.
    return default_subject_roots(root, home=root.parent / "absent-home")


# ---------------------------------------------------------------------------
# Happy path: digest, counts, order independence
# ---------------------------------------------------------------------------

def test_resolve_reports_counts_and_digest(tmp_path: Path) -> None:
    skill = make_skill(tmp_path)
    spec = SubjectSpec(kind="skill", path="skills/demo-skill")
    resolved = resolve_subject(spec, roots_for(tmp_path))

    skill_md = (skill / "SKILL.md").read_bytes()
    extra = (skill / "extra.txt").read_bytes()
    assert resolved.file_count == 2
    assert resolved.total_bytes == len(skill_md) + len(extra)
    assert resolved.digest == expected_digest({"SKILL.md": skill_md, "extra.txt": extra})
    assert resolved.digest == resolved.digest.lower() and len(resolved.digest) == 64
    assert resolved.mount_name == "demo-skill"
    assert resolved.root_alias == "project"


def test_digest_ignores_file_creation_order_and_location(tmp_path: Path) -> None:
    # The same content built independently in two roots digests identically:
    # no mtime, no root alias, no host path participates.
    one_root = tmp_path / "one"
    other_root = tmp_path / "two"
    one_root.mkdir()
    other_root.mkdir()
    content = {
        "SKILL.md": b"---\nname: same\n---\nbody\n",
        "z-last.txt": b"z\n",
        "a-first.txt": b"a\n",
    }
    for root in (one_root, other_root):
        skill = root / "skills" / "same"
        skill.mkdir(parents=True)
        # Deliberately create in different orders.
        order = sorted(content) if root is one_root else reversed(sorted(content))
        for name in order:
            (skill / name).write_bytes(content[name])

    one = resolve_subject(
        SubjectSpec(kind="skill", path="skills/same"),
        default_subject_roots(one_root, home=tmp_path / "absent-home"),
    )
    two = resolve_subject(
        SubjectSpec(kind="skill", path="skills/same"),
        default_subject_roots(other_root, home=tmp_path / "absent-home"),
    )
    assert one.digest == two.digest
    assert one.digest == expected_digest(content)


def test_digest_changes_on_content_or_name_change(tmp_path: Path) -> None:
    make_skill(tmp_path, "base")
    base = resolve_subject(SubjectSpec(kind="skill", path="skills/base"), roots_for(tmp_path)).digest

    (tmp_path / "skills" / "base" / "extra.txt").write_text("hellp\n", encoding="utf-8")
    changed_byte = resolve_subject(
        SubjectSpec(kind="skill", path="skills/base"), roots_for(tmp_path)
    ).digest
    assert changed_byte != base

    (tmp_path / "skills" / "base" / "extra.txt").write_text("hello\n", encoding="utf-8")
    (tmp_path / "skills" / "base" / "extra.txt").rename(tmp_path / "skills" / "base" / "renamed.txt")
    changed_name = resolve_subject(
        SubjectSpec(kind="skill", path="skills/base"), roots_for(tmp_path)
    ).digest
    assert changed_name != base


def test_evidence_json_has_no_host_path(tmp_path: Path) -> None:
    make_skill(tmp_path)
    resolved = resolve_subject(
        SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(tmp_path)
    )
    dumped = resolved.evidence().model_dump_json()
    assert str(tmp_path) not in dumped
    assert "host_path" not in dumped
    evidence = resolved.evidence()
    assert isinstance(evidence, SubjectEvidence)
    assert evidence.kind == "skill"


def test_root_itself_may_be_a_symlink(tmp_path: Path) -> None:
    real = tmp_path / "real-project"
    make_skill(real)
    linked = tmp_path / "linked-project"
    os.symlink(real, linked, target_is_directory=True)

    via_real = resolve_subject(
        SubjectSpec(kind="skill", path="skills/demo-skill"), [SubjectRoot("project", real.resolve())]
    )
    via_link = resolve_subject(
        SubjectSpec(kind="skill", path="skills/demo-skill"), [SubjectRoot("project", linked.resolve())]
    )
    assert via_real.digest == via_link.digest


def test_plain_subdirectory_is_not_misread_as_hardlink(tmp_path: Path) -> None:
    skill = make_skill(tmp_path)
    nested = skill / "scripts"
    nested.mkdir()
    (nested / "run.py").write_text("print('x')\n", encoding="utf-8")
    resolved = resolve_subject(
        SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(tmp_path)
    )
    assert resolved.file_count == 3


# ---------------------------------------------------------------------------
# Rejections with stable reason codes
# ---------------------------------------------------------------------------

def reason_of(excinfo: pytest.ExceptionInfo[SubjectError]) -> str:
    return excinfo.value.reason


def test_file_kinds_are_rejected_on_custom_columns_at_plan_time(tmp_path: Path) -> None:
    make_skill(tmp_path)
    for kind in ("prompt", "instructions"):
        configuration = ConfigurationSpec(
            id="a", name="a", agent=AgentSpec(name="x", command=["echo"]),
            subject=SubjectSpec(kind=SubjectKind(kind), path="skills/demo-skill/extra.txt"),
        )
        with pytest.raises(SubjectError) as excinfo:
            resolve_plan_subjects([configuration], roots_for(tmp_path))
        assert reason_of(excinfo) == "subject_kind_unsupported"
        assert "custom column" in str(excinfo.value)


def test_unknown_root_alias_is_rejected(tmp_path: Path) -> None:
    make_skill(tmp_path)
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(
            SubjectSpec(kind="skill", root="custom", path="skills/demo-skill"), roots_for(tmp_path)
        )
    assert reason_of(excinfo) == "subject_root_unknown"
    assert "project" in str(excinfo.value)
    assert str(tmp_path) not in str(excinfo.value)


def test_empty_roots_do_not_fall_back_to_defaults(tmp_path: Path) -> None:
    make_skill(tmp_path)
    configuration = ConfigurationSpec(
        id="a", name="a",
        agent=AgentSpec(name="agent", command=["claude"]),
        subject=SubjectSpec(kind="skill", path="skills/demo-skill"),
    )
    # Explicit empty roots reject the subject instead of using defaults.
    with pytest.raises(SubjectError) as excinfo:
        resolve_plan_subjects([configuration], [])
    assert reason_of(excinfo) == "subject_root_unknown"


def test_skill_directory_itself_a_symlink(tmp_path: Path) -> None:
    make_skill(tmp_path, "real-skill")
    os.symlink(tmp_path / "skills" / "real-skill", tmp_path / "skills" / "linked")
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", path="skills/linked"), roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_symlink"


def test_intermediate_directory_symlink(tmp_path: Path) -> None:
    make_skill(tmp_path, "nested-skill")
    (tmp_path / "pack").symlink_to(tmp_path / "skills", target_is_directory=True)
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(
            SubjectSpec(kind="skill", path="pack/nested-skill"), roots_for(tmp_path)
        )
    assert reason_of(excinfo) == "subject_symlink"


def test_symlinked_file_inside_subject(tmp_path: Path) -> None:
    skill = make_skill(tmp_path)
    (skill / "link.txt").symlink_to(skill / "extra.txt")
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_symlink"


def test_symlink_in_deep_subdirectory(tmp_path: Path) -> None:
    skill = make_skill(tmp_path)
    deep = skill / "a" / "b"
    deep.mkdir(parents=True)
    (deep / "c").symlink_to(skill / "extra.txt")
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_symlink"


@pytest.mark.skipif(os.name == "nt", reason="hardlink semantics")
def test_hardlinked_file_rejected(tmp_path: Path) -> None:
    skill = make_skill(tmp_path)
    os.link(skill / "extra.txt", skill / "hard.txt")
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_unsafe_entry"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFO support")
def test_fifo_rejected(tmp_path: Path) -> None:
    skill = make_skill(tmp_path)
    os.mkfifo(skill / "pipe")
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_unsafe_entry"


def test_missing_skill_md(tmp_path: Path) -> None:
    skill = tmp_path / "skills" / "no-skill-md"
    skill.mkdir(parents=True)
    (skill / "notes.txt").write_text("x")
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", path="skills/no-skill-md"), roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_skill_md_missing"


def test_skill_md_as_directory(tmp_path: Path) -> None:
    skill = tmp_path / "skills" / "dir-md"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").mkdir()
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", path="skills/dir-md"), roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_skill_md_missing"


def test_missing_path_segment(tmp_path: Path) -> None:
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", path="skills/absent"), roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_not_found"


@pytest.mark.parametrize("name", [".hidden", "-leading-dash", "with space", "a" * 200 + "!" ])
def test_invalid_mount_name_rejected(tmp_path: Path, name: str) -> None:
    skill = tmp_path / "skills" / name
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\n---\n")
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(
            SubjectSpec(kind="skill", path=f"skills/{name}"), roots_for(tmp_path)
        )
    assert reason_of(excinfo) == "subject_name_invalid"


@pytest.mark.parametrize("control", [".git", ".micro-eval", ".scratch", ".codex", ".agents"])
def test_control_entry_rejected(tmp_path: Path, control: str) -> None:
    skill = make_skill(tmp_path)
    (skill / control).mkdir()
    (skill / control / "inner.txt").write_text("x")
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_control_entry"
    assert control in str(excinfo.value)


def test_byte_limit_exceeded(tmp_path: Path) -> None:
    skill = make_skill(tmp_path)
    (skill / "big.txt").write_bytes(b"x" * 2048)
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(
            SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(tmp_path), byte_limit=1024
        )
    assert reason_of(excinfo) == "subject_too_large"


def test_entry_limit_exceeded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    skill = make_skill(tmp_path)
    for index in range(10):
        (skill / f"n{index}.txt").write_text("x")
    import micro_eval.engine.subjects as subjects_module

    monkeypatch.setattr(subjects_module, "ENTRY_LIMIT", 5)
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_too_large"


# ---------------------------------------------------------------------------
# Frontmatter rules
# ---------------------------------------------------------------------------

def test_version_1_10_is_read_as_string(tmp_path: Path) -> None:
    skill = tmp_path / "skills" / "versioned"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text('---\nname: versioned\nversion: 1.10\n---\nbody\n')
    resolved = resolve_subject(SubjectSpec(kind="skill", path="skills/versioned"), roots_for(tmp_path))
    assert resolved.version == "1.10"


def test_declared_version_mismatch_is_a_warning(tmp_path: Path) -> None:
    skill = tmp_path / "skills" / "versioned"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text('---\nname: versioned\nversion: "1.3"\n---\nbody\n')
    resolved = resolve_subject(
        SubjectSpec(kind="skill", path="skills/versioned", version="1.2"), roots_for(tmp_path)
    )
    assert resolved.version == "1.3"
    assert any("declared version" in warning and "wins" in warning for warning in resolved.warnings)


@pytest.mark.parametrize(
    "content",
    [
        "no frontmatter at all\n",
        "---\n- just\n- a list\n---\n",
        "\x00\x01\x02not-utf8",
    ],
)
def test_unreadable_frontmatter_is_a_warning_not_an_error(tmp_path: Path, content: str) -> None:
    skill = tmp_path / "skills" / "broken"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(content)
    resolved = resolve_subject(
        SubjectSpec(kind="skill", path="skills/broken", version="2.0"), roots_for(tmp_path)
    )
    assert resolved.name == "broken"
    assert resolved.version == "2.0"
    assert any("frontmatter" in warning for warning in resolved.warnings)


def test_name_differs_from_directory_is_a_warning(tmp_path: Path) -> None:
    skill = tmp_path / "skills" / "dirname"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text('---\nname: frontname\n---\nbody\n')
    resolved = resolve_subject(SubjectSpec(kind="skill", path="skills/dirname"), roots_for(tmp_path))
    assert resolved.name == "frontname"
    assert resolved.mount_name == "dirname"
    assert any("differs" in warning for warning in resolved.warnings)


def test_oversized_frontmatter_is_unreadable(tmp_path: Path) -> None:
    skill = tmp_path / "skills" / "huge-frontmatter"
    skill.mkdir(parents=True)
    filler = "x" * (70 * 1024)
    (skill / "SKILL.md").write_text(f"---\nname: huge\n{filler}\n---\nbody\n")
    resolved = resolve_subject(
        SubjectSpec(kind="skill", path="skills/huge-frontmatter"), roots_for(tmp_path)
    )
    assert resolved.name == "huge-frontmatter"
    assert any("frontmatter" in warning for warning in resolved.warnings)


# ---------------------------------------------------------------------------
# R3: harness mount warning (I9.1 transitional rule)
# ---------------------------------------------------------------------------

def configuration_with_subject(command: list[str], env: dict[str, str] | None = None) -> ConfigurationSpec:
    return ConfigurationSpec(
        id="a", name="a",
        agent=AgentSpec(name="agent", command=command, env=env or {}),
        subject=SubjectSpec(kind="skill", path="skills/foo"),
    )


def test_no_warning_for_claude_commands() -> None:
    for command in (["claude", "-p"], ["/usr/local/bin/claude", "-p"]):
        assert harness_mount_warning(configuration_with_subject(command)) is None


def test_no_warning_for_echo_fixture_marker() -> None:
    warning = harness_mount_warning(
        configuration_with_subject(["/usr/bin/python3", "-c", "pass"], {"MICRO_EVAL_TEST_HARNESS": "echo-subject"})
    )
    assert warning is None


def test_warning_for_other_commands_contains_basename_only() -> None:
    warning = harness_mount_warning(
        configuration_with_subject(["/opt/secret/path/cursor-agent", "run"])
    )
    assert warning is not None
    assert "[configuration=a]" in warning
    assert ".claude/skills/foo/" in warning
    assert "cursor-agent" in warning
    assert "/opt/secret/path" not in warning


def test_no_warning_without_subject() -> None:
    configuration = ConfigurationSpec(
        id="b", name="b", agent=AgentSpec(name="agent", command=["cursor-agent"]),
    )
    assert harness_mount_warning(configuration) is None


# ---------------------------------------------------------------------------
# Plan-time map
# ---------------------------------------------------------------------------

def test_resolve_plan_subjects_map_and_warnings(tmp_path: Path) -> None:
    make_skill(tmp_path)
    mounted = configuration_with_subject(
        ["claude"], {"MICRO_EVAL_TEST_HARNESS": "echo-subject"}
    ).model_copy(update={"subject": SubjectSpec(kind="skill", path="skills/demo-skill")})
    plain = ConfigurationSpec(
        id="b", name="b", agent=AgentSpec(name="agent", command=["claude"]),
    )
    subjects, warnings = resolve_plan_subjects([mounted, plain], roots_for(tmp_path))
    assert set(subjects) == {"a", "b"}
    assert subjects["a"] is not None and subjects["a"].file_count == 2
    assert subjects["b"] is None
    assert warnings == []


# ---------------------------------------------------------------------------
# Local mounting through ExecutionContext
# ---------------------------------------------------------------------------

def local_context(tmp_path: Path) -> ExecutionContext:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    provider = GitWorktreeProvider(tmp_path)
    handle = WorkspaceHandle(
        workspace_path=workspace, provider_name="git_worktree",
        isolation_level=IsolationLevel.logical, workspace_type=WorkspaceType.blank,
    )
    return ExecutionContext(provider, handle)


def test_mount_subject_writes_files_and_preserves_executable_bit(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    skill = make_skill(project)
    script = skill / "run.sh"
    script.write_text("#!/bin/sh\necho ok\n")
    script.chmod(0o700)

    context = local_context(tmp_path)
    mounted = asyncio.run(mount_subject(
        SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(project), context,
    ))
    target = tmp_path / "workspace" / ".claude" / "skills" / "demo-skill"
    assert mounted.mount_path == ".claude/skills/demo-skill"
    assert mounted.file_count == 3
    assert (target / "SKILL.md").read_bytes() == (skill / "SKILL.md").read_bytes()
    assert (target / "extra.txt").read_bytes() == (skill / "extra.txt").read_bytes()
    assert stat.S_IMODE((target / "run.sh").stat().st_mode) & 0o700 == 0o700
    assert stat.S_IMODE((target / "SKILL.md").stat().st_mode) & 0o111 == 0
    assert context.handle.metadata["subject_mount_path"] == ".claude/skills/demo-skill"


def test_mount_does_not_overwrite_existing_target(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    make_skill(project)
    context = local_context(tmp_path)
    target = tmp_path / "workspace" / ".claude" / "skills" / "demo-skill"
    target.mkdir(parents=True)
    sentinel = target / "sentinel.txt"
    sentinel.write_text("keep me")

    with pytest.raises(SubjectError) as excinfo:
        asyncio.run(mount_subject(
            SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(project), context,
        ))
    assert reason_of(excinfo) == "subject_mount_target_exists"
    assert sentinel.read_text() == "keep me"
    assert not (target / "SKILL.md").exists()


def test_mount_refuses_workspace_claude_symlink(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    make_skill(project)
    context = local_context(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("untouched")
    (tmp_path / "workspace" / ".claude").symlink_to(outside, target_is_directory=True)
    with pytest.raises(SubjectError) as excinfo:
        asyncio.run(mount_subject(
            SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(project), context,
        ))
    assert reason_of(excinfo) == "subject_mount_target_unsafe"
    assert sentinel.read_text() == "untouched"
    assert not (outside / "skills").exists()


def test_concurrent_exclusive_creations_allow_exactly_one_winner(tmp_path: Path) -> None:
    context = local_context(tmp_path)

    async def attempt() -> bool:
        try:
            await context.create_workspace_directory(".claude/skills/race", exclusive=True)
            return True
        except Exception:
            return False

    results = asyncio.run(_gather(attempt, attempt))
    assert results.count(True) == 1


async def _gather(*coroutine_factories) -> list[bool]:
    import asyncio as _asyncio

    async def runner(factory):
        await _asyncio.sleep(0)
        return await factory()

    return await _asyncio.gather(*(runner(factory) for factory in coroutine_factories))


def test_workspace_entry_exists_and_write_roundtrip(tmp_path: Path) -> None:
    context = local_context(tmp_path)

    async def scenario() -> None:
        assert await context.workspace_entry_exists(".claude") is False
        await context.create_workspace_directory(".claude/skills/x", exclusive=True)
        assert await context.workspace_entry_exists(".claude/skills/x") is True
        await context.write_workspace_file(".claude/skills/x/file.txt", b"data", mode=0o700)
        assert await context.workspace_entry_exists(".claude/skills/x/file.txt") is True
        assert (tmp_path / "workspace" / ".claude" / "skills" / "x" / "file.txt").read_bytes() == b"data"
        mode = stat.S_IMODE((tmp_path / "workspace" / ".claude" / "skills" / "x" / "file.txt").stat().st_mode)
        assert mode & 0o700 == 0o700

    asyncio.run(scenario())


def test_write_workspace_file_rejects_unsafe_relative_paths(tmp_path: Path) -> None:
    from micro_eval.engine.providers.git_worktree import WorkspaceProviderError

    context = local_context(tmp_path)

    async def scenario() -> None:
        for bad in ("../escape", "/abs", "a/../b", "."):
            with pytest.raises(WorkspaceProviderError):
                await context.write_workspace_file(bad, b"x")

    asyncio.run(scenario())


def test_mount_subject_missing_skill_md_at_mount_time(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    make_skill(project)
    context = local_context(tmp_path)
    spec = SubjectSpec(kind="skill", path="skills/demo-skill")
    asyncio.run(mount_subject(spec, roots_for(project), context))
    # Source removed after the plan: the second mount fails closed.
    (project / "skills" / "demo-skill" / "SKILL.md").unlink()
    workspace2 = tmp_path / "workspace2"
    workspace2.mkdir()
    provider = GitWorktreeProvider(tmp_path)
    handle2 = WorkspaceHandle(
        workspace_path=workspace2, provider_name="git_worktree",
        isolation_level=IsolationLevel.logical, workspace_type=WorkspaceType.blank,
    )
    with pytest.raises(SubjectError) as excinfo:
        asyncio.run(mount_subject(spec, roots_for(project), ExecutionContext(provider, handle2)))
    assert reason_of(excinfo) == "subject_skill_md_missing"


def test_mount_uses_fixture_marker_skill(tmp_path: Path) -> None:
    import shutil

    project = tmp_path / "project"
    (project / "skills").mkdir(parents=True)
    shutil.copytree(MARKER_SKILL, project / "skills" / MARKER_SKILL.name)
    context = local_context(tmp_path)
    mounted = asyncio.run(mount_subject(
        SubjectSpec(kind="skill", path=f"skills/{MARKER_SKILL.name}"), roots_for(project), context,
    ))
    assert mounted.file_count == 2
    assert mounted.name == "marker-skill"
    assert mounted.version == "1.0"
    target = tmp_path / "workspace" / ".claude" / "skills" / "marker-skill" / "SKILL.md"
    assert b"MARKER: gro-1062-marker-a" in target.read_bytes()


# ---------------------------------------------------------------------------
# Review regression tests (GRO-1062 adversarial review)
# ---------------------------------------------------------------------------


def test_swapped_root_symlink_after_registration_fails_closed(tmp_path: Path) -> None:
    # Finding 1: the registered root path is the fixed boundary; replacing
    # it with a symlink after registration must refuse, never redirect the
    # scan to an outside directory with the same skill name.
    project = tmp_path / "project"
    make_skill(project)
    roots = default_subject_roots(project)  # resolves and fixes the real path
    outside = tmp_path / "outside"
    make_skill(outside)
    project.rename(tmp_path / "real-project")
    os.symlink(outside, project, target_is_directory=True)

    spec = SubjectSpec(kind="skill", path="skills/demo-skill")
    with pytest.raises(SubjectError) as plan_error:
        resolve_subject(spec, roots)
    assert reason_of(plan_error) in {"subject_root_unavailable", "subject_outside_root"}

    context = local_context(tmp_path)
    with pytest.raises(SubjectError) as mount_error:
        asyncio.run(mount_subject(spec, roots, context))
    assert reason_of(mount_error) == reason_of(plan_error)
    # Nothing from the outside directory was copied into the workspace.
    assert not (tmp_path / "workspace" / ".claude").exists()


def test_unsafe_destination_names_rejected_at_plan_time(tmp_path: Path) -> None:
    # Finding 4: a POSIX filename with a backslash is readable on the host
    # but the mount destination transfer would reject it; the plan must
    # reject it with the same effect (digest set == mountable set).
    skill = make_skill(tmp_path)
    (skill / "back\\slash.txt").write_text("x", encoding="utf-8")
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_unsafe_entry"


def test_over_long_destination_path_rejected_at_plan_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Finding 4: a tree whose mount destination exceeds the transfer-path
    # byte limit fails in the plan, not at mount time. Host PATH_MAX prevents
    # building a real >4096-byte tree, so the destination budget is tightened
    # via monkeypatch while the production limit itself is asserted directly.
    import micro_eval.engine.subjects as subjects_module
    from micro_eval.engine.providers.remote_files import safe_relative as real_safe_relative
    from micro_eval.engine.providers.git_worktree import WorkspaceProviderError

    with pytest.raises(WorkspaceProviderError):
        real_safe_relative("a" * 4097)

    def short_fuse(value: str):
        if len(str(value).encode()) > 256:
            raise WorkspaceProviderError("unsafe remote transfer path")
        return real_safe_relative(value)

    monkeypatch.setattr(subjects_module, "safe_relative", short_fuse)
    skill = make_skill(tmp_path)
    current = skill
    total = len(".claude/skills/demo-skill/")
    segment = "d" * 60
    while total < 300:
        current = current / segment
        current.mkdir()
        total += len(segment) + 1
    (current / "leaf.txt").write_text("x", encoding="utf-8")
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_unsafe_entry"


def test_partial_mount_failure_stays_out_of_agent_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Finding 3: when a mount fails mid-write, the already-written files must
    # still be excluded from the agent diff via the metadata marker, which is
    # set before the first file write.
    import subprocess

    from micro_eval.engine.providers.base import WorkspaceSpec
    from micro_eval.models.task import WorkspaceType

    project = tmp_path / "project"
    project.mkdir()
    make_skill(project)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t.com", "-c", "user.name=T", "commit", "-m", "init"],
        cwd=repo, check=True, capture_output=True,
    )
    provider = GitWorktreeProvider(tmp_path)
    handle = provider.create(
        WorkspaceSpec(type=WorkspaceType.git_repo, path=str(repo)),
        cell_id="cell", run_id="run",
    )
    context = ExecutionContext(provider, handle)

    import subprocess

    from micro_eval.engine.providers.base import WorkspaceSpec
    from micro_eval.engine.providers.git_worktree import WorkspaceProviderError
    from micro_eval.models.task import WorkspaceType

    calls: list[tuple[str, str | None]] = []
    original_write = context.write_workspace_file

    async def failing_write(relative, data, *, mode=0o600):
        calls.append((str(relative), handle.metadata.get("subject_mount_path")))
        if len(calls) == 2:
            raise WorkspaceProviderError("simulated second-file failure")
        return await original_write(relative, data, mode=mode)

    context.write_workspace_file = failing_write  # type: ignore[method-assign]

    with pytest.raises(SubjectError) as excinfo:
        asyncio.run(mount_subject(
            SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(project), context,
        ))
    assert reason_of(excinfo) == "subject_mount_target_unsafe"
    # The marker was present before the first write and remains set.
    assert calls[0][1] == ".claude/skills/demo-skill"
    assert handle.metadata["subject_mount_path"] == ".claude/skills/demo-skill"
    # The partial mount is invisible to the agent diff.
    observation = provider.observe_final(handle, byte_limit=1024 * 1024)
    text = observation.diff_text or ""
    assert "marker-skill" not in text and "demo-skill" not in text
    provider.cleanup(handle)


# ---------------------------------------------------------------------------
# Review regression tests, round 3 (GRO-1062 adversarial re-review)
# ---------------------------------------------------------------------------


def test_ancestor_directory_swap_fails_closed(tmp_path: Path) -> None:
    # Round-3 finding 1: replacing an ANCESTOR of the registered root with a
    # symlink must refuse — the root is opened through an O_NOFOLLOW openat
    # chain from the filesystem root, so every component is checked.
    base = tmp_path / "a" / "b"
    project = base / "project"
    make_skill(project)
    roots = default_subject_roots(project)  # resolves and fixes the real path
    outside = tmp_path / "outside"
    make_skill(outside)
    base.rename(tmp_path / "a" / "b-real")
    os.symlink(outside, base, target_is_directory=True)

    spec = SubjectSpec(kind="skill", path="skills/demo-skill")
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(spec, roots)
    assert reason_of(excinfo) == "subject_root_unavailable"
    assert str(outside) not in str(excinfo.value)


def test_unsafe_entry_names_do_not_leak_declared_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Round-3 finding 2: an entry inside the subject named after a declared
    # secret must never echo the value through validate/run error output.
    secret = "s3cr3t"
    monkeypatch.setenv("MICRO_EVAL_SECRET_LEAK", secret)
    skill = make_skill(tmp_path)
    (skill / secret).symlink_to(skill / "extra.txt")

    spec = SubjectSpec(kind="skill", path="skills/demo-skill")
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(spec, roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_symlink"
    assert secret not in str(excinfo.value)

    # The plan boundary redacts whatever a deep message might still carry.
    from micro_eval.config.loader import ConfigError
    from micro_eval.config.planner import build_run_plan
    from micro_eval.models.configuration import ProjectConfigV2
    from micro_eval.models.task import TaskSpec, WorkspaceSpec

    config = ProjectConfigV2(project_name="leak", configurations=[ConfigurationSpec(
        id="a", name="a",
        agent=AgentSpec(name="agent", command=["cat"]),
        subject=spec,
    )])
    with pytest.raises(ConfigError) as plan_error:
        build_run_plan(config, [TaskSpec(
            id="t", name="T", input_payload="x", workspace=WorkspaceSpec(),
        )], project_root=tmp_path)
    assert plan_error.value.reason == "subject_symlink"
    assert secret not in str(plan_error.value)


def test_entry_limit_enforced_while_streaming(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Round-3 finding 3: the entry cap is checked while streaming scandir,
    # before any sorting; the rejection outcome must survive the
    # restructure even with many entries in one directory.
    import micro_eval.engine.subjects as subjects_module

    skill = make_skill(tmp_path)
    for index in range(40):
        (skill / f"entry-{index:03d}.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(subjects_module, "ENTRY_LIMIT", 5)
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_too_large"


def test_non_utf8_filename_is_a_structured_plan_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Round-3 finding 4: POSIX names that cannot round-trip UTF-8 (surrogate
    # escapes) make safe_relative raise UnicodeEncodeError; the scan must map
    # that to a structured subject_unsafe_entry error. macOS refuses to
    # create non-UTF-8 filenames at all, so the trigger is injected at the
    # exact boundary while the real safe_relative behaviour is asserted
    # directly on the surrogate string.
    import micro_eval.engine.subjects as subjects_module
    from micro_eval.engine.providers.remote_files import safe_relative

    with pytest.raises(UnicodeError):
        safe_relative("skills/bad\udcffname.txt")

    def surrogate_rejecting(value: str):
        # Simulates the destination check meeting the surrogate filename.
        raise UnicodeEncodeError(
            "utf-8", "skills/bad\udcffname.txt", 0, 1, "surrogates not allowed",
        )

    monkeypatch.setattr(subjects_module, "safe_relative", surrogate_rejecting)
    make_skill(tmp_path)
    spec = SubjectSpec(kind="skill", path="skills/demo-skill")
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(spec, roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_unsafe_entry"

    from micro_eval.config.loader import ConfigError
    from micro_eval.config.planner import build_run_plan
    from micro_eval.models.configuration import ProjectConfigV2
    from micro_eval.models.task import TaskSpec, WorkspaceSpec

    def raising_scan(spec_, roots_, byte_limit):
        raise subjects_module.SubjectError(
            "subject project:skills/demo-skill contains an entry whose mount "
            "destination is not transferable (unsafe name or path too long)",
            reason="subject_unsafe_entry",
        )

    monkeypatch.setattr(subjects_module, "_scan_subject", raising_scan)
    config = ProjectConfigV2(project_name="surrogate", configurations=[ConfigurationSpec(
        id="a", name="a",
        agent=AgentSpec(name="agent", command=["cat"]),
        subject=spec,
    )])
    with pytest.raises(ConfigError) as plan_error:
        build_run_plan(config, [TaskSpec(
            id="t", name="T", input_payload="x", workspace=WorkspaceSpec(),
        )], project_root=tmp_path)
    assert plan_error.value.reason == "subject_unsafe_entry"
    assert not isinstance(plan_error.value.__cause__, UnicodeEncodeError)


def test_unsafe_frontmatter_metadata_falls_back_without_host_paths(tmp_path: Path) -> None:
    # Round-3 finding 5: frontmatter name/version carrying absolute host
    # paths fall back to the directory name / declared version with generic
    # warnings; evidence stays free of host paths.
    skill = tmp_path / "skills" / "leaky"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\n"
        "name: /Users/alice/private\n"
        'version: "/etc/passwd"\n'
        "---\nbody\n",
        encoding="utf-8",
    )
    resolved = resolve_subject(
        SubjectSpec(kind="skill", path="skills/leaky", version="9.9"), roots_for(tmp_path)
    )
    assert resolved.name == "leaky"
    assert resolved.version == "9.9"
    assert any("not a safe metadata value" in warning for warning in resolved.warnings)
    evidence_text = resolved.evidence().model_dump_json()
    assert "/Users/alice" not in evidence_text
    assert "/etc/passwd" not in evidence_text


# ---------------------------------------------------------------------------
# Review regression tests, round 4 (GRO-1062 adversarial re-review)
# ---------------------------------------------------------------------------


def test_unsafe_declared_version_falls_back_to_none(tmp_path: Path) -> None:
    # Round-4 finding 1, reviewer scenario: the declared version itself may
    # be an absolute host path; it must not survive into any evidence.
    from micro_eval.engine.subjects import _apply_frontmatter

    name, version, warnings = _apply_frontmatter(
        "marker-skill", "/private/home/alice/work", None
    )
    assert name == "marker-skill"
    assert version is None
    assert any("declared subject version is not a safe metadata value" in w for w in warnings)
    assert "/private/home/alice" not in " ".join(warnings)

    # A skill whose frontmatter has no version exercises the declared
    # fallback through the full resolve path.
    skill = tmp_path / "skills" / "no-version"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: no-version\n---\nbody\n")
    resolved = resolve_subject(
        SubjectSpec(kind="skill", path="skills/no-version", version="/private/home/alice/work"),
        roots_for(tmp_path),
    )
    assert resolved.version is None
    evidence_text = resolved.evidence().model_dump_json()
    assert "/private/home/alice" not in evidence_text


def test_r3_warning_does_not_echo_unsafe_command_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Round-4 finding 2, reviewer scenario: a declared secret as
    # agent.command[0] must not ride into warnings, caveats, or validate
    # output; the placeholder keeps the warning actionable.
    secret = "s3cr3t-command"
    monkeypatch.setenv("MICRO_EVAL_SECRET_COMMAND", secret)
    configuration = ConfigurationSpec(
        id="a", name="a",
        agent=AgentSpec(name="agent", command=[f"/opt/bin/{secret}"]),
        subject=SubjectSpec(kind="skill", path="skills/foo"),
    )
    warning = harness_mount_warning(configuration)
    assert warning is not None
    assert secret not in warning
    # A shape-safe secret basename is still replaced by its placeholder.
    assert "'[REDACTED:MICRO_EVAL_SECRET_COMMAND]' is not claude" in warning
    # An unsafe shape (absolute-path-like) is masked by the fixed placeholder.
    ugly = harness_mount_warning(configuration.model_copy(update={"agent": AgentSpec(
        name="agent", command=["/opt/bin/../weird command"],
    )}))
    assert ugly is not None and "'<command>' is not claude" in ugly
    # A safe basename is still echoed for actionable diagnostics.
    safe = harness_mount_warning(configuration_with_subject(["/usr/bin/cursor-agent"]))
    assert "'cursor-agent' is not claude" in safe

    # The plan boundary scrubs whatever a warning might still carry.
    from micro_eval.config.planner import build_run_plan
    from micro_eval.models.configuration import ProjectConfigV2
    from micro_eval.models.task import TaskSpec, WorkspaceSpec

    make_skill(tmp_path)
    config = ProjectConfigV2(project_name="r3-leak", configurations=[ConfigurationSpec(
        id="a", name="a",
        agent=AgentSpec(name="agent", command=[f"/opt/bin/{secret}"]),
        subject=SubjectSpec(kind="skill", path="skills/demo-skill"),
    )])
    plan = build_run_plan(config, [TaskSpec(
        id="t", name="T", input_payload="x", workspace=WorkspaceSpec(),
    )], project_root=tmp_path)
    assert plan.same_start_snapshot is not None
    joined = " ".join(plan.same_start_snapshot.caveats)
    assert secret not in joined
    assert any("is not claude" in caveat for caveat in plan.same_start_snapshot.caveats)


def test_mount_refuses_swapped_workspace_ancestor(tmp_path: Path) -> None:
    # Round-4 finding 3: the mount write path anchors the workspace root
    # through an O_NOFOLLOW openat chain; a workspace ancestor swapped for a
    # symlink to an outside directory cannot receive the mount.
    project = tmp_path / "project"
    project.mkdir()
    make_skill(project)

    runs_dir = tmp_path / "wspaces" / "run-1"
    workspace = runs_dir / "cell-1"
    workspace.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("untouched")

    provider = GitWorktreeProvider(tmp_path)
    handle = WorkspaceHandle(
        workspace_path=workspace, provider_name="git_worktree",
        isolation_level=IsolationLevel.logical, workspace_type=WorkspaceType.blank,
    )
    context = ExecutionContext(provider, handle)
    runs_dir.rename(tmp_path / "wspaces" / "run-1-real")
    os.symlink(outside, runs_dir, target_is_directory=True)

    with pytest.raises(SubjectError) as excinfo:
        asyncio.run(mount_subject(
            SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(project), context,
        ))
    assert reason_of(excinfo) == "subject_mount_target_unsafe"
    assert sentinel.read_text() == "untouched"
    assert not (outside / ".claude").exists()


def test_workspace_writes_refuse_swapped_ancestor(tmp_path: Path) -> None:
    # Round-4 finding 3 at the ExecutionContext level: both the exclusive
    # directory creation and the file write refuse a swapped ancestor.
    from micro_eval.engine.providers.git_worktree import WorkspaceProviderError

    runs_dir = tmp_path / "wspaces" / "run-1"
    workspace = runs_dir / "cell-1"
    workspace.mkdir(parents=True)
    outside = tmp_path / "outside-root"
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("untouched")

    context = local_context_with(workspace)
    runs_dir.rename(tmp_path / "wspaces" / "run-1-real")
    os.symlink(outside, runs_dir, target_is_directory=True)

    async def scenario() -> None:
        with pytest.raises(WorkspaceProviderError):
            await context.create_workspace_directory(".claude/skills/x", exclusive=True)
        with pytest.raises(WorkspaceProviderError):
            await context.write_workspace_file(".claude/skills/x/f.txt", b"data")

    asyncio.run(scenario())
    assert sentinel.read_text() == "untouched"
    assert not (outside / ".claude").exists()


def local_context_with(workspace: Path) -> ExecutionContext:
    provider = GitWorktreeProvider(workspace.parent.parent)
    handle = WorkspaceHandle(
        workspace_path=workspace, provider_name="git_worktree",
        isolation_level=IsolationLevel.logical, workspace_type=WorkspaceType.blank,
    )
    return ExecutionContext(provider, handle)


# ---------------------------------------------------------------------------
# Review regression tests, round 5 (GRO-1062 adversarial re-review)
# ---------------------------------------------------------------------------


def test_agent_env_secret_is_redacted_from_subject_evidence_and_caveats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Round-5 finding 1, reviewer scenario: MICRO_EVAL_SECRET_* declared in
    # agent.env (not the process env) whose value matches subject metadata.
    monkeypatch.delenv("MICRO_EVAL_SECRET_TOKEN", raising=False)
    skill = tmp_path / "skills" / "demo-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: marker-skill\nversion: \"1.0\"\n---\nbody\n"
    )
    (skill / "notes.txt").write_text("x")
    configuration = ConfigurationSpec(
        id="a", name="a",
        agent=AgentSpec(
            name="agent",
            # The R3 warning would echo this basename; it equals the secret.
            command=["/opt/bin/marker-skill"],
            env={"MICRO_EVAL_SECRET_TOKEN": "marker-skill"},
        ),
        subject=SubjectSpec(kind="skill", path="skills/demo-skill"),
    )

    from micro_eval.config.planner import build_run_plan
    from micro_eval.models.configuration import ProjectConfigV2
    from micro_eval.models.task import TaskSpec, WorkspaceSpec

    plan = build_run_plan(ProjectConfigV2(project_name="cfg-secret", configurations=[configuration]), [
        TaskSpec(id="t", name="T", input_payload="x", workspace=WorkspaceSpec()),
    ], project_root=tmp_path)
    assert plan.same_start_snapshot is not None
    # Subject evidence and caveats carry no plaintext secret value (the
    # reviewer's exact repro scope); the plan's own agent.env echo is the
    # pre-existing engine behaviour and is refused on the Team Server path.
    snapshot = plan.same_start_snapshot
    evidence = snapshot.subjects["a"]
    assert evidence is not None
    assert evidence.name == "[REDACTED:MICRO_EVAL_SECRET_TOKEN]"
    assert "marker-skill" not in snapshot.model_dump_json()
    caveats = " ".join(snapshot.caveats)
    assert "marker-skill" not in caveats
    assert "[REDACTED:MICRO_EVAL_SECRET_TOKEN]" in caveats

    # The mount evidence applies the same dual-source redaction.
    context = local_context(tmp_path)
    mounted = asyncio.run(mount_subject(
        SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(tmp_path), context,
        redactor=build_subject_redactor([configuration]),
    ))
    assert mounted.name == "[REDACTED:MICRO_EVAL_SECRET_TOKEN]"


def test_r3_warning_redacts_full_command_before_basename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Round-5 finding 2, reviewer scenario: the secret equals the *whole*
    # command path; its last segment must not survive the basename.
    secret = "/opt/private/sk-token"
    monkeypatch.setenv("MICRO_EVAL_SECRET_FULLPATH", secret)
    configuration = ConfigurationSpec(
        id="a", name="a",
        agent=AgentSpec(name="agent", command=[secret]),
        subject=SubjectSpec(kind="skill", path="skills/foo"),
    )
    warning = harness_mount_warning(configuration)
    assert warning is not None
    assert "sk-token" not in warning
    assert secret not in warning
    assert "[REDACTED:MICRO_EVAL_SECRET_FULLPATH]" in warning


def test_excessive_directory_depth_is_a_structured_error(tmp_path: Path) -> None:
    # Round-5 finding 3: a very deep (but small) tree must fail as
    # subject_too_deep, never as a RecursionError traceback.
    import micro_eval.engine.subjects as subjects_module

    skill = make_skill(tmp_path)
    current = skill
    for index in range(subjects_module.SUBJECT_MAX_DEPTH + 4):
        current = current / "d"
        current.mkdir()
    (current / "leaf.txt").write_text("x", encoding="utf-8")

    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", path="skills/demo-skill"), roots_for(tmp_path))
    assert reason_of(excinfo) == "subject_too_deep"

    from micro_eval.config.loader import ConfigError
    from micro_eval.config.planner import build_run_plan
    from micro_eval.models.configuration import ProjectConfigV2
    from micro_eval.models.task import TaskSpec, WorkspaceSpec

    config = ProjectConfigV2(project_name="deep", configurations=[ConfigurationSpec(
        id="a", name="a",
        agent=AgentSpec(name="agent", command=["cat"]),
        subject=SubjectSpec(kind="skill", path="skills/demo-skill"),
    )])
    with pytest.raises(ConfigError) as plan_error:
        build_run_plan(config, [TaskSpec(
            id="t", name="T", input_payload="x", workspace=WorkspaceSpec(),
        )], project_root=tmp_path)
    assert plan_error.value.reason == "subject_too_deep"
    assert not isinstance(plan_error.value, RecursionError)


def test_file_as_path_component_is_subject_not_found(tmp_path: Path) -> None:
    # Round-5 finding 4 (minor): a plain file in the middle of the declared
    # path is subject_not_found, not subject_symlink.
    make_skill(tmp_path)
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(
            SubjectSpec(kind="skill", path="skills/demo-skill/SKILL.md/child"),
            roots_for(tmp_path),
        )
    assert reason_of(excinfo) == "subject_not_found"


# ---------------------------------------------------------------------------
# Review regression tests, round 6 (GRO-1062 adversarial re-review)
# ---------------------------------------------------------------------------


def test_same_name_secrets_from_both_sources_are_all_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Round-6 finding 1, reviewer scenario: the process value must not be
    # lost when agent.env reuses the same secret name with another value.
    monkeypatch.setenv("MICRO_EVAL_SECRET_DUP", "process-secret")
    skill = tmp_path / "skills" / "demo-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: process-secret\nversion: \"1.0\"\n---\nbody\n"
    )
    configuration = ConfigurationSpec(
        id="a", name="a",
        agent=AgentSpec(
            name="agent", command=["cat"],
            env={"MICRO_EVAL_SECRET_DUP": "config-secret"},
        ),
        subject=SubjectSpec(kind="skill", path="skills/demo-skill"),
    )
    redactor = build_subject_redactor([configuration])
    assert "process-secret" in redactor.values.values()
    assert "config-secret" in redactor.values.values()

    subjects, _ = resolve_plan_subjects([configuration], roots_for(tmp_path))
    evidence = subjects["a"]
    assert evidence is not None
    assert evidence.name.startswith("[REDACTED:MICRO_EVAL_SECRET_DUP")
    assert "process-secret" not in evidence.model_dump_json()


def test_agent_env_secret_in_subject_path_is_rejected_and_paths_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Round-6 finding 2, reviewer scenario: a secret declared only in
    # agent.env and used as the subject path must be refused at the plan
    # boundary; surviving evidence paths are redacted.
    monkeypatch.delenv("MICRO_EVAL_SECRET_TOKEN", raising=False)
    root_skill = tmp_path / "marker-skill"
    root_skill.mkdir()
    (root_skill / "SKILL.md").write_text("---\nname: marker-skill\n---\nbody\n")

    from micro_eval.config.loader import ConfigError
    from micro_eval.config.planner import build_run_plan
    from micro_eval.models.configuration import ProjectConfigV2
    from micro_eval.models.task import TaskSpec, WorkspaceSpec

    config = ProjectConfigV2(project_name="path-secret", configurations=[
        ConfigurationSpec(
            id="a", name="a",
            agent=AgentSpec(
                name="agent", command=["cat"],
                env={"MICRO_EVAL_SECRET_TOKEN": "marker-skill"},
            ),
            subject=SubjectSpec(kind="skill", path="marker-skill"),
        ),
    ])
    with pytest.raises(ConfigError) as excinfo:
        build_run_plan(config, [TaskSpec(
            id="t", name="T", input_payload="x", workspace=WorkspaceSpec(),
        )], project_root=tmp_path)
    assert excinfo.value.reason == "declared_secret_in_subject"
    assert "marker-skill" not in str(excinfo.value)

    # The evidence layer redacts paths independently of the plan rejection:
    # a path containing a secret declared by ANY column is written into
    # evidence only in redacted form (resolve/mount level; the planner-level
    # rejection above is the first barrier, this is the second).
    make_skill(tmp_path)
    secret_holder = ConfigurationSpec(
        id="a", name="a",
        agent=AgentSpec(
            name="agent", command=["cat"],
            env={"MICRO_EVAL_SECRET_DIR": "demo-skill"},
        ),
    )
    mounted = ConfigurationSpec(
        id="b", name="b",
        agent=AgentSpec(name="agent", command=["cat"]),
        subject=SubjectSpec(kind="skill", path="skills/demo-skill"),
    )
    subjects, _ = resolve_plan_subjects(
        [secret_holder, mounted], roots_for(tmp_path)
    )
    evidence = subjects["b"]
    assert evidence is not None
    assert evidence.relative_path.startswith("skills/[REDACTED:")
    assert "skills/demo-skill" not in evidence.model_dump_json()

    context = local_context(tmp_path)
    mount = asyncio.run(mount_subject(
        mounted.subject, roots_for(tmp_path), context,
        redactor=build_subject_redactor([secret_holder, mounted]),
    ))
    assert mount.mount_path.startswith(".claude/skills/[REDACTED:")
    assert "demo-skill" not in mount.model_dump_json()
