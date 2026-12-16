"""Subject root registration and multi-root resolution (GRO-1063).

Acceptance tests for the root model: defaults (R9), explicit replacement,
missing roots, alias rules, symlink handling (R5), reserved names (R8), the
reserved ``project`` alias, and the same-skill-two-roots digest equality.
Every case injects a temporary home; the developer machine's ``~`` is never
read.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from micro_eval.engine.subjects import (
    SubjectError,
    SubjectRoot,
    build_subject_roots,
    default_subject_roots,
    default_user_subject_roots,
    parse_subject_root_flag,
    resolve_subject,
    subject_root_available,
)
from micro_eval.models.configuration import SubjectSpec


def make_skill(root: Path, name: str = "demo-skill", *, body: str = "hello\n") -> Path:
    skill = root / name
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: %s\nversion: \"1.0\"\n---\n\nbody\n" % name, encoding="utf-8"
    )
    (skill / "extra.txt").write_text(body, encoding="utf-8")
    return skill


# ---------------------------------------------------------------------------
# #1 Default roots
# ---------------------------------------------------------------------------


def test_default_roots_are_project_plus_existing_user_dirs(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".claude" / "skills").mkdir(parents=True)
    (home / ".codex" / "skills").mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()

    roots = default_subject_roots(project, home=home)
    assert [root.alias for root in roots] == ["project", "claude-user", "codex-user"]
    assert roots[0].path == project.resolve()
    assert roots[1].path == (home / ".claude" / "skills").resolve()
    assert roots[2].path == (home / ".codex" / "skills").resolve()


def test_default_roots_without_home_directories_are_only_project(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    roots = default_subject_roots(project, home=tmp_path / "absent")
    assert [root.alias for root in roots] == ["project"]


def test_missing_default_root_is_skipped_with_debug_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    home = tmp_path / "home"
    (home / ".agents" / "skills").mkdir(parents=True)
    with caplog.at_level(logging.DEBUG, logger="micro_eval.engine.subjects"):
        roots = default_user_subject_roots(home=home)
    assert [root.alias for root in roots] == ["agents-user"]
    logged = " ".join(record.message for record in caplog.records)
    assert "claude-user" in logged and "codex-user" in logged


def test_default_root_that_is_a_file_is_skipped(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "skills").write_text("not a directory")
    roots = default_user_subject_roots(home=home)
    assert roots == []


# ---------------------------------------------------------------------------
# #2/#3/#4 Explicit roots and flag parsing
# ---------------------------------------------------------------------------


def test_explicit_roots_replace_user_defaults(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".claude" / "skills").mkdir(parents=True)
    team = tmp_path / "team-skills"
    team.mkdir()
    project = tmp_path / "project"
    project.mkdir()

    roots = build_subject_roots(
        project, [f"team={team}"], home=home
    )
    assert [root.alias for root in roots] == ["project", "team"]
    # R9: passing any flag stops the default user roots from being added.
    assert all(root.alias != "claude-user" for root in roots)


def test_missing_explicit_root_is_kept_and_warned(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    missing = tmp_path / "not-yet"
    with caplog.at_level(logging.WARNING, logger="micro_eval.engine.subjects"):
        roots = build_subject_roots(project, [f"team={missing}"])
    assert [root.alias for root in roots] == ["project", "team"]
    assert any("team" in record.message for record in caplog.records)
    # Unavailable at use time, but the alias stays declared.
    assert subject_root_available(roots[1]) is False


@pytest.mark.parametrize(
    "raw",
    [
        "no-equals-sign",
        "=path",
        "project=/tmp",
        "Bad=path",
        "1bad=path",
        "has_underscore=path",
        "a" * 33 + "=path",
        "team=",
    ],
)
def test_invalid_flag_values_are_rejected(tmp_path: Path, raw: str) -> None:
    with pytest.raises(ValueError):
        parse_subject_root_flag(raw, cwd=tmp_path)


def test_invalid_flag_values_reject_with_alias_only_messages(tmp_path: Path) -> None:
    cases = {
        "no-equals-sign": "--subject-root must be ALIAS=PATH",
        "project=/tmp": "'project' is a reserved",
        "Bad=/tmp": "invalid subject root alias 'Bad'",
        "1bad=/tmp": "invalid subject root alias '1bad'",
        "team=": "PATH must not be empty",
    }
    for raw, expected in cases.items():
        with pytest.raises(ValueError) as excinfo:
            parse_subject_root_flag(raw, cwd=tmp_path)
        assert expected in str(excinfo.value)
        assert str(tmp_path) not in str(excinfo.value)


def test_duplicate_alias_is_rejected(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    one = tmp_path / "one"
    two = tmp_path / "two"
    one.mkdir()
    two.mkdir()
    with pytest.raises(ValueError) as excinfo:
        build_subject_roots(project, [f"team={one}", f"team={two}"])
    assert "duplicate subject root alias 'team'" in str(excinfo.value)


def test_filesystem_root_and_non_directory_paths_are_refused(tmp_path: Path) -> None:
    plain_file = tmp_path / "file.txt"
    plain_file.write_text("x")
    with pytest.raises(ValueError, match="filesystem root"):
        parse_subject_root_flag("team=/", cwd=tmp_path)
    with pytest.raises(ValueError, match="not a directory"):
        parse_subject_root_flag(f"team={plain_file}", cwd=tmp_path)


def test_relative_flag_path_anchors_at_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (tmp_path / "rel-skills").mkdir()
    monkeypatch.chdir(tmp_path)
    root = parse_subject_root_flag("team=rel-skills", cwd=Path.cwd())
    assert root.path == (tmp_path / "rel-skills").resolve()


# ---------------------------------------------------------------------------
# #5 Path escapes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    ["../escape", "a/../../b", ".micro-eval/x", ".git/x", "skills/.git/config"],
)
def test_escaping_or_reserved_paths_are_rejected(tmp_path: Path, path: str) -> None:
    home = tmp_path / "home"
    make_skill(home / ".claude" / "skills")
    roots = default_subject_roots(tmp_path, home=home)
    with pytest.raises(Exception) as excinfo:
        SubjectSpec(kind="skill", root="claude-user", path=path)
    # The declaration never validates; plan-time rejection keeps subject
    # errors out of the cell stage entirely.
    assert "subject.path" in str(excinfo.value)


# ---------------------------------------------------------------------------
# #6/#6b Symlinks and reserved names below a root
# ---------------------------------------------------------------------------


def root_with_skills(tmp_path: Path) -> Path:
    root = tmp_path / "skills-root"
    root.mkdir()
    return root


def test_subject_directory_itself_a_symlink_is_rejected(tmp_path: Path) -> None:
    root = root_with_skills(tmp_path)
    outside = tmp_path / "outside"
    make_skill(outside)
    os.symlink(outside / "demo-skill", root / "demo-skill")
    roots = [SubjectRoot("team", root.resolve())]
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", root="team", path="demo-skill"), roots)
    assert excinfo.value.reason == "subject_symlink"


def test_top_level_symlink_pointing_into_another_declared_root_is_rejected(
    tmp_path: Path,
) -> None:
    # R5 maintainer scenario: claude-user/dbs-foo -> agents-user/dbs-foo.
    home = tmp_path / "home"
    agents = home / ".agents" / "skills"
    make_skill(agents, "dbs-foo")
    claude = home / ".claude" / "skills"
    claude.mkdir(parents=True)
    os.symlink(agents / "dbs-foo", claude / "dbs-foo")
    roots = [
        SubjectRoot("claude-user", claude.resolve()),
        SubjectRoot("agents-user", agents.resolve()),
    ]
    with pytest.raises(SubjectError) as claude_error:
        resolve_subject(
            SubjectSpec(kind="skill", root="claude-user", path="dbs-foo"), roots
        )
    assert claude_error.value.reason == "subject_symlink"
    # The same skill is selectable through the real root.
    resolved = resolve_subject(
        SubjectSpec(kind="skill", root="agents-user", path="dbs-foo"), roots
    )
    assert resolved.name == "dbs-foo"


def test_reserved_entry_inside_subject_is_rejected(tmp_path: Path) -> None:
    root = root_with_skills(tmp_path)
    skill = make_skill(root)
    (skill / ".codex").mkdir()
    (skill / ".codex" / "inner.txt").write_text("x")
    roots = [SubjectRoot("team", root.resolve())]
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", root="team", path="demo-skill"), roots)
    assert excinfo.value.reason == "subject_control_entry"


# ---------------------------------------------------------------------------
# #7 Root itself a symlink (R5)
# ---------------------------------------------------------------------------


def test_root_itself_may_be_a_symlink_resolved_at_declaration(tmp_path: Path) -> None:
    real = tmp_path / "real-skills"
    make_skill(real)
    linked = tmp_path / "linked-skills"
    os.symlink(real, linked, target_is_directory=True)
    root = parse_subject_root_flag(f"team={linked}", cwd=tmp_path)
    assert root.path == real.resolve()
    resolved = resolve_subject(
        SubjectSpec(kind="skill", root="team", path="demo-skill"), [root]
    )
    assert resolved.digest


def test_repointed_root_link_still_uses_registered_real_path(tmp_path: Path) -> None:
    real = tmp_path / "real-skills"
    make_skill(real)
    other = tmp_path / "other-skills"
    make_skill(other, "other-skill")
    linked = tmp_path / "linked-skills"
    os.symlink(real, linked, target_is_directory=True)
    root = parse_subject_root_flag(f"team={linked}", cwd=tmp_path)
    # After registration the original link is repointed elsewhere: the
    # fixed real path keeps working.
    linked.unlink()
    os.symlink(other, linked, target_is_directory=True)
    resolved = resolve_subject(
        SubjectSpec(kind="skill", root="team", path="demo-skill"), [root]
    )
    assert resolved.digest


def test_registered_real_path_replaced_by_symlink_is_unavailable(tmp_path: Path) -> None:
    real = tmp_path / "real-skills"
    make_skill(real)
    root = parse_subject_root_flag(f"team={real}", cwd=tmp_path)
    outside = tmp_path / "outside-skills"
    make_skill(outside)
    real.rename(tmp_path / "moved-skills")
    os.symlink(outside, real, target_is_directory=True)
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(
            SubjectSpec(kind="skill", root="team", path="demo-skill"), [root]
        )
    assert excinfo.value.reason in {"subject_root_unavailable", "subject_outside_root"}


# ---------------------------------------------------------------------------
# #8/#9 Same skill via two roots; undeclared alias
# ---------------------------------------------------------------------------


def test_same_skill_from_two_roots_shares_digest(tmp_path: Path) -> None:
    shared = tmp_path / "shared-skills"
    make_skill(shared)
    copied = tmp_path / "copied-skills"
    copied.mkdir()
    make_skill(copied)
    roots = [
        SubjectRoot("a", shared.resolve()),
        SubjectRoot("b", copied.resolve()),
    ]
    one = resolve_subject(SubjectSpec(kind="skill", root="a", path="demo-skill"), roots)
    two = resolve_subject(SubjectSpec(kind="skill", root="b", path="demo-skill"), roots)
    assert one.root_alias != two.root_alias
    assert one.digest == two.digest


def test_undeclared_alias_error_lists_declared_aliases_only(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".claude" / "skills").mkdir(parents=True)
    roots = default_subject_roots(tmp_path, home=home)
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(
            SubjectSpec(kind="skill", root="nope", path="foo"), roots
        )
    assert excinfo.value.reason == "subject_root_unknown"
    message = str(excinfo.value)
    assert "project" in message and "claude-user" in message
    assert str(tmp_path) not in message
    assert str(home) not in message


def test_project_alias_resolves_against_project_root(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".claude" / "skills").mkdir(parents=True)
    project = tmp_path / "project"
    make_skill(project / "skills")
    roots = default_subject_roots(project, home=home)
    resolved = resolve_subject(
        SubjectSpec(kind="skill", path="skills/demo-skill"), roots
    )
    assert resolved.root_alias == "project"
    assert resolved.host_path == (project / "skills" / "demo-skill").resolve()


# ---------------------------------------------------------------------------
# Review fixes (codex adversarial round)
# ---------------------------------------------------------------------------


def test_registered_root_directory_replacement_is_unavailable(tmp_path: Path) -> None:
    """Review finding 2: identity (st_dev, st_ino) pinned at registration."""
    import os as _os

    real = tmp_path / "skills-root"
    make_skill(real)
    root = parse_subject_root_flag(f"team={real}", cwd=tmp_path)
    assert root.identity is not None
    registered_dev, registered_ino = root.identity

    # Rename the registered directory away and put another plain directory
    # (with different content) at the same path: the path still opens, but
    # the identity no longer matches, so the root is unavailable.
    real.rename(tmp_path / "moved-skills")
    make_skill(real, "other-skill")
    info = _os.stat(real)
    assert (info.st_dev, info.st_ino) != (registered_dev, registered_ino)
    assert subject_root_available(root) is False
    with pytest.raises(SubjectError) as excinfo:
        resolve_subject(SubjectSpec(kind="skill", root="team", path="other-skill"), [root])
    assert excinfo.value.reason == "subject_root_unavailable"
    # The replacement content is never listed either.
    from micro_eval.engine.subjects import list_subjects

    listing = list_subjects([root])
    assert listing.roots[0].available is False
    assert listing.subjects == []


def test_symlink_to_filesystem_root_is_refused_after_resolution(tmp_path: Path) -> None:
    """Review finding 8: a symlink to '/' resolves to '/' and is refused."""
    link = tmp_path / "root-link"
    os.symlink("/", link, target_is_directory=True)
    with pytest.raises(ValueError, match="filesystem root"):
        parse_subject_root_flag(f"team={link}", cwd=tmp_path)


def test_default_root_resolving_to_filesystem_root_is_skipped(tmp_path: Path) -> None:
    """Review round 3, finding 1: a default user root whose symlink resolves
    to '/' is refused at registration — never accepted as a root, and never
    able to serve the filesystem root through the listing or local commands."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "skills").symlink_to("/", target_is_directory=True)
    project = tmp_path / "project"
    project.mkdir()

    roots = default_subject_roots(project, home=home)
    assert [root.alias for root in roots] == ["project"]
    assert all(root.path != Path(root.path.anchor) for root in roots)
    # The listing (and any default-roots command) works and lists nothing
    # from the filesystem root.
    from micro_eval.engine.subjects import list_subjects

    listing = list_subjects(roots)
    assert [status.alias for status in listing.roots] == ["project"]
    assert listing.subjects == []


