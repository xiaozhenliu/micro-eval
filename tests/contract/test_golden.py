"""Contract golden fixture tests.

Covers:
- Pydantic round-trip for all golden JSON files
- Idempotency: re-generating goldens produces byte-identical output
- Security assertions: no secret strings, no absolute home paths
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from micro_eval.models.artifact import TraceRef
from micro_eval.models.decision import DecisionReport
from micro_eval.models.evaluation import EvaluationResult
from micro_eval.models.run import RunPlan, RunRecord

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
GOLDEN_DIR = REPO_ROOT / "tests" / "contract" / "golden"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _golden(name: str) -> Path:
    return GOLDEN_DIR / name


def _load(name: str) -> dict:  # type: ignore[type-arg]
    return json.loads(_golden(name).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Pydantic round-trip tests
# ---------------------------------------------------------------------------


def test_run_phase2_full_roundtrip() -> None:
    """Phase 2 RunRecord with all optional fields populated parses correctly."""
    data = _load("run-phase2-full.json")
    record = RunRecord.model_validate(data)

    assert record.id == "run-phase2-fixture"
    assert record.traces and record.traces[0].provider in {"process", "langfuse"}
    any_llm = any(e.evaluator_type == "llm_judge" for e in record.evaluations)
    assert any_llm, "expected at least one llm_judge evaluation"
    assert record.decision is not None
    assert record.decision.decision_report_id
    assert record.owner == "fixture-owner"
    assert record.server_context is not None
    assert record.server_context.job_id == "job-20260612T000000Z-12345678"
    assert record.failure_reason is None
    assert all(
        stats.denominator_policy for stats in record.decision.aggregation.per_configuration.values()
    )


def test_run_budget_stopped_roundtrip_and_decision() -> None:
    """GRO-1294: stop_reason and the typed budget survive a round trip; the pinned
    decision equals what the builder writes from the persisted record."""
    from micro_eval.decision.summary import build_decision
    from micro_eval.models.run import StopReason

    data = _load("run-budget-stopped.json")
    record = RunRecord.model_validate(data)
    assert record.status.value == "partial"
    assert record.stop_reason == StopReason.budget_exceeded
    assert record.evaluation_contract is not None
    assert record.evaluation_contract.budget_limit_usd == 1.0
    assert record.decision is not None and record.decision.verdict.value == "inconclusive"
    rebuilt = build_decision(record)
    assert rebuilt.caveats == record.decision.caveats
    assert "budget_exceeded: 3/6 cells not executed" in rebuilt.caveats
    assert RunRecord.model_validate(_load("run-minimal.json")).stop_reason is None


def test_run_minimal_roundtrip() -> None:
    """RunRecord with all optional fields null/empty parses correctly."""
    data = _load("run-minimal.json")
    record = RunRecord.model_validate(data)

    assert record.id == "run-minimal-fixture"
    assert record.same_start_snapshot is None
    assert record.replay_canonical is None
    assert record.decision is None
    assert record.traces == []
    assert record.evaluations == []


def test_decision_report_roundtrip() -> None:
    """Standalone DecisionReport parses correctly."""
    data = _load("decision-report.json")
    report = DecisionReport.model_validate(data)

    assert report.decision_report_id
    assert report.aggregation.per_configuration


def test_trace_ref_roundtrip() -> None:
    """Standalone TraceRef parses correctly."""
    data = _load("trace-ref.json")
    trace = TraceRef.model_validate(data)

    assert trace.trace_id == "cell-b1"
    assert trace.provider == "langfuse"
    assert trace.cost is not None


def test_evaluation_result_roundtrip() -> None:
    """Standalone EvaluationResult parses correctly."""
    data = _load("evaluation-result.json")
    result = EvaluationResult.model_validate(data)

    assert result.evaluator_type == "llm_judge"
    assert result.rubric_hash is not None


def test_run_plan_roundtrip() -> None:
    """RunPlan parses correctly."""
    data = _load("run-plan.json")
    plan = RunPlan.model_validate(data)

    assert plan.run_id == "run-plan-fixture"
    assert len(plan.cells) == 1


def test_run_legacy_v01x_compat() -> None:
    """Legacy v0.1.x format is accepted by RunRecord (backward compat)."""
    data = _load("run-legacy-v01x.json")
    record = RunRecord.model_validate(data)

    assert record.id == "run-legacy-v01"
    assert record.decision is not None
    assert record.decision.verdict.value == "regressed"
    baseline = record.decision.aggregation.per_configuration.get("baseline")
    assert baseline is not None
    assert baseline.pass_rate == 1.0


def test_run_p0_contract_roundtrip() -> None:
    """P0 contract fixture (used by release preflight) parses correctly."""
    data = _load("run-p0-contract.json")
    record = RunRecord.model_validate(data)

    assert record.id == "run-contract-fixture"
    assert record.same_start_snapshot is not None
    assert record.replay_canonical is not None
    assert record.results[0].cell_snapshot is not None
    assert record.results[0].snapshot_gate_result is not None


def test_subject_listing_roundtrip() -> None:
    """SubjectListing (GRO-1063) parses and keeps the R10/R30 shape."""
    from micro_eval.engine.subjects import SubjectEntry, SubjectListing, SubjectSkip

    listing = SubjectListing.model_validate(_load("subject-listing.json"))
    assert listing.schema_version == "1.0"
    assert [status.alias for status in listing.roots] == [
        "claude-user", "agents-user", "codex-user",
    ]
    assert listing.subjects[0] == SubjectEntry(
        id="claude-user:review-helper",
        alias="claude-user",
        relative_path="review-helper",
        name="review-helper",
        version="1.2",
        digest="b" * 64,
    )
    # Six fields per entry (R10), three per skip (R30), no extras anywhere.
    assert set(listing.subjects[0].model_dump()) == {
        "id", "alias", "relative_path", "name", "version", "digest",
    }
    assert listing.skipped == [
        SubjectSkip(alias="claude-user", relative_path="dbs-foo", reason="symlink")
    ]
    assert listing.skipped_truncated is False
    assert listing.truncated is False


# ---------------------------------------------------------------------------
# Decision algorithm equivalence (issue #1)
# ---------------------------------------------------------------------------


def _round_floats(value):  # type: ignore[no-untyped-def]
    if isinstance(value, float):
        return round(value, 12)
    if isinstance(value, dict):
        return {key: _round_floats(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_round_floats(item) for item in value]
    return value


def _normalize_decision(decision: dict) -> dict:  # type: ignore[type-arg]
    normalized = dict(decision)
    for field in ("decision_report_id", "timestamp", "created_at"):
        normalized.pop(field, None)
    return _round_floats(normalized)


def test_decision_equivalence_golden_matches_python_algorithm() -> None:
    """The pinned expected_decision must equal build_decision(run) output.

    Guards the equivalence golden against staleness: if build_decision changes
    without regenerating the fixture, this fails (and so does the idempotency
    test). Previously a vitest counterpart consumed this fixture to assert
    cross-language equivalence; that test was removed when recomputeDecision
    was deleted (issue #1) — the UI now delegates to Python build_decision
    via subprocess.
    """
    from micro_eval.decision.summary import build_decision

    data = _load("decision-equivalence.json")
    record = RunRecord.model_validate(data["run"])
    decision = build_decision(record)

    assert _normalize_decision(decision.model_dump(mode="json")) == data["expected_decision"]
    # Sanity: the fixture must actually exercise cost aggregation (the drift #1
    # was about), otherwise the contract would not protect that code path.
    baseline = data["expected_decision"]["aggregation"]["per_configuration"]["baseline"]
    assert baseline["total_cost"]["amount"] == 0.03
    assert baseline["total_cost"]["source"] == "langfuse"


# ---------------------------------------------------------------------------
# Idempotency test
# ---------------------------------------------------------------------------


def test_golden_generation_is_idempotent(tmp_path: Path) -> None:
    """Re-running generate-golden.py produces byte-identical output."""
    import importlib.util
    import shutil

    # Capture current golden contents
    original_files = {p.name: p.read_bytes() for p in GOLDEN_DIR.glob("*.json")}

    # Run the generator script in a subprocess to avoid module caching issues
    generate_script = REPO_ROOT / "scripts" / "generate-golden.py"
    result = subprocess.run(
        [sys.executable, str(generate_script)],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert result.returncode == 0, f"generate-golden.py failed:\n{result.stderr}"

    # Compare every golden file
    for name, original_bytes in original_files.items():
        regenerated = (GOLDEN_DIR / name).read_bytes()
        assert regenerated == original_bytes, (
            f"Golden file '{name}' changed after re-generation — "
            "the generator is not idempotent. Run scripts/generate-golden.py and commit."
        )

    # Ensure no new files were silently added
    new_files = {p.name for p in GOLDEN_DIR.glob("*.json")}
    assert new_files == set(original_files.keys()), (
        f"Generator produced unexpected new files: {new_files - set(original_files.keys())}"
    )


# ---------------------------------------------------------------------------
# Security assertions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("golden_file", list(GOLDEN_DIR.glob("*.json")))
def test_golden_no_secret_strings(golden_file: Path) -> None:
    """Golden files must not contain the MICRO_EVAL_SECRET placeholder."""
    content = golden_file.read_text(encoding="utf-8")
    assert "MICRO_EVAL_SECRET" not in content, (
        f"{golden_file.name} contains forbidden string 'MICRO_EVAL_SECRET'"
    )


@pytest.mark.parametrize("golden_file", list(GOLDEN_DIR.glob("*.json")))
def test_golden_no_home_paths(golden_file: Path) -> None:
    """Golden files must not contain absolute home directory paths."""
    content = golden_file.read_text(encoding="utf-8")
    # Check for common home path prefixes that could leak user identity
    for forbidden_prefix in ("/Users/", "/home/"):
        # Allow /tmp/ but not /Users/ or /home/
        assert forbidden_prefix not in content, (
            f"{golden_file.name} contains a home directory path starting with '{forbidden_prefix}'. "
            "Golden fixtures must not leak local filesystem paths."
        )


def test_component_goldens_roundtrip() -> None:
    """Component-field fixtures (GRO-1285) parse and keep their shape."""
    from micro_eval.harness.schema import HarnessCatalog
    from micro_eval.models.artifact import Manifest
    from micro_eval.models.dto_shapes import ProjectDraft

    catalog = HarnessCatalog.model_validate(_load("harness-catalog.json"))
    assert [entry.id for entry in catalog.harnesses] == ["claude-code", "codex-cli", "echo", "custom"]

    manifest = Manifest.model_validate(_load("manifest-components.json"))
    assert set(manifest.derived_argv) == {"claude", "echo"}
    assert manifest.derived_argv["claude"][0] == "claude"

    draft = ProjectDraft.model_validate(_load("project-draft-components.json"))
    assert draft.configuration_errors == []
    by_id = {configuration.id: configuration for configuration in draft.configurations}
    assert by_id["claude"].harness == "claude-code"
    assert by_id["claude"].params == {"max_turns": 5, "allowed_tools": ["WebSearch", "WebFetch"]}
    # The derived argv in the draft equals the argv recorded in the manifest.
    assert by_id["claude"].agent.command == manifest.derived_argv["claude"]
    assert by_id["wrapper"].harness == "custom"


def test_config_preview_goldens_keep_their_shape() -> None:
    """The preview result (GRO-1293) matches the zod schema's strict key sets."""
    ok = _load("config-preview-components.json")
    broken = _load("config-preview-errors.json")
    for payload in (ok, broken):
        assert set(payload) == {"schema_version", "valid", "errors", "warnings", "baseline_id", "columns"}
        for column in payload["columns"]:
            assert set(column) == {
                "id", "harness", "model", "params", "argv", "differing_dimensions", "environment",
            }
    assert ok["valid"] is True and ok["errors"] == []
    assert ok["baseline_id"] == "claude"
    assert {column["id"]: column["differing_dimensions"] for column in ok["columns"]} == {
        "claude": None,
        "echo": ["agent"],
        "wrapper": ["agent", "subject"],
    }
    assert broken["valid"] is False
    assert broken["errors"][0]["path"] == "configurations[0].params"


def test_config_preview_matrix_goldens_keep_their_shape() -> None:
    """A matrix draft (GRO-1286) previews with the same strict shape and matrix error paths."""
    ok = _load("config-preview-matrix.json")
    broken = _load("config-preview-matrix-errors.json")
    for payload in (ok, broken):
        assert set(payload) == {"schema_version", "valid", "errors", "warnings", "baseline_id", "columns"}
    assert ok["valid"] is True and ok["baseline_id"] == "default"
    assert {column["id"]: column["differing_dimensions"] for column in ok["columns"]} == {
        "default": None,
        "claude-sonnet-5-5": ["model"],
    }
    assert broken["valid"] is False
    assert broken["errors"][0]["path"] == "matrix.params[1]"


def test_environment_goldens_roundtrip() -> None:
    """Column-level environment fixtures (GRO-1292) parse and keep their shape."""
    from micro_eval.models.artifact import Manifest
    from micro_eval.models.dto_shapes import ProjectDraft
    from micro_eval.models.run import RunRecord

    manifest = Manifest.model_validate(_load("manifest-environments.json"))
    assert manifest.environments["open"]["hello"].network_policy.value == "full"
    # The column's own network_policy beats defaults.environment; the other
    # column inherits it.
    assert manifest.environments["closed"]["hello"].network_policy.value == "none"
    assert manifest.environments["closed"]["hello"].resource_limits == {"memory_mb": 2048, "cpu_cores": 2.0}

    draft = ProjectDraft.model_validate(_load("project-draft-environments.json"))
    by_id = {configuration.id: configuration for configuration in draft.configurations}
    assert by_id["open"].environment is not None
    assert by_id["open"].environment.network_policy == "full"
    assert by_id["closed"].environment.resource_limits.memory_mb == 2048

    run = RunRecord.model_validate(_load("run-environments.json"))
    assert {r.failure_mode for r in run.results} == {None, "setup_failed"}
    assert set(run.same_start_snapshot.environments) == {"a", "b"}
