"""GRO-1237: quick-compare tool tier cap in server.json (serve flag, readers, CLI)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from micro_eval.cli.main import app
from micro_eval.server.models import ServerConfig
from micro_eval.server.quick_compare_limits import (
    read_quick_compare_max_tools,
    write_quick_compare_max_tools,
)
from micro_eval.server.subject_roots import write_subject_roots_setting, subject_roots_setting_from_flags

runner = CliRunner()


def test_missing_file_or_key_is_edit(tmp_path: Path) -> None:
    assert read_quick_compare_max_tools(tmp_path) == "edit"
    (tmp_path / "server.json").write_text(json.dumps({"bind_port": 3000}))
    assert read_quick_compare_max_tools(tmp_path) == "edit"
    assert ServerConfig.model_validate_json((tmp_path / "server.json").read_text()).quick_compare_max_tools == "edit"


@pytest.mark.parametrize("bad", ["root", "SHELL", "", None, 3, ["shell"], {"x": 1}, True])
def test_invalid_value_is_edit(tmp_path: Path, bad: object) -> None:
    (tmp_path / "server.json").write_text(json.dumps({"quick_compare_max_tools": bad}))
    assert read_quick_compare_max_tools(tmp_path) == "edit"
    config = ServerConfig.model_validate_json((tmp_path / "server.json").read_text())
    assert config.quick_compare_max_tools == "edit"


def test_unreadable_or_non_object_json_is_edit(tmp_path: Path) -> None:
    (tmp_path / "server.json").write_text("not json")
    assert read_quick_compare_max_tools(tmp_path) == "edit"
    (tmp_path / "server.json").write_text('["shell"]')
    assert read_quick_compare_max_tools(tmp_path) == "edit"


@pytest.mark.parametrize("tier", ["edit", "web", "shell"])
def test_write_roundtrip_touches_only_its_key(tmp_path: Path, tier: str) -> None:
    config_path = tmp_path / "server.json"
    config_path.write_text(json.dumps({"max_queue_size": 7}))
    write_quick_compare_max_tools(config_path, tier)
    raw = json.loads(config_path.read_text())
    assert raw == {"max_queue_size": 7, "quick_compare_max_tools": tier}
    assert read_quick_compare_max_tools(tmp_path) == tier
    assert oct(config_path.stat().st_mode & 0o777) == "0o600"


def test_subject_roots_write_keeps_the_cap(tmp_path: Path) -> None:
    config_path = tmp_path / "server.json"
    write_quick_compare_max_tools(config_path, "web")
    write_subject_roots_setting(config_path, subject_roots_setting_from_flags([f"team={tmp_path / 'x'}"]))
    assert read_quick_compare_max_tools(tmp_path) == "web"


def test_limits_command_prints_only_the_cap(tmp_path: Path) -> None:
    (tmp_path / "server.json").write_text(
        json.dumps({"quick_compare_max_tools": "shell", "data_root": "/private/path"})
    )
    result = runner.invoke(app, ["workspace", "quick-compare-limits", "--data-root", str(tmp_path)])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert set(payload) == {"schema_version", "max_tools", "sandbox_available"}
    assert payload["schema_version"] == "1.0"
    assert payload["max_tools"] == "shell"
    assert isinstance(payload["sandbox_available"], bool)


@pytest.mark.parametrize("sandbox,expected", [("seatbelt", True), (None, False)])
def test_limits_command_reports_sandbox_availability_only_as_a_boolean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sandbox: str | None, expected: bool
) -> None:
    monkeypatch.setattr(
        "micro_eval.engine.providers.os_policy.local_os_policy_sandbox", lambda: sandbox
    )
    result = runner.invoke(app, ["workspace", "quick-compare-limits", "--data-root", str(tmp_path)])
    payload = json.loads(result.stdout)
    assert payload["sandbox_available"] is expected
    assert "seatbelt" not in result.stdout


def test_limits_command_defaults_to_edit(tmp_path: Path) -> None:
    result = runner.invoke(app, ["workspace", "quick-compare-limits", "--data-root", str(tmp_path)])
    assert json.loads(result.stdout)["max_tools"] == "edit"


def test_serve_rejects_invalid_value(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["serve", "--data-root", str(tmp_path), "--quick-compare-max-tools", "root"]
    )
    assert result.exit_code == 2
    assert not (tmp_path / "server.json").exists()


class _Stop(Exception):
    pass


def _serve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *args: str) -> None:
    # Stop right after the settings are persisted, before any process starts.
    import micro_eval.server.queue as queue_module

    def boom(*_a: object, **_k: object) -> None:
        raise _Stop

    monkeypatch.setattr(queue_module, "QueueDB", boom)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    runner.invoke(app, ["serve", "--data-root", str(tmp_path / "data"), *args])


def test_serve_persists_flag_and_restart_restores_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    _serve(tmp_path, monkeypatch)
    raw = json.loads((data / "server.json").read_text())
    assert raw["quick_compare_max_tools"] == "edit"
    # Other server.json fields are unchanged apart from the new key.
    assert raw["max_queue_size"] == 100 and "allowed_hosts" in raw

    _serve(tmp_path, monkeypatch, "--quick-compare-max-tools", "shell")
    assert read_quick_compare_max_tools(data) == "shell"

    _serve(tmp_path, monkeypatch)
    assert read_quick_compare_max_tools(data) == "edit"


def test_cli_output_matches_describe_only_shape(tmp_path: Path) -> None:
    from micro_eval.models.dto_shapes import QuickCompareLimits

    result = runner.invoke(app, ["workspace", "quick-compare-limits", "--data-root", str(tmp_path)])
    assert result.exit_code == 0
    shape = QuickCompareLimits.model_validate_json(result.stdout)
    assert shape.max_tools == "edit"
    with pytest.raises(ValueError):
        QuickCompareLimits.model_validate({**json.loads(result.stdout), "sandbox_available": "true"})
