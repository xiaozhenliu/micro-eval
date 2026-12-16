"""Subject discovery, listing, and by-id lookup (GRO-1063, R23/R30).

Acceptance tests for the shared candidate filter: discovery rules (depth,
nested skills, skip lists, caps, frontmatter fallback), the equivalence
between ``discover_subjects`` and ``lookup_subject``, the skipped-entry
shape, secret redaction, and the truncation behaviour.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import micro_eval.engine.subjects as subjects_module
from micro_eval.engine.subjects import (
    SubjectLookupError,
    SubjectRoot,
    discover_subjects,
    list_subjects,
    lookup_subject,
)


def make_skill(parent: Path, name: str, *, frontmatter: str | None = "---\n---\n") -> Path:
    skill = parent / name
    skill.mkdir(parents=True)
    body = f"{frontmatter}\nbody\n" if frontmatter else "body\n"
    (skill / "SKILL.md").write_text(body, encoding="utf-8")
    (skill / "notes.txt").write_text("x", encoding="utf-8")
    return skill


@pytest.fixture()
def tree(tmp_path: Path) -> Path:
    """A fixture tree with one of every discovery case."""
    root = tmp_path / "skills-root"
    root.mkdir()
    make_skill(root, "plain-skill", frontmatter='---\nname: plain-skill\nversion: "1.2"\n---')
    # Top-level symlink (the maintainer's dbs-* case, R5).
    (root / "linked-skill").symlink_to(root / "plain-skill", target_is_directory=True)
    # Symlink pointing outside the root entirely.
    outside = tmp_path / "outside"
    make_skill(outside, "outside-skill")
    (root / "outside-link").symlink_to(outside / "outside-skill", target_is_directory=True)
    # Inner symlink.
    inner = make_skill(root, "inner-link-skill")
    (inner / "link.txt").symlink_to(inner / "notes.txt")
    # Reserved name inside a skill (R8).
    reserved = make_skill(root, "reserved-skill")
    (reserved / ".agents").mkdir()
    (reserved / ".agents" / "secret.txt").write_text("x")
    # SKILL.md present but a directory, not a plain file.
    broken = make_skill(root, "broken-md-skill", frontmatter=None)
    (broken / "SKILL.md").unlink()
    (broken / "SKILL.md").mkdir()
    (broken / "SKILL.md" / "nested.txt").write_text("x")
    # Directory without SKILL.md containing a deeper skill (depth 2).
    make_skill(root / "pack", "nested-skill")
    # Depth 4: never listed.
    make_skill(root / "a" / "b" / "c", "deep-skill")
    # Skill nested inside another skill: the outer one wins.
    outer = make_skill(root, "outer-skill")
    make_skill(outer / "inner-dir", "hidden-inner-skill")
    # node_modules is never entered.
    make_skill(root / "node_modules", "bundled-skill")
    return root


def roots_for(root: Path) -> list[SubjectRoot]:
    return [SubjectRoot("team", root.resolve())]


def ids_of(listing) -> list[str]:  # type: ignore[no-untyped-def]
    return [entry.id for entry in listing.subjects]


# ---------------------------------------------------------------------------
# #11 Discovery rules
# ---------------------------------------------------------------------------


def test_discovery_lists_expected_skills_and_skips(tree: Path) -> None:
    listing = list_subjects(roots_for(tree))
    entries = {entry.id for entry in listing.subjects}
    assert "team:plain-skill" in entries
    assert "team:pack/nested-skill" in entries  # depth 2 is in range
    assert "team:outer-skill" in entries
    # Not listed: depth-4, skill-in-skill, node_modules, no-SKILL.md dirs.
    assert not any("deep-skill" in entry.id for entry in listing.subjects)
    assert not any("hidden-inner-skill" in entry.id for entry in listing.subjects)
    assert not any("bundled-skill" in entry.id for entry in listing.subjects)
    assert not any("inner-dir" in entry.id for entry in listing.subjects)

    skips = {item.relative_path: item.reason for item in listing.skipped}
    assert skips["linked-skill"] == "symlink"
    assert skips["outside-link"] == "symlink"
    assert skips["inner-link-skill"] == "symlink"
    assert skips["reserved-skill"] == "reserved_name"
    assert skips["broken-md-skill"] == "invalid_skill_md"
    # node_modules entries are neither listed nor skipped.
    assert not any("node_modules" in path for path in skips)
    # Skip entries carry exactly alias/relative_path/reason, never targets.
    dumped = listing.model_dump_json()
    assert str(tree.parent) not in dumped
    for item in listing.skipped:
        assert set(item.model_dump()) == {"alias", "relative_path", "reason"}


def test_listing_reports_root_status_and_schema_version(tree: Path) -> None:
    listing = list_subjects(roots_for(tree))
    assert listing.schema_version == "1.0"
    assert listing.roots[0].alias == "team"
    assert listing.roots[0].available is True
    assert listing.roots[0].subject_count == len(listing.subjects)
    assert listing.skipped_truncated is False
    assert listing.truncated is False


def test_unavailable_root_is_empty_but_listed(tmp_path: Path) -> None:
    roots = [SubjectRoot("team", tmp_path / "missing")]
    listing = list_subjects(roots)
    assert listing.roots == [subjects_module.SubjectRootStatus(
        alias="team", available=False, subject_count=0, truncated=False,
    )]
    assert listing.subjects == []


def test_frontmatter_fallback_still_lists_the_skill(tmp_path: Path) -> None:
    root = tmp_path / "skills-root"
    root.mkdir()
    make_skill(root, "no-frontmatter", frontmatter=None)
    listing = list_subjects(roots_for(root))
    (entry,) = listing.subjects
    assert entry.name == "no-frontmatter"
    assert entry.version is None


def test_entry_fields_are_exactly_six(tmp_path: Path) -> None:
    root = tmp_path / "skills-root"
    make_skill(root, "demo", frontmatter='---\nname: demo\nversion: "2.0"\n---')
    (entry,) = list_subjects(roots_for(root)).subjects
    assert set(entry.model_dump()) == {
        "id", "alias", "relative_path", "name", "version", "digest",
    }
    assert entry.id == "team:demo"
    assert len(entry.digest) == 64


# ---------------------------------------------------------------------------
# #12 Every listed id resolves through resolve_subject
# ---------------------------------------------------------------------------


def test_every_listed_id_resolves(tree: Path) -> None:
    from micro_eval.engine.subjects import resolve_subject
    from micro_eval.models.configuration import SubjectSpec

    roots = roots_for(tree)
    for entry in discover_subjects(roots):
        relative = entry.id.partition(":")[2]
        resolved = resolve_subject(
            SubjectSpec(kind="skill", root="team", path=relative), roots
        )
        assert resolved.digest == entry.digest


# ---------------------------------------------------------------------------
# #12b lookup_subject equivalence (R23)
# ---------------------------------------------------------------------------


def test_lookup_agrees_with_discovery_on_every_directory(tree: Path) -> None:
    roots = roots_for(tree)
    listed = {entry.id for entry in discover_subjects(roots)}
    skipped = {f"team:{item.relative_path}" for item in list_subjects(roots).skipped}

    for subject_id in listed:
        assert lookup_subject(subject_id, roots).id == subject_id
    for subject_id in skipped:
        with pytest.raises(SubjectLookupError) as excinfo:
            lookup_subject(subject_id, roots)
        expected = next(
            item.reason for item in list_subjects(roots).skipped
            if f"team:{item.relative_path}" == subject_id
        )
        assert excinfo.value.reason == expected

    # Listed-unknown and skipped-unknown directories are both refused.
    for subject_id in (
        "team:no-such-dir",
        "team:a/b/c/deep-skill",  # depth 4
        "team:outer-skill/inner-dir/hidden-inner-skill",  # nested in a skill
        "team:node_modules/bundled-skill",
        "team:.git/hooks",
    ):
        with pytest.raises(SubjectLookupError) as excinfo:
            lookup_subject(subject_id, roots)
        assert excinfo.value.reason == "not_found"


def test_lookup_rejects_undeclared_and_malformed_ids(tree: Path) -> None:
    roots = roots_for(tree)
    with pytest.raises(SubjectLookupError) as excinfo:
        lookup_subject("nope:plain-skill", roots)
    assert excinfo.value.reason == "root_not_declared"
    # Team Server roots have no project alias (R9).
    with pytest.raises(SubjectLookupError) as project_error:
        lookup_subject("project:skills/foo", roots)
    assert project_error.value.reason == "root_not_declared"
    for bad in ("plain-skill", ":x", "team:/abs", "team:../x", "team:a//b"):
        with pytest.raises(SubjectLookupError) as excinfo:
            lookup_subject(bad, roots)
        assert excinfo.value.reason in {"not_found", "root_not_declared"}
    message = str(excinfo.value)
    assert str(tree) not in message


def test_lookup_unavailable_root_is_refused(tmp_path: Path) -> None:
    roots = [SubjectRoot("team", tmp_path / "missing")]
    with pytest.raises(SubjectLookupError) as excinfo:
        lookup_subject("team:foo", roots)
    assert excinfo.value.reason == "root_not_declared"


def test_lookup_calls_resolve_subject_once_for_the_target(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    original = subjects_module.resolve_subject

    def counting(spec, roots, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(spec.display())
        return original(spec, roots, **kwargs)

    monkeypatch.setattr(subjects_module, "resolve_subject", counting)
    lookup_subject("team:pack/nested-skill", roots_for(tree))
    assert calls == ["team:pack/nested-skill"]


def test_lookup_survives_listing_truncation_but_keeps_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Tighten the per-root cap: the second skill is beyond the truncation
    # point yet still lookup-able (documented limitation), while an escaping
    # or symlinked candidate stays refused.
    root = tmp_path / "skills-root"
    make_skill(root, "skill-a")
    make_skill(root, "skill-b")
    (root / "skill-c").symlink_to(root / "skill-a", target_is_directory=True)
    monkeypatch.setattr(subjects_module, "LISTING_MAX_PER_ROOT", 1)
    listing = list_subjects(roots_for(root))
    assert listing.truncated is True
    assert [entry.id for entry in listing.subjects] == ["team:skill-a"]
    assert lookup_subject("team:skill-b", roots_for(root)).id == "team:skill-b"
    with pytest.raises(SubjectLookupError) as excinfo:
        lookup_subject("team:skill-c", roots_for(root))
    assert excinfo.value.reason == "symlink"


def test_skipped_cap_sets_skipped_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "skills-root"
    root.mkdir()
    make_skill(root, "real-skill")
    for index in range(4):
        (root / f"link-{index}").symlink_to(root / "real-skill", target_is_directory=True)
    monkeypatch.setattr(subjects_module, "SKIPPED_LIMIT", 2)
    listing = list_subjects(roots_for(root))
    assert len(listing.skipped) == 2
    assert listing.skipped_truncated is True


# ---------------------------------------------------------------------------
# #13 Secrets never surface through the listing
# ---------------------------------------------------------------------------


def test_listing_redacts_declared_secrets_in_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MICRO_EVAL_SECRET_SKILLNAME", "sk-test-123")
    root = tmp_path / "skills-root"
    root.mkdir()
    (root / "leaky-skill").mkdir()
    (root / "leaky-skill" / "SKILL.md").write_text(
        "---\nname: sk-test-123\nversion: sk-test-123\n---\nbody\n"
    )
    listing = list_subjects(roots_for(root))
    dumped = listing.model_dump_json()
    assert "sk-test-123" not in dumped
    assert "[REDACTED:MICRO_EVAL_SECRET_SKILLNAME]" in dumped


# ---------------------------------------------------------------------------
# Byte budget
# ---------------------------------------------------------------------------


def test_total_byte_budget_truncates_the_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "skills-root"
    root.mkdir()
    # Deterministic sizes: each skill reads exactly 24 bytes.
    for name in ("skill-one", "skill-two"):
        skill = root / name
        skill.mkdir()
        (skill / "SKILL.md").write_bytes(b"x" * 20)
        (skill / "notes.txt").write_bytes(b"x" * 4)
    monkeypatch.setattr(subjects_module, "LISTING_TOTAL_BYTES", 30)
    listing = list_subjects(roots_for(root))
    assert listing.truncated is True
    assert [entry.id for entry in listing.subjects] == ["team:skill-one"]


def test_per_subject_size_limit_records_a_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "skills-root"
    skill = make_skill(root, "big-skill")
    (skill / "big.txt").write_bytes(b"x" * 4096)
    listing = list_subjects(roots_for(root), byte_limit=1024)
    assert listing.subjects == []
    assert listing.skipped[0].reason == "too_large"
    assert listing.skipped[0].relative_path == "big-skill"


# ---------------------------------------------------------------------------
# Review fixes (codex adversarial round)
# ---------------------------------------------------------------------------


def test_secret_named_candidate_is_skipped_not_selectable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 3, finding 2 (directory-name shape): a candidate whose
    path/id changes under redaction is NOT selectable — the redacted id could
    never be looked up again, so it degrades to a ``redacted`` skip."""
    secret = "sk-dir-secret"
    monkeypatch.setenv("MICRO_EVAL_SECRET_DIRNAME", secret)
    root = tmp_path / "skills-root"
    root.mkdir()
    make_skill(root, secret)
    make_skill(root, "plain-skill")
    (root / f"{secret}-link").symlink_to(root / secret, target_is_directory=True)
    listing = list_subjects(roots_for(root))
    dumped = listing.model_dump_json()
    assert secret not in dumped
    # Only the clean skill is selectable; the secret-named directory and the
    # secret-named symlink are both redacted skips.
    assert [entry.id for entry in listing.subjects] == ["team:plain-skill"]
    skips = {item.relative_path: item.reason for item in listing.skipped}
    assert skips["[REDACTED:MICRO_EVAL_SECRET_DIRNAME]"] == "redacted"
    assert skips["[REDACTED:MICRO_EVAL_SECRET_DIRNAME]-link"] == "redacted"
    # Lookup agrees the redacted candidate is not selectable; the placeholder
    # id is not addressable either.
    with pytest.raises(SubjectLookupError) as excinfo:
        lookup_subject(f"team:{secret}", roots_for(root))
    assert excinfo.value.reason == "redacted"
    with pytest.raises(SubjectLookupError):
        lookup_subject("team:[REDACTED:MICRO_EVAL_SECRET_DIRNAME]", roots_for(root))