def test_explicit_symlink_to_filesystem_root_still_a_parameter_error(
    tmp_path: Path,
) -> None:
    """The round-2 fix must survive the shared refusal inside registration:
    a flag whose real path is '/' stays a BadParameter, not a kept root."""
    link = tmp_path / "to-root"
    os.symlink("/", link, target_is_directory=True)
    with pytest.raises(ValueError, match="filesystem root"):
        parse_subject_root_flag(f"team={link}", cwd=tmp_path)


def test_registration_caps_explicit_roots_at_64(tmp_path: Path) -> None:
    """Review round 4, finding 3: registrations above the API listing cap
    (64 non-project roots) are refused on both registration paths."""
    from micro_eval.engine.subjects import MAX_REGISTERED_ROOTS

    assert MAX_REGISTERED_ROOTS == 64
    project = tmp_path / "project"
    project.mkdir()
    base = tmp_path / "roots"
    base.mkdir()
    flags = [f"r{i:02d}={base / f'r{i:02d}'}" for i in range(MAX_REGISTERED_ROOTS)]
    for index in range(MAX_REGISTERED_ROOTS):
        (base / f"r{index:02d}").mkdir()
    ok = build_subject_roots(project, flags)
    assert [root.alias for root in ok] == ["project"] + [f"r{i:02d}" for i in range(64)]

    overflow = flags + [f"extra={base / 'extra'}"]
    (base / "extra").mkdir()
    with pytest.raises(ValueError, match="too many subject roots"):
        build_subject_roots(project, overflow)

    from micro_eval.server.subject_roots import subject_roots_setting_from_flags

    with pytest.raises(ValueError, match="too many subject roots"):
        subject_roots_setting_from_flags(overflow)


