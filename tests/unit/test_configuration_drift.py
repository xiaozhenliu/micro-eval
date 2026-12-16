"""Cross-run configuration comparability caveats (issue #2).

A configuration id is the identity used to compare runs. When its content (its
recorded digest) changes under a reused id, results across runs are no longer
directly comparable; the store surfaces a caveat instead of comparing silently.
"""

from __future__ import annotations

from pathlib import Path

from micro_eval.models.environment import SameStartSnapshot
from micro_eval.models.run import RunRecord
from micro_eval.store.run_store import RunStore


def _record(run_id: str, created_at: str, digests: dict[str, str]) -> RunRecord:
    return RunRecord(
        id=run_id,
        project_name="proj",
        created_at=created_at,
        output_dir=".micro-eval/runs",
        same_start_snapshot=SameStartSnapshot(configuration_digests=digests),
    )


def test_drift_caveat_when_config_content_changes(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    store.write_run(_record("run-old", "2026-06-10T08:00:00Z", {"baseline": "AAA11111"}))
    current = _record("run-new", "2026-06-12T08:00:00Z", {"baseline": "BBB22222"})

    caveats = store.configuration_drift_caveats(current)

    assert len(caveats) == 1
    assert "baseline" in caveats[0]
    assert "run-old" in caveats[0]
    assert "not be comparable" in caveats[0]


def test_no_caveat_when_digest_unchanged(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    store.write_run(_record("run-old", "2026-06-10T08:00:00Z", {"baseline": "AAA11111"}))
    current = _record("run-new", "2026-06-12T08:00:00Z", {"baseline": "AAA11111"})

    assert store.configuration_drift_caveats(current) == []


def test_no_caveat_for_new_configuration_id(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    store.write_run(_record("run-old", "2026-06-10T08:00:00Z", {"baseline": "AAA11111"}))
    current = _record("run-new", "2026-06-12T08:00:00Z", {"candidate": "CCC33333"})

    assert store.configuration_drift_caveats(current) == []


def test_no_caveat_without_prior_runs(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    current = _record("run-first", "2026-06-12T08:00:00Z", {"baseline": "AAA11111"})

    assert store.configuration_drift_caveats(current) == []


def test_compares_against_most_recent_prior_only(tmp_path: Path) -> None:
    # Oldest prior matches the current digest, but the most recent prior differs.
    # The check must compare against the most recent prior with that id only, so a
    # caveat is produced and it names the most recent prior run.
    store = RunStore(tmp_path)
    store.write_run(_record("run-oldest", "2026-06-08T08:00:00Z", {"baseline": "AAA11111"}))
    store.write_run(_record("run-mid", "2026-06-10T08:00:00Z", {"baseline": "BBB22222"}))
    current = _record("run-new", "2026-06-12T08:00:00Z", {"baseline": "AAA11111"})

    caveats = store.configuration_drift_caveats(current)

    assert len(caveats) == 1
    assert "run-mid" in caveats[0]


def test_no_snapshot_returns_empty(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    record = RunRecord(
        id="r", project_name="proj", created_at="2026-06-12T08:00:00Z", output_dir=".micro-eval/runs"
    )
    assert store.configuration_drift_caveats(record) == []


# ---------------------------------------------------------------------------
# Per-dimension drift (GRO-1284)
# ---------------------------------------------------------------------------

_DIMS = {
    "harness": "h" * 64,
    "model": "m" * 64,
    "params": "p" * 64,
    "subject": "s" * 64,
    "environment": "e" * 64,
}


def _dim_record(
    run_id: str,
    created_at: str,
    columns: dict[str, dict[str, str]],
    whole: dict[str, str] | None = None,
) -> RunRecord:
    return RunRecord(
        id=run_id,
        project_name="proj",
        created_at=created_at,
        output_dir=".micro-eval/runs",
        same_start_snapshot=SameStartSnapshot(
            configuration_digests=whole or {cid: f"whole-{run_id}" for cid in columns},
            dimension_digests=columns,
        ),
    )


def test_dimension_drift_names_column_and_dimension(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    store.write_run(_dim_record("run-old", "2026-06-10T08:00:00Z", {"cand": dict(_DIMS)}))
    changed = {**_DIMS, "subject": "t" * 64}
    current = _dim_record("run-new", "2026-06-12T08:00:00Z", {"cand": changed})

    caveats = store.configuration_drift_caveats(current)

    assert len(caveats) == 1
    assert "'cand'" in caveats[0]
    assert "dimension subject (ssssssss→tttttttt)" in caveats[0]
    assert "run-old" in caveats[0]


def test_whole_configuration_change_without_dimension_change_is_not_drift(tmp_path: Path) -> None:
    # Repetitions and similar settings move the whole-config digest only.
    store = RunStore(tmp_path)
    store.write_run(
        _dim_record("run-old", "2026-06-10T08:00:00Z", {"cand": dict(_DIMS)}, {"cand": "A" * 8})
    )
    current = _dim_record(
        "run-new", "2026-06-12T08:00:00Z", {"cand": dict(_DIMS)}, {"cand": "B" * 8}
    )

    assert store.configuration_drift_caveats(current) == []


def test_several_changed_dimensions_reported_in_one_caveat(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    store.write_run(_dim_record("run-old", "2026-06-10T08:00:00Z", {"cand": dict(_DIMS)}))
    changed = {**_DIMS, "environment": "x" * 64, "harness": "y" * 64}
    current = _dim_record("run-new", "2026-06-12T08:00:00Z", {"cand": changed})

    caveats = store.configuration_drift_caveats(current)

    assert len(caveats) == 1
    assert caveats[0].index("harness") < caveats[0].index("environment")
    assert "dimensions harness" in caveats[0]


def test_old_prior_run_falls_back_to_whole_configuration_digest(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    store.write_run(_record("run-old", "2026-06-10T08:00:00Z", {"cand": "AAA11111"}))
    current = _dim_record(
        "run-new", "2026-06-12T08:00:00Z", {"cand": dict(_DIMS)}, {"cand": "BBB22222"}
    )

    caveats = store.configuration_drift_caveats(current)

    assert len(caveats) == 1
    assert "content changed since run run-old" in caveats[0]


def test_drift_caveat_carries_digests_only(tmp_path: Path) -> None:
    # Digests are the only per-dimension values stored in a snapshot, so a
    # caveat cannot echo a raw config value such as an env value.
    store = RunStore(tmp_path)
    store.write_run(_dim_record("run-old", "2026-06-10T08:00:00Z", {"cand": dict(_DIMS)}))
    current = _dim_record(
        "run-new", "2026-06-12T08:00:00Z", {"cand": {**_DIMS, "harness": "0" * 64}}
    )

    (caveat,) = store.configuration_drift_caveats(current)

    assert len(caveat) < 250
    assert "0" * 9 not in caveat