def test_root_alias_hit_by_secret_is_omitted_from_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 3, finding 2 (alias shape): a root whose alias matches a
    declared secret cannot appear in any response-safe form, so the whole
    root is omitted and its alias is not addressable."""
    monkeypatch.setenv("MICRO_EVAL_SECRET_ALIAS", "sk-alias")
    root = tmp_path / "skills-root"
    root.mkdir()
    make_skill(root, "demo-skill")
    clean = tmp_path / "clean-skills"
    make_skill(clean, "demo-skill")
    listing = list_subjects([
        SubjectRoot("sk-alias", root.resolve()),
        SubjectRoot("team", clean.resolve()),
    ])
    assert [status.alias for status in listing.roots] == ["team"]
    assert [entry.id for entry in listing.subjects] == ["team:demo-skill"]
    with pytest.raises(SubjectLookupError) as excinfo:
        lookup_subject("sk-alias:demo-skill", [
            SubjectRoot("sk-alias", root.resolve()),
        ])
    assert excinfo.value.reason == "root_not_declared"
    assert "sk-alias" not in str(excinfo.value)


def test_global_subject_cap_never_emits_the_boundary_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review finding 4: the (max+1)-th entry must not be emitted; the
    consumer schema hard-caps subjects at 500."""
    root = tmp_path / "skills-root"
    make_skill(root, "skill-a")
    make_skill(root, "skill-b")
    monkeypatch.setattr(subjects_module, "LISTING_MAX_TOTAL", 1)
    listing = list_subjects(roots_for(root))
    assert [entry.id for entry in listing.subjects] == ["team:skill-a"]
    assert listing.truncated is True