def test_missing_root_under_symlinked_ancestor_becomes_available(tmp_path: Path) -> None:
    """Review round 5: a missing explicit root under a symlinked ancestor
    (the macOS /tmp -> /private/tmp shape) fixes the ancestor's real path at
    registration, so the root becomes available once the directory is
    created — open_dir_chain would otherwise refuse the symlink forever."""
    real_base = tmp_path / "real-base"
    real_base.mkdir()
    linked_base = tmp_path / "linked-base"
    linked_base.symlink_to(real_base, target_is_directory=True)
    target = linked_base / "new-skills"  # missing at registration time

    root = parse_subject_root_flag(f"team={target}", cwd=tmp_path)
    assert root.path == real_base.resolve() / "new-skills"
    assert subject_root_available(root) is False

    # Create the directory through the symlinked path: the registered real
    # path now opens, and subjects inside resolve normally.
    skill = target / "demo-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: demo-skill\n---\nbody\n")
    (skill / "notes.txt").write_text("x")
    assert subject_root_available(root) is True
    resolved = resolve_subject(
        SubjectSpec(kind="skill", root="team", path="demo-skill"), [root]
    )
    assert resolved.file_count == 2
    # Repointing the ancestor link afterwards does not redirect the root
    # (the ancestor was fixed at registration, R5).
    decoy = tmp_path / "decoy-base"
    decoy.mkdir()
    linked_base.unlink()
    linked_base.symlink_to(decoy, target_is_directory=True)
    assert subject_root_available(root) is True


