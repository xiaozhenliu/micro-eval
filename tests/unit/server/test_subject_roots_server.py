"""Team Server subject roots (GRO-1063): persistence, reads, and refusals.

Covers the single-key atomic write into server.json (R9: every start
rewrites; a restart without flags returns to defaults), the read path used by
enqueue/worker/`subjects list --data-root`, the data-root overlap refusal,
and the fail-closed behaviour on invalid registrations.
"""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from micro_eval.engine.subjects import SubjectRoot
from micro_eval.server.models import ServerConfig
from micro_eval.server.subject_roots import (
    ServerSubjectRootsError,
    ensure_roots_away_from_data_root,
    read_server_subject_roots,
    server_subject_roots,
    subject_roots_setting_from_flags,
    write_subject_roots_setting,
)


def make_skill(parent: Path, name: str = "demo-skill") -> Path:
    skill = parent / name
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: %s\nversion: \"1.0\"\n---\n\nbody\n" % name, encoding="utf-8"
    )
    (skill / "notes.txt").write_text("x", encoding="utf-8")
    return skill


# ---------------------------------------------------------------------------
# #14 The single-key atomic write
# ---------------------------------------------------------------------------


def test_write_only_touches_the_subject_roots_key(tmp_path: Path) -> None:
    config_path = tmp_path / "server.json"
    config_path.write_text(json.dumps({
        "schema_version": "1.0",
        "server_name": "team-eval-server",
        "bind_host": "0.0.0.0",
        "bind_port": 3000,
        "data_root": str(tmp_path),
        "max_queue_size": 7,
        # No allowed_hosts key: an implicit default must stay implicit.
    }))
    missing = tmp_path / "team-skills-yet-to-create"
    write_subject_roots_setting(
        config_path, subject_roots_setting_from_flags([f"team={missing}"])
    )
    raw = json.loads(config_path.read_text())
    assert raw["max_queue_size"] == 7
    assert "allowed_hosts" not in raw
    # identity is null: the flagged directory does not exist, so there is no
    # directory to pin yet (it is pinned at the next serve start). The stored
    # path carries the registration-time ancestor resolution (round 5): a
    # tmp_path under macOS /private/var has no symlinked ancestors, so the
    # stored path is the flagged one unchanged.
    assert raw["subject_roots"] == {
        "mode": "explicit",
        "roots": [{"alias": "team", "path": str(missing), "identity": None}],
    }
    mode = stat.S_IMODE(config_path.stat().st_mode)
    assert mode & 0o777 == 0o600


def test_restart_without_flags_returns_to_default_mode(tmp_path: Path) -> None:
    config_path = tmp_path / "server.json"
    config_path.write_text(ServerConfig(data_root=str(tmp_path)).model_dump_json(
        exclude={"allowed_hosts"}
    ))
    write_subject_roots_setting(
        config_path, subject_roots_setting_from_flags(["team=/tmp/x"])
    )
    assert json.loads(config_path.read_text())["subject_roots"]["mode"] == "explicit"
    # R9: a plain restart resets to default, like --host/--port.
    write_subject_roots_setting(
        config_path, subject_roots_setting_from_flags(None, home=tmp_path / "home")
    )
    setting = json.loads(config_path.read_text())["subject_roots"]
    assert setting["mode"] == "default"
    assert setting["roots"] == []


def test_explicit_setting_keeps_missing_roots(tmp_path: Path) -> None:
    missing = tmp_path / "not-yet"
    setting = subject_roots_setting_from_flags([f"team={missing}"])
    assert setting.mode == "explicit"
    assert [item.alias for item in setting.roots] == ["team"]
    assert setting.roots[0].path == str(missing)


def test_duplicate_flag_alias_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="duplicate subject root alias 'team'"):
        subject_roots_setting_from_flags([f"team={tmp_path}", f"team={tmp_path}-x"])


def test_reserved_alias_is_refused_in_the_setting(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="reserved"):
        subject_roots_setting_from_flags([f"project={tmp_path}"])


# ---------------------------------------------------------------------------
# Read path
# ---------------------------------------------------------------------------


def test_missing_server_json_falls_back_to_default_user_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    make_skill(home / ".claude" / "skills")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    roots = read_server_subject_roots(tmp_path / "data")
    assert [root.alias for root in roots] == [
        "claude-user", "agents-user", "codex-user",
    ]


