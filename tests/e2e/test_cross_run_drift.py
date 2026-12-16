"""GRO-1284 acceptance: per-dimension cross-run drift through the CLI.

Three real ``micro-eval run`` subprocesses over the same project: a change of
skill file content (same path) is reported as subject-dimension drift, a
repetitions-only change is not drift, and the SQLite index records the same
breakpoints before and after a rebuild.
"""

from __future__ import annotations

from pathlib import Path

from micro_eval.decision.trend import compute_trend
from micro_eval.store.sqlite_store import SqliteStore
from tests.e2e.test_dimension_comparability import run_cli, seed_project


def _drift_caveats(record: dict) -> list[str]:
    return [c for c in record["same_start_snapshot"]["caveats"] if "changed in dimension" in c]


def test_skill_content_change_is_subject_drift_and_repetitions_is_not(tmp_path: Path) -> None:
    seed_project(tmp_path)
    first = run_cli(tmp_path)
    assert _drift_caveats(first) == []

    # Same path, new content: only the subject digest of the candidate changes.
    notes = tmp_path / "skills" / "marker-skill" / "notes.txt"
    notes.write_text(notes.read_text(encoding="utf-8") + "edited\n", encoding="utf-8")
    second = run_cli(tmp_path)
    caveats = _drift_caveats(second)
    assert len(caveats) == 1
    assert "'cand'" in caveats[0] and "dimension subject" in caveats[0]
    assert first["id"] in caveats[0]
    assert any("dimension subject" in c for c in second["decision"]["caveats"])

    # Repetitions belongs to no dimension: no drift notice, whole-config digest still moves.
    eval_yaml = tmp_path / "eval.yaml"
    eval_yaml.write_text(
        eval_yaml.read_text(encoding="utf-8").replace(
            "role: candidate\n", "role: candidate\n    repetitions: 2\n"
        ),
        encoding="utf-8",
    )
    third = run_cli(tmp_path)
    assert third["same_start_snapshot"]["configuration_digests"]["cand"] != (
        second["same_start_snapshot"]["configuration_digests"]["cand"]
    )
    assert _drift_caveats(third) == []
    assert not any("changed in dimension" in c for c in third["decision"]["caveats"])

    # The index holds the same breakpoints, and a rebuild reproduces them.
    trend = compute_trend(tmp_path, "cand")
    assert [bp.run_id for bp in trend.breakpoints] == [second["id"]]
    assert trend.breakpoints[0].dimensions == ["subject"]
    assert trend.dimension_breakpoints == {"subject": [second["id"]]}
    assert not compute_trend(tmp_path, "base").breakpoints

    (tmp_path / ".micro-eval" / "index.db").unlink()
    store = SqliteStore(tmp_path)
    try:
        assert store.import_json_runs() == 3
    finally:
        store.close()
    rebuilt = compute_trend(tmp_path, "cand")
    assert rebuilt == trend