def test_missing_default_root_under_symlinked_ancestor_resolves(tmp_path: Path) -> None:
    """The same ancestor fixation applies to missing default roots kept for
    the listing (include_missing)."""
    from micro_eval.engine.subjects import default_user_subject_roots

    real_home = tmp_path / "real-home"
    (real_home / ".claude").mkdir(parents=True)  # .claude exists, skills does not
    home = tmp_path / "linked-home"
    home.symlink_to(real_home, target_is_directory=True)

    roots = default_user_subject_roots(home=home, include_missing=True)
    claude = next(root for root in roots if root.alias == "claude-user")
    assert claude.path == real_home.resolve() / ".claude" / "skills"
    (real_home / ".claude" / "skills").mkdir()
    assert subject_root_available(claude) is True


# ---------------------------------------------------------------------------
# Review round 6: refused defaults must not re-enter via include_missing
# ---------------------------------------------------------------------------


@pytest.fixture()
def home_with_refused_default(tmp_path: Path) -> Path:
    """~/.claude/skills is a symlink to the filesystem root."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "skills").symlink_to("/", target_is_directory=True)
    return home


def test_include_missing_never_readds_a_refused_default(
    tmp_path: Path, home_with_refused_default: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """(a) include_missing=True keeps the refused claude-user out — no entry
    resolving to '/' enters any registration path."""
    from micro_eval.engine.subjects import default_user_subject_roots

    with caplog.at_level(logging.WARNING, logger="micro_eval.engine.subjects"):
        roots = default_user_subject_roots(
            home=home_with_refused_default, include_missing=True
        )
    assert [root.alias for root in roots] == ["agents-user", "codex-user"]
    assert all(root.path != Path(root.path.anchor) for root in roots)
    assert any("not usable" in record.message for record in caplog.records)


def test_serve_overlap_check_survives_refused_default(
    tmp_path: Path, home_with_refused_default: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(b) the exact serve startup path: default-mode registration feeds the
    data-root overlap check; a refused default at '/' must not make every
    data root 'overlap' and fail the launch."""
    from micro_eval.engine.subjects import default_user_subject_roots
    from micro_eval.server.subject_roots import (
        ensure_roots_away_from_data_root, subject_roots_setting_from_flags,
    )

    monkeypatch.setattr(Path, "home", lambda: home_with_refused_default)
    setting = subject_roots_setting_from_flags(None)  # what serve computes
    assert setting.mode == "default"
    assert all(item.path != "/" for item in setting.roots)
    registered = default_user_subject_roots(include_missing=True)
    data_root = tmp_path / "server-data"
    data_root.mkdir()
    # Must not raise: without the fix '/' contains every data root.
    ensure_roots_away_from_data_root(registered, data_root)