def test_default_mode_uses_persisted_real_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review finding 1: the persisted registration is authoritative in both
    modes — a default root repointed or replaced after launch must not
    redirect reads, and the launch-time data-root check cannot be bypassed."""
    data_root = tmp_path / "data"
    data_root.mkdir()
    home = tmp_path / "home"
    real = tmp_path / "real-skills"
    make_skill(real)
    claude = home / ".claude" / "skills"
    claude.parent.mkdir(parents=True)
    claude.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    config_path = data_root / "server.json"
    config_path.write_text(ServerConfig(data_root=str(data_root)).model_dump_json(
        exclude={"allowed_hosts"}
    ))
    write_subject_roots_setting(
        config_path, subject_roots_setting_from_flags(None, home=home)
    )

    # The stored path is the real directory resolved at launch...
    roots = read_server_subject_roots(data_root)
    assert [root.path for root in roots] == [real.resolve()]
    # ...pinned to that directory's identity (review finding 2).
    assert roots[0].identity is not None

    # Repointing the original symlink elsewhere does not redirect reads.
    decoy = tmp_path / "decoy-skills"
    make_skill(decoy, "decoy-skill")
    claude.unlink()
    claude.symlink_to(decoy, target_is_directory=True)
    assert [root.path for root in read_server_subject_roots(data_root)] == [real.resolve()]

    # A default directory created after the launch is NOT picked up until the
    # next serve start (the registration is rewritten on every start).
    (home / ".agents" / "skills").mkdir(parents=True)
    assert [root.alias for root in read_server_subject_roots(data_root)] == ["claude-user"]

    # A plain directory replacing the registered real path is unavailable:
    # the pinned identity no longer matches.
    real.rename(tmp_path / "moved-skills")
    make_skill(real, "other-skill")
    from micro_eval.engine.subjects import subject_root_available

    assert subject_root_available(read_server_subject_roots(data_root)[0]) is False


def test_explicit_mode_reads_the_registered_roots(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    data_root.mkdir()
    team = tmp_path / "team-skills"
    make_skill(team)
    config_path = data_root / "server.json"
    config_path.write_text(json.dumps({"schema_version": "1.0"}))
    write_subject_roots_setting(
        config_path, subject_roots_setting_from_flags([f"team={team}"])
    )
    roots = read_server_subject_roots(data_root)
    assert [root.alias for root in roots] == ["team"]
    assert roots[0].path == team.resolve()


def test_server_subject_roots_prepends_the_workspace_project(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    data_root.mkdir()
    team = tmp_path / "team-skills"
    make_skill(team)
    config_path = data_root / "server.json"
    config_path.write_text(json.dumps({"schema_version": "1.0"}))
    write_subject_roots_setting(
        config_path, subject_roots_setting_from_flags([f"team={team}"])
    )
    ws = tmp_path / "workspaces" / "ws-1"
    ws.mkdir(parents=True)
    roots = server_subject_roots(data_root, ws)
    assert [root.alias for root in roots] == ["project", "team"]
    assert roots[0].path == ws.resolve()


@pytest.mark.parametrize(
    "payload",
    [
        {"mode": "explicit", "roots": [{"alias": "team"}]},  # no path
        {"mode": "explicit", "roots": [{"alias": "team", "path": "relative"}]},
        {"mode": "explicit", "roots": [{"alias": "project", "path": "/tmp"}]},
        {"mode": "explicit", "roots": [{"alias": "Bad", "path": "/tmp"}]},
        # Duplicate alias: plan resolution and by-id lookup would disagree
        # about which directory the alias names (review finding 6).
        {"mode": "explicit", "roots": [
            {"alias": "team", "path": "/tmp/one"}, {"alias": "team", "path": "/tmp/two"},
        ]},
        {"mode": "weird", "roots": []},
        {"roots": []},  # no mode
    ],
)
def test_invalid_registration_fails_closed(tmp_path: Path, payload: dict) -> None:
    data_root = tmp_path / "data"
    data_root.mkdir()
    (data_root / "server.json").write_text(
        json.dumps({"schema_version": "1.0", "subject_roots": payload})
    )
    with pytest.raises(ServerSubjectRootsError, match="server subject roots are invalid"):
        read_server_subject_roots(data_root)


def test_old_server_json_without_the_field_uses_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data"
    data_root.mkdir()
    (data_root / "server.json").write_text(json.dumps({"schema_version": "1.0"}))
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    assert read_server_subject_roots(data_root)[0].alias == "claude-user"


# ---------------------------------------------------------------------------
# data_root overlap refusal
# ---------------------------------------------------------------------------


def test_roots_overlapping_the_data_root_are_refused(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    data_root.mkdir()
    inside = data_root / "workspaces"
    inside.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(ValueError, match="'inside' overlaps the server data root"):
        ensure_roots_away_from_data_root(
            [SubjectRoot("inside", inside.resolve())], data_root
        )
    # The data root nested inside a root is refused too.
    with pytest.raises(ValueError, match="'wide' overlaps the server data root"):
        ensure_roots_away_from_data_root(
            [SubjectRoot("wide", tmp_path.resolve())], data_root
        )
    # A sibling directory is fine.
    ensure_roots_away_from_data_root(
        [SubjectRoot("ok", outside.resolve())], data_root
    )