def test_invalid_candidate_directory_names_are_skipped_not_fatal(
    tmp_path: Path,
) -> None:
    """Review finding 5: a directory whose name cannot form a valid subject
    path (control character, Windows drive prefix) is a skip, not an
    uncaught validation error that aborts the whole listing."""
    root = tmp_path / "skills-root"
    make_skill(root, "good-skill")
    for bad_name in ("bad\nname", "C:foo"):
        skill = root / bad_name
        skill.mkdir()
        (skill / "SKILL.md").write_text("---\n---\nbody\n")
    listing = list_subjects(roots_for(root))
    assert [entry.id for entry in listing.subjects] == ["team:good-skill"]
    # Round 3 finding 4: the control-character name is normalized to the
    # fixed placeholder; the drive-prefix name is representable and stays.
    by_path = {item.relative_path: item.reason for item in listing.skipped}
    assert by_path["<invalid-name>"] == "invalid_skill_md"
    assert by_path["C:foo"] == "invalid_skill_md"
    assert "bad\nname" not in json.dumps(json.loads(listing.model_dump_json()))
    # The same tree through lookup: such an id is rejected (lexically
    # invalid), never resolved — both entries agree it is not selectable.
    for bad_id in ("team:bad\nname", "team:C:foo"):
        with pytest.raises(SubjectLookupError) as excinfo:
            lookup_subject(bad_id, roots_for(root))
        assert excinfo.value.reason == "not_found"