def test_server_json_fallback_excludes_refused_default(
    tmp_path: Path, home_with_refused_default: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(c) the missing/old server.json read fallback never yields a '/'
    claude-user root."""
    from micro_eval.server.subject_roots import read_server_subject_roots

    monkeypatch.setattr(Path, "home", lambda: home_with_refused_default)
    roots = read_server_subject_roots(tmp_path / "no-server-json")
    assert [root.alias for root in roots] == ["agents-user", "codex-user"]
    assert all(root.path != Path(root.path.anchor) for root in roots)


def test_refused_default_shapes_are_all_skipped(tmp_path: Path) -> None:
    """The refusal covers every exists-but-unusable shape: symlink to a
    file, plain file, and broken symlink — none re-enter include_missing."""
    from micro_eval.engine.subjects import default_user_subject_roots

    plain = tmp_path / "plain.txt"
    plain.write_text("x")
    home = tmp_path / "home"
    for name, target in (
        ("to-file", plain),
        ("broken", tmp_path / "no-such-target"),
    ):
        (home / ".claude").mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "skills").symlink_to(target)
        roots = default_user_subject_roots(home=home, include_missing=True)
        assert all(root.alias != "claude-user" for root in roots), name
        (home / ".claude" / "skills").unlink()
    (home / ".claude" / "skills").write_text("a plain file")
    roots = default_user_subject_roots(home=home, include_missing=True)
    assert all(root.alias != "claude-user" for root in roots)