def test_failed_candidate_reads_count_toward_the_byte_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 3, finding 3: candidates that read ~N bytes and then fail
    (trailing symlink inside) must consume the cumulative budget, so a long
    string of them truncates instead of reading unbounded bytes."""
    import micro_eval.engine.subjects as sm

    root = tmp_path / "skills-root"
    root.mkdir()
    for index in range(4):
        skill = root / f"failing-{index}"
        skill.mkdir()
        (skill / "SKILL.md").write_bytes(b"x" * 10)
        (skill / "data.bin").write_bytes(b"x" * 10)
        # The trailing symlink fails the scan AFTER 20 bytes were read.
        (skill / "link.txt").symlink_to(skill / "data.bin")
    # Budget covers exactly two failing candidates (2 x 20 bytes).
    monkeypatch.setattr(sm, "LISTING_TOTAL_BYTES", 40)
    listing = list_subjects(roots_for(root))
    assert listing.subjects == []
    assert listing.truncated is True
    symlink_skips = [item for item in listing.skipped if item.reason == "symlink"]
    assert len(symlink_skips) == 2  # the third candidate hits the budget


def test_backslash_named_entry_does_not_invalidate_the_listing(
    tmp_path: Path,
) -> None:
    """Review round 3, finding 4: a POSIX name the response schema cannot
    carry (backslash) is normalized to a placeholder skip; the valid skills
    stay listed and the payload still serializes."""
    root = tmp_path / "skills-root"
    make_skill(root, "good-skill")
    (root / "bad\\name").symlink_to(root / "good-skill", target_is_directory=True)
    listing = list_subjects(roots_for(root))
    assert [entry.id for entry in listing.subjects] == ["team:good-skill"]
    skip = next(item for item in listing.skipped if "\\" not in item.relative_path)
    assert skip.relative_path == "<invalid-name>"
    assert skip.reason == "symlink"
    # The whole payload round-trips JSON with no backslash path inside.
    dumped = listing.model_dump_json()
    assert "bad\\name" not in dumped
    assert json.loads(dumped)["subjects"][0]["id"] == "team:good-skill"


def test_make_skip_normalizes_unrepresentable_paths(tmp_path: Path) -> None:
    """Shape normalization directly, including non-UTF-8 surrogate names
    (POSIX-legal) that cannot round-trip JSON at all."""
    from micro_eval.engine.subjects import _make_skip
    from micro_eval.engine.adapter import Redactor

    redactor = Redactor.from_env()
    for bad in ("a\\b", "con\nname", "lead/", "/abs", "a/./b", "", "x" * 2000, "bad\udcffname"):
        skip = _make_skip("team", bad, "symlink", redactor)
        assert skip.relative_path == "<invalid-name>", bad
        assert skip.reason == "symlink"
    # Redaction dominates the reason when the name matched a secret.
    skip = _make_skip("team", "ok-name", "symlink", redactor)
    assert skip.relative_path == "ok-name"


def test_unrepresentable_success_path_becomes_a_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 4, finding 1: a valid skill under a non-UTF-8 ancestor
    name must degrade to a placeholder skip, never an entry whose
    relative_path/id would crash the listing's JSON serialization."""
    from micro_eval.engine.subjects import ResolvedSubject, SubjectListing

    root = tmp_path / "skills-root"
    root.mkdir()
    fake = ResolvedSubject(
        kind="skill", root_alias="team", relative_path="bad\udcff/skill",
        name="skill", version=None, digest="a" * 64, file_count=1,
        total_bytes=5, mount_name="skill",
    )
    monkeypatch.setattr(subjects_module, "resolve_subject", lambda spec, roots, **kw: fake)
    outcome, total_bytes = subjects_module._evaluate_candidate(
        SubjectRoot("team", root.resolve()), ("bad\udcff", "skill"), byte_limit=1024,
    )
    assert isinstance(outcome, subjects_module.SubjectSkip)
    assert outcome.relative_path == "<invalid-name>"
    assert outcome.reason == "invalid_skill_md"
    assert total_bytes == 5  # the read bytes still charge the budget
    # The payload (skip included) serializes; an entry would have crashed.
    listing = SubjectListing(
        roots=[], subjects=[], skipped=[outcome], skipped_truncated=False, truncated=False,
    )
    dumped = listing.model_dump_json()
    assert "bad\udcff" not in dumped
    assert "<invalid-name>" in dumped
