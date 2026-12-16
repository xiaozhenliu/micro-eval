#!/usr/bin/env python3
"""Generate deterministic golden contract fixtures for cross-language schema testing.

All timestamps, IDs, and digests are fixed literals — no datetime.now(), no random,
no environment variable reads. This guarantees idempotent output.

Outputs written to tests/contract/golden/ (committed to the repository).
The canonical-run-p0.json fixture (also consumed by check-version-consistency.py)
is written to its original path ui/src/lib/fixtures/canonical-run-p0.json so that
the release preflight script continues to work without any path changes.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from micro_eval.cli.init import CANONICAL_EVAL_YAML, STARTER_TASK
from micro_eval.config.editor import build_project_draft
from micro_eval.decision.summary import build_decision
from micro_eval.engine.subjects import SubjectListing
from micro_eval.harness.schema import HarnessCatalog
from micro_eval.models.configuration import ConfigurationSpec
from micro_eval.models.dto_shapes import (
    ProjectDraft,
    QuickCompareLimits,
    QuickCompareResponse,
    RawConfig,
    SetRawResult,
)
from micro_eval.models.pairwise import BlindPairwiseView, PairwiseVoteRequest, PairwiseVoteResponse
from micro_eval.models.run import RunRecord
from micro_eval.models.task import TaskSpec
from micro_eval.server.models import JobDTO, WorkspaceMeta
from micro_eval.server.quick_compare import QuickCompareRequest

# Resolve repo root relative to this file.
REPO_ROOT = Path(__file__).resolve().parent.parent
GOLDEN_DIR = REPO_ROOT / "tests" / "contract" / "golden"
GOLDEN_DIR.mkdir(parents=True, exist_ok=True)


def _dimension_digests(**overrides: str) -> dict[str, str]:
    """Fixed per-dimension digests (64-char lowercase hex) for fixtures.

    A keyword replaces one dimension's input so two columns can differ in
    exactly the dimensions a fixture wants to exercise.
    """
    import hashlib

    base = {
        name: hashlib.sha256(f"golden-{name}".encode()).hexdigest()
        for name in ("harness", "model", "params", "subject", "environment")
    }
    for name, label in overrides.items():
        base[name] = hashlib.sha256(f"golden-{name}-{label}".encode()).hexdigest()
    return base


def _write(name: str, data: dict) -> None:  # type: ignore[type-arg]
    """Write a golden file with deterministic formatting."""
    path = GOLDEN_DIR / name
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"  wrote {path.relative_to(REPO_ROOT)}")


# ---------------------------------------------------------------------------
# RunRecord — Phase 2 full variant (all optional fields populated)
# ---------------------------------------------------------------------------

RUN_PHASE2_FULL: dict = {  # type: ignore[type-arg]
    "schema_version": "1.0",
    "id": "run-phase2-fixture",
    "project_name": "phase2-fixture",
    "status": "completed",
    "created_at": "2026-06-12T00:00:00+00:00",
    "completed_at": "2026-06-12T00:01:00+00:00",
    "failure_reason": None,
    "output_dir": ".micro-eval/runs",
    "config_hash": "config-hash-p2",
    "tasks": ["task-p2"],
    "configurations": ["baseline", "candidate"],
    "cells": ["cell-b1", "cell-b2", "cell-b3", "cell-c1", "cell-c2", "cell-c3"],
    "execution_order": ["cell-b1", "cell-b2", "cell-b3", "cell-c1", "cell-c2", "cell-c3"],
    "execution_seed": None,
    "results": [
        {
            "schema_version": "1.0",
            "cell_id": "cell-b1",
            "run_id": "run-phase2-fixture",
            "task_id": "task-p2",
            "configuration_id": "baseline",
            "configuration_name": "Baseline",
            "repetition": 1,
            "status": "pass",
            "score": 1.0,
            "pass_fail": "pass",
            "output_summary": "ok",
            "stdout_summary": "ok",
            "stderr_summary": "",
            "exit_code": 0,
            "latency_s": 0.1,
            "failure_mode": None,
            "artifact_refs": ["cell-b1::stdout::abc111"],
            "evidence_refs": ["cell-b1::evidence::process"],
            "evaluation_refs": ["cell-b1::validator::abc111", "cell-b1::llm-judge::abc111"],
            "trace_refs": ["process:cell-b1"],
            "cell_snapshot": {
                "schema_version": "1.0",
                "workspace_path": "/tmp/ws/b1",
                "git_commit": None,
                "dirty": None,
                "setup_exit_code": None,
                "timestamp": "2026-06-12T00:00:00+00:00",
                "cleanup_status": "cleaned",
                "cleanup_error": None,
            },
            "snapshot_gate_result": {
                "schema_version": "1.0",
                "status": "pass",
                "mismatch_fields": [],
                "gate_version": "1.0",
                "caveats": [],
            },
        },
        {
            "schema_version": "1.0",
            "cell_id": "cell-c1",
            "run_id": "run-phase2-fixture",
            "task_id": "task-p2",
            "configuration_id": "candidate",
            "configuration_name": "Candidate",
            "repetition": 1,
            "status": "fail",
            "score": 0.0,
            "pass_fail": "fail",
            "output_summary": "missing expected",
            "stdout_summary": "actual",
            "stderr_summary": "",
            "exit_code": 0,
            "latency_s": 0.2,
            "failure_mode": None,
            "artifact_refs": ["cell-c1::stdout::abc121"],
            "evidence_refs": ["cell-c1::evidence::process"],
            "evaluation_refs": ["cell-c1::validator::abc121", "cell-c1::llm-judge::abc121"],
            "trace_refs": ["process:cell-c1"],
            "cell_snapshot": {
                "schema_version": "1.0",
                "workspace_path": "/tmp/ws/c1",
                "git_commit": None,
                "dirty": None,
                "setup_exit_code": None,
                "timestamp": "2026-06-12T00:00:00+00:00",
                "cleanup_status": "cleaned",
                "cleanup_error": None,
            },
            "snapshot_gate_result": {
                "schema_version": "1.0",
                "status": "pass",
                "mismatch_fields": [],
                "gate_version": "1.0",
                "caveats": [],
            },
        },
    ],
    "migration_warnings": [],
    "same_start_snapshot": {
        "schema_version": "1.0",
        "workspace_type": "blank",
        "git_commit": None,
        "dirty": None,
        "config_hash": "config-hash-p2",
        "configuration_digests": {"baseline": "digest-b", "candidate": "digest-c"},
        "task_revisions": {"task-p2": "revision-p2"},
        "python_version": "3.11.0",
        "setup_commands_digest": None,
        "guardrails_digest": "guardrails-p2",
        "sandbox_resource_limits": None,
        "workspace_map": None,
        "timestamp": "2026-06-12T00:00:00+00:00",
        "caveats": [],
    },
    "replay_canonical": {
        "schema_version": "1.0",
        "tool_version": "0.2.0",
        "config_hash": "config-hash-p2",
        "task_ids": ["task-p2"],
        "task_revisions": {"task-p2": "revision-p2"},
        "configuration_ids": ["baseline", "candidate"],
        "configuration_digests": {"baseline": "digest-b", "candidate": "digest-c"},
        "workspace_type": "blank",
        "git_commit": None,
        "workspace_map": None,
        "workspace_fingerprint": "workspace-fp-p2",
        "setup_commands_digest": None,
        "guardrails_digest": "guardrails-p2",
        "max_concurrency": 2,
        "digest": "replay-digest-p2",
    },
    "artifacts": [
        {
            "schema_version": "1.0",
            "artifact_id": "cell-b1::stdout::abc111",
            "kind": "stdout",
            "path": "cells/cell-b1/stdout.txt",
            "sha256": "abc111",
            "size_bytes": 3,
            "media_type": "text/plain",
            "redacted": True,
            "warning": None,
        },
        {
            "schema_version": "1.0",
            "artifact_id": "cell-c1::stdout::abc121",
            "kind": "stdout",
            "path": "cells/cell-c1/stdout.txt",
            "sha256": "abc121",
            "size_bytes": 6,
            "media_type": "text/plain",
            "redacted": True,
            "warning": None,
        },
    ],
    "evidence": [
        {
            "schema_version": "1.0",
            "evidence_id": "cell-b1::evidence::process",
            "kind": "process",
            "summary": "status=pass exit_code=0",
            "source_kind": "artifact_ref",
            "source_ref": "cell-b1::stdout::abc111",
            "cell_id": "cell-b1",
            "status": "passed",
            "severity": "info",
            "artifact_refs": ["cell-b1::stdout::abc111"],
            "metadata": {},
        },
        {
            "schema_version": "1.0",
            "evidence_id": "cell-b1::evidence::judge",
            "kind": "judge_rationale",
            "summary": "Judge: looks good",
            "source_kind": "evaluation_ref",
            "source_ref": "cell-b1::llm-judge::abc111",
            "cell_id": "cell-b1",
            "status": "passed",
            "severity": "info",
            "artifact_refs": [],
            "metadata": {},
        },
        {
            "schema_version": "1.0",
            "evidence_id": "cell-c1::evidence::process",
            "kind": "process",
            "summary": "status=fail exit_code=0",
            "source_kind": "artifact_ref",
            "source_ref": "cell-c1::stdout::abc121",
            "cell_id": "cell-c1",
            "status": "failed",
            "severity": "error",
            "artifact_refs": ["cell-c1::stdout::abc121"],
            "metadata": {},
        },
        {
            "schema_version": "1.0",
            "evidence_id": "cell-c1::evidence::judge",
            "kind": "judge_rationale",
            "summary": "Judge: does not meet criteria",
            "source_kind": "evaluation_ref",
            "source_ref": "cell-c1::llm-judge::abc121",
            "cell_id": "cell-c1",
            "status": "failed",
            "severity": "warning",
            "artifact_refs": [],
            "metadata": {},
        },
    ],
    "traces": [
        {
            "schema_version": "1.0",
            "trace_id": "cell-b1",
            "provider": "process",
            "external_url": None,
            "cost": {
                "schema_version": "1.0",
                "amount": None,
                "currency": "USD",
                "source": "unavailable",
            },
            "summary": {"latency_ms": 100},
        },
        {
            "schema_version": "1.0",
            "trace_id": "cell-c1",
            "provider": "process",
            "external_url": None,
            "cost": {
                "schema_version": "1.0",
                "amount": None,
                "currency": "USD",
                "source": "unavailable",
            },
            "summary": {"latency_ms": 200},
        },
    ],
    "evaluations": [
        {
            "schema_version": "1.0",
            "evaluation_id": "cell-b1::validator::abc111",
            "cell_id": "cell-b1",
            "evaluator_type": "validator",
            "evaluator": "micro-eval-deterministic-validator",
            "pass_fail": "pass",
            "score": 1.0,
            "scores": {},
            "evaluator_meta": None,
            "rubric_hash": None,
            "comment": "ok",
            "evidence_refs": ["cell-b1::evidence::process"],
            "created_at": "20260612T000000Z",
        },
        {
            "schema_version": "1.0",
            "evaluation_id": "cell-b1::llm-judge::abc111",
            "cell_id": "cell-b1",
            "evaluator_type": "llm_judge",
            "evaluator": "fake-judge",
            "pass_fail": "pass",
            "score": 1.0,
            "scores": {"overall": 1.0},
            "evaluator_meta": None,
            "rubric_hash": "rubric-hash",
            "comment": "looks good",
            "evidence_refs": ["cell-b1::evidence::judge"],
            "created_at": "20260612T000000Z",
        },
        {
            "schema_version": "1.0",
            "evaluation_id": "cell-c1::validator::abc121",
            "cell_id": "cell-c1",
            "evaluator_type": "validator",
            "evaluator": "micro-eval-deterministic-validator",
            "pass_fail": "fail",
            "score": 0.0,
            "scores": {},
            "evaluator_meta": None,
            "rubric_hash": None,
            "comment": "missing expected",
            "evidence_refs": ["cell-c1::evidence::process"],
            "created_at": "20260612T000000Z",
        },
        {
            "schema_version": "1.0",
            "evaluation_id": "cell-c1::llm-judge::abc121",
            "cell_id": "cell-c1",
            "evaluator_type": "llm_judge",
            "evaluator": "fake-judge",
            "pass_fail": "pass",
            "score": 0.9,
            "scores": {"overall": 0.9},
            "evaluator_meta": None,
            "rubric_hash": "rubric-hash",
            "comment": "mostly good",
            "evidence_refs": ["cell-c1::evidence::judge"],
            "created_at": "20260612T000000Z",
        },
    ],
    "decision": {
        "schema_version": "1.0",
        "decision_report_id": "run-phase2-fixture::decision::20260612T000000Z",
        "verdict": "regressed",
        "confidence": "medium",
        "evaluation_refs": ["cell-b1::validator::abc111", "cell-c1::validator::abc121"],
        "evidence_refs": ["cell-b1::evidence::process", "cell-c1::evidence::process"],
        "caveats": [],
        "aggregation": {
            "schema_version": "1.0",
            "per_configuration": {
                "baseline": {
                    "schema_version": "1.0",
                    "n_cells": 3,
                    "n_successful": 3,
                    "pass_rate": 1.0,
                    "pass_at_k": {"1": 1.0, "2": 1.0, "3": 1.0},
                    "pass_hat_k": {"1": 1.0, "2": 1.0, "3": 1.0},
                    "mean_latency_ms": 110.0,
                    "median_latency_ms": 110.0,
                    "total_cost": {
                        "schema_version": "1.0",
                        "amount": None,
                        "currency": "USD",
                        "source": "unavailable",
                    },
                    "denominator_policy": "exclude_failed",
                    "caveats": [],
                },
                "candidate": {
                    "schema_version": "1.0",
                    "n_cells": 3,
                    "n_successful": 3,
                    "pass_rate": 0.0,
                    "pass_at_k": {"1": 0.0, "2": 0.0, "3": 0.0},
                    "pass_hat_k": {"1": 0.0, "2": 0.0, "3": 0.0},
                    "mean_latency_ms": 210.0,
                    "median_latency_ms": 210.0,
                    "total_cost": {
                        "schema_version": "1.0",
                        "amount": None,
                        "currency": "USD",
                        "source": "unavailable",
                    },
                    "denominator_policy": "exclude_failed",
                    "caveats": [],
                },
            },
        },
        "timestamp": "20260612T000000Z",
        "recommended_action": "investigate candidate regression",
        "created_at": "20260612T000000Z",
    },
    "denominator_policy": "exclude_failed",
    "owner": "fixture-owner",
    "server_context": {
        "schema_version": "1.0",
        "workspace_id": "ws-20260612T000000Z-12345678",
        "owner": "fixture-owner",
        "template_id": "phase2-template",
        "template_version": "1.0.0",
        "job_id": "job-20260612T000000Z-12345678",
        "server_name": "fixture-server",
    },
}

# ---------------------------------------------------------------------------
# RunRecord — minimal variant (all optional fields null/empty)
# ---------------------------------------------------------------------------

RUN_MINIMAL: dict = {  # type: ignore[type-arg]
    "schema_version": "1.0",
    "id": "run-minimal-fixture",
    "project_name": "minimal-fixture",
    "status": "planned",
    "created_at": "2026-06-12T00:00:00+00:00",
    "completed_at": None,
    "failure_reason": None,
    "output_dir": ".micro-eval/runs",
    "config_hash": "",
    "tasks": [],
    "configurations": [],
    "cells": [],
    "execution_order": [],
    "execution_seed": None,
    "results": [],
    "migration_warnings": [],
    "same_start_snapshot": None,
    "replay_canonical": None,
    "artifacts": [],
    "evidence": [],
    "traces": [],
    "evaluations": [],
    "decision": None,
    "denominator_policy": "include_failed",
}

# ---------------------------------------------------------------------------
# DecisionReport — standalone
# ---------------------------------------------------------------------------

DECISION_REPORT: dict = {  # type: ignore[type-arg]
    "schema_version": "1.0",
    "decision_report_id": "run-phase2-fixture::decision::20260612T000000Z",
    "verdict": "regressed",
    "confidence": "medium",
    "evaluation_refs": ["cell-b1::validator::abc111", "cell-c1::validator::abc121"],
    "evidence_refs": ["cell-b1::evidence::process", "cell-c1::evidence::process"],
    "caveats": [],
    "aggregation": {
        "schema_version": "1.0",
        "per_configuration": {
            "baseline": {
                "schema_version": "1.0",
                "n_cells": 3,
                "n_successful": 3,
                "pass_rate": 1.0,
                "pass_at_k": {"1": 1.0, "2": 1.0, "3": 1.0},
                "pass_hat_k": {"1": 1.0, "2": 1.0, "3": 1.0},
                "mean_latency_ms": 110.0,
                "median_latency_ms": 110.0,
                "total_cost": {
                    "schema_version": "1.0",
                    "amount": None,
                    "currency": "USD",
                    "source": "unavailable",
                },
                "denominator_policy": "include_failed",
                "caveats": [],
            },
            "candidate": {
                "schema_version": "1.0",
                "n_cells": 3,
                "n_successful": 3,
                "pass_rate": 0.0,
                "pass_at_k": {"1": 0.0, "2": 0.0, "3": 0.0},
                "pass_hat_k": {"1": 0.0, "2": 0.0, "3": 0.0},
                "mean_latency_ms": 210.0,
                "median_latency_ms": 210.0,
                "total_cost": {
                    "schema_version": "1.0",
                    "amount": None,
                    "currency": "USD",
                    "source": "unavailable",
                },
                "denominator_policy": "include_failed",
                "caveats": [],
            },
        },
    },
    "timestamp": "20260612T000000Z",
    "recommended_action": "investigate candidate regression",
    "created_at": "20260612T000000Z",
    "comparability": {
        "schema_version": "1.0",
        "status": "comparable",
        "differing_dimensions": ["subject"],
        "tested_dimensions": None,
    },
}

# ---------------------------------------------------------------------------
# TraceRef — standalone
# ---------------------------------------------------------------------------

TRACE_REF: dict = {  # type: ignore[type-arg]
    "schema_version": "1.0",
    "trace_id": "cell-b1",
    "provider": "langfuse",
    "external_url": "https://cloud.langfuse.com/trace/abc111",
    "cost": {
        "schema_version": "1.0",
        "amount": 0.001,
        "currency": "USD",
        "source": "langfuse",
    },
    "summary": {"latency_ms": 100, "tokens": 512},
}

# ---------------------------------------------------------------------------
# EvaluationResult — standalone
# ---------------------------------------------------------------------------

EVALUATION_RESULT: dict = {  # type: ignore[type-arg]
    "schema_version": "1.0",
    "evaluation_id": "cell-b1::llm-judge::abc111",
    "cell_id": "cell-b1",
    "evaluator_type": "llm_judge",
    "evaluator": "fake-judge",
    "pass_fail": "pass",
    "score": 0.95,
    "scores": {"overall": 0.95, "correctness": 1.0},
    "evaluator_meta": {"model": "gpt-4o-mini", "temperature": 0.0},
    "rubric_hash": "rubric-hash-abc",
    "comment": "Meets all criteria",
    "evidence_refs": ["cell-b1::evidence::judge"],
    "created_at": "20260612T000000Z",
}

# One blind pairwise vote produces two human evaluations (R1/R27): this is the
# left-cell record of a vote where the left column won. evaluator_meta carries
# the nested pairwise_vote object — the relaxed one-level-nested scalar dict.
EVALUATION_RESULT_PAIRWISE: dict = {  # type: ignore[type-arg]
    "schema_version": "1.0",
    "evaluation_id": "cell-b1::human::pairwisefff",
    "cell_id": "cell-b1",
    "evaluator_type": "human",
    "evaluator": "fixture-member",
    "pass_fail": "pass",
    "score": 1.0,
    "scores": {},
    "evaluator_meta": {
        "pairwise_vote": {
            "schema_version": "1.0",
            "pair_id": "pair-0123456789abcdef",
            "winner_configuration_id": "baseline",
            "same": False,
            "left_configuration_id": "baseline",
            "right_configuration_id": "candidate",
            "winner_slot": "left",
            "slot": "left",
        }
    },
    "rubric_hash": None,
    "comment": "left output looked better",
    "evidence_refs": ["cell-b1::evidence::human-pairwisefff"],
    "created_at": "20260612T000000Z",
}

# A human review result with failure tags (I9.2 item 6). Untagged results omit
# the key entirely, which is why the other fixtures did not change.
EVALUATION_RESULT_FAILURE_TAGS: dict = {  # type: ignore[type-arg]
    "schema_version": "1.0",
    "evaluation_id": "cell-b1::human::tagsggg",
    "cell_id": "cell-b1",
    "evaluator_type": "human",
    "evaluator": "fixture-member",
    "pass_fail": "fail",
    "score": 0.0,
    "scores": {},
    "evaluator_meta": None,
    "rubric_hash": None,
    "comment": "wrong output format",
    "evidence_refs": ["cell-b1::evidence::human-tagsggg"],
    "failure_tags": ["wrong-format", "missing_section"],
    "created_at": "20260612T000000Z",
}

# ---------------------------------------------------------------------------
# RunPlan — standalone
# ---------------------------------------------------------------------------

RUN_PLAN: dict = {  # type: ignore[type-arg]
    "schema_version": "1.0",
    "run_id": "run-plan-fixture",
    "project_name": "plan-fixture",
    "created_at": "2026-06-12T00:00:00+00:00",
    "output_dir": ".micro-eval/runs/run-plan-fixture",
    "guardrails": {
        "schema_version": "1.0",
        "max_output_bytes": 1048576,
        "max_stderr_bytes": 65536,
        "allow_network": False,
    },
    "trace": {
        "schema_version": "1.0",
        "enabled": False,
        "provider": "process",
    },
    "judge": {
        "schema_version": "1.0",
        "enabled": False,
        "model": "",
        "temperature": 0.0,
        "pass_threshold": 0.5,
        "provider": "deepeval",
        "required_secrets": [],
    },
    "cells": [
        {
            "schema_version": "1.0",
            "cell_id": "cell-plan-1",
            "task": {
                "schema_version": "1.0",
                "id": "task-plan-1",
                "name": "Hello World Task",
                "description": "Smoke-test task for RunPlan golden fixture",
                "input_payload": "Write hello world",
                "expected_output": "hello world",
                "workspace": {
                    "schema_version": "1.0",
                    "type": "blank",
                    "path": None,
                    "ref": None,
                    "files": [],
                    "setup": [],
                },
                "expectations": [],
                "rubric": None,
                "business_impact_tier": 3,
                "tags": [],
                "revision_id": "rev-plan-1",
            },
            "configuration": {
                "schema_version": "1.0",
                "id": "baseline",
                "name": "Baseline",
                "agent": {
                    "schema_version": "1.0",
                    "name": "test-agent",
                    "command": ["echo", "hello world"],
                    "input_mode": "stdin",
                    "output_mode": "stdout",
                    "timeout_s": 30.0,
                    "env": {},
                    "required_secrets": [],
                },
                "repetitions": 1,
                "role": None,
                "skills_profile": {},
                "parameters": {},
            },
            "repetition": 1,
        },
    ],
    "config_hash": "config-hash-plan",
    "migration_warnings": [],
    "same_start_snapshot": None,
    "replay_canonical": None,
    "denominator_policy": "include_failed",
}

# ---------------------------------------------------------------------------
# RunRecord — subject mount variant (GRO-1062): non-empty snapshot subjects,
# a mounted CellResult, and one kind=subject_mount evidence item.
# ---------------------------------------------------------------------------

SUBJECT_DIGEST_FIXTURE = (
    "a5510b943dbd3e5e9f9c066d108e2c21d0e99ebbb42ebf72630f32ee4478672d"
)

RUN_WITH_SUBJECT: dict = {  # type: ignore[type-arg]
    "schema_version": "1.0",
    "id": "run-subject-fixture",
    "project_name": "subject-fixture",
    "status": "completed",
    "created_at": "2026-09-29T00:00:00+00:00",
    "completed_at": "2026-09-29T00:01:00+00:00",
    "failure_reason": None,
    "output_dir": ".micro-eval/runs",
    "config_hash": "config-hash-subject",
    "tasks": ["task-subject"],
    "configurations": ["a", "b"],
    "cells": ["cell-a1", "cell-b1"],
    "execution_order": ["cell-a1", "cell-b1"],
    "execution_seed": None,
    "results": [
        {
            "schema_version": "1.0",
            "cell_id": "cell-a1",
            "run_id": "run-subject-fixture",
            "task_id": "task-subject",
            "configuration_id": "a",
            "configuration_name": "With skill",
            "repetition": 1,
            "status": "pass",
            "score": 1.0,
            "pass_fail": "pass",
            "output_summary": "MOUNTED: .claude/skills/marker-skill/SKILL.md",
            "stdout_summary": "MARKER: gro-1062-marker-a",
            "stderr_summary": "",
            "exit_code": 0,
            "latency_s": 0.1,
            "failure_mode": None,
            "artifact_refs": ["cell-a1::stdout::sub111"],
            "evidence_refs": ["cell-a1::evidence::process", "cell-a1::evidence::subject-mount"],
            "evaluation_refs": ["cell-a1::validator::sub111"],
            "trace_refs": [],
            "cell_snapshot": {
                "schema_version": "1.0",
                "workspace_path": "/tmp/ws/a1",
                "git_commit": None,
                "dirty": None,
                "setup_exit_code": None,
                "timestamp": "2026-09-29T00:00:00+00:00",
                "cleanup_status": "cleaned",
                "cleanup_error": None,
            },
            "snapshot_gate_result": {
                "schema_version": "1.0",
                "status": "pass",
                "mismatch_fields": [],
                "gate_version": "1.0",
                "caveats": [],
            },
            "subject_mount": {
                "schema_version": "1.0",
                "kind": "skill",
                "root_alias": "project",
                "relative_path": "skills/marker-skill",
                "name": "marker-skill",
                "version": "1.0",
                "digest": SUBJECT_DIGEST_FIXTURE,
                "file_count": 2,
                "total_bytes": 125,
                "mount_path": ".claude/skills/marker-skill",
            },
        },
        {
            "schema_version": "1.0",
            "cell_id": "cell-b1",
            "run_id": "run-subject-fixture",
            "task_id": "task-subject",
            "configuration_id": "b",
            "configuration_name": "No subject",
            "repetition": 1,
            "status": "pass",
            "score": 1.0,
            "pass_fail": "pass",
            "output_summary": "MOUNTED: none",
            "stdout_summary": "MOUNTED: none",
            "stderr_summary": "",
            "exit_code": 0,
            "latency_s": 0.1,
            "failure_mode": None,
            "artifact_refs": ["cell-b1::stdout::sub121"],
            "evidence_refs": ["cell-b1::evidence::process"],
            "evaluation_refs": ["cell-b1::validator::sub121"],
            "trace_refs": [],
            "cell_snapshot": {
                "schema_version": "1.0",
                "workspace_path": "/tmp/ws/b1",
                "git_commit": None,
                "dirty": None,
                "setup_exit_code": None,
                "timestamp": "2026-09-29T00:00:00+00:00",
                "cleanup_status": "cleaned",
                "cleanup_error": None,
            },
            "snapshot_gate_result": {
                "schema_version": "1.0",
                "status": "pass",
                "mismatch_fields": [],
                "gate_version": "1.0",
                "caveats": [],
            },
            "subject_mount": None,
        },
    ],
    "migration_warnings": [],
    "same_start_snapshot": {
        "schema_version": "1.0",
        "workspace_type": "blank",
        "git_commit": None,
        "dirty": None,
        "config_hash": "config-hash-subject",
        "configuration_digests": {"a": "digest-a", "b": "digest-b"},
        "task_revisions": {"task-subject": "revision-subject"},
        "python_version": "3.11.0",
        "setup_commands_digest": None,
        "guardrails_digest": "guardrails-subject",
        "sandbox_resource_limits": None,
        "workspace_map": None,
        "timestamp": "2026-09-29T00:00:00+00:00",
        "subjects": {
            "a": {
                "schema_version": "1.0",
                "kind": "skill",
                "root_alias": "project",
                "relative_path": "skills/marker-skill",
                "name": "marker-skill",
                "version": "1.0",
                "digest": SUBJECT_DIGEST_FIXTURE,
                "file_count": 2,
                "total_bytes": 125,
            },
            "b": None,
        },
        "dimension_digests": {
            "a": _dimension_digests(subject="with-skill"),
            "b": _dimension_digests(subject="none"),
        },
        "caveats": [],
    },
    "replay_canonical": None,
    "artifacts": [
        {
            "schema_version": "1.0",
            "artifact_id": "cell-a1::stdout::sub111",
            "kind": "stdout",
            "path": "cells/cell-a1/stdout.txt",
            "sha256": "sub111",
            "size_bytes": 6,
            "media_type": "text/plain",
            "redacted": True,
            "warning": None,
        },
        {
            "schema_version": "1.0",
            "artifact_id": "cell-b1::stdout::sub121",
            "kind": "stdout",
            "path": "cells/cell-b1/stdout.txt",
            "sha256": "sub121",
            "size_bytes": 6,
            "media_type": "text/plain",
            "redacted": True,
            "warning": None,
        },
    ],
    "evidence": [
        {
            "schema_version": "1.0",
            "evidence_id": "cell-a1::evidence::process",
            "kind": "process",
            "summary": "status=pass exit_code=0",
            "source_kind": "artifact_ref",
            "source_ref": "cell-a1::stdout::sub111",
            "cell_id": "cell-a1",
            "status": "passed",
            "severity": "info",
            "artifact_refs": ["cell-a1::stdout::sub111"],
            "metadata": {},
        },
        {
            "schema_version": "1.0",
            "evidence_id": "cell-a1::evidence::subject-mount",
            "kind": "subject_mount",
            "summary": (
                "subject skill project:skills/marker-skill mounted at "
                ".claude/skills/marker-skill (2 files, 125 bytes, digest a5510b94)"
            ),
            "source_kind": None,
            "source_ref": None,
            "cell_id": "cell-a1",
            "status": "passed",
            "severity": "info",
            "artifact_refs": [],
            "metadata": {
                "kind": "skill",
                "root_alias": "project",
                "relative_path": "skills/marker-skill",
                "name": "marker-skill",
                "version": "1.0",
                "digest": SUBJECT_DIGEST_FIXTURE,
                "file_count": 2,
                "total_bytes": 125,
                "mount_path": ".claude/skills/marker-skill",
            },
        },
        {
            "schema_version": "1.0",
            "evidence_id": "cell-b1::evidence::process",
            "kind": "process",
            "summary": "status=pass exit_code=0",
            "source_kind": "artifact_ref",
            "source_ref": "cell-b1::stdout::sub121",
            "cell_id": "cell-b1",
            "status": "passed",
            "severity": "info",
            "artifact_refs": ["cell-b1::stdout::sub121"],
            "metadata": {},
        },
    ],
    "traces": [],
    "evaluations": [
        {
            "schema_version": "1.0",
            "evaluation_id": "cell-a1::validator::sub111",
            "cell_id": "cell-a1",
            "evaluator_type": "validator",
            "evaluator": "micro-eval-deterministic-validator",
            "pass_fail": "pass",
            "score": 1.0,
            "scores": {},
            "evaluator_meta": None,
            "rubric_hash": None,
            "comment": "ok",
            "evidence_refs": ["cell-a1::evidence::process"],
            "created_at": "20260929T000000Z",
        },
        {
            "schema_version": "1.0",
            "evaluation_id": "cell-b1::validator::sub121",
            "cell_id": "cell-b1",
            "evaluator_type": "validator",
            "evaluator": "micro-eval-deterministic-validator",
            "pass_fail": "pass",
            "score": 1.0,
            "scores": {},
            "evaluator_meta": None,
            "rubric_hash": None,
            "comment": "ok",
            "evidence_refs": ["cell-b1::evidence::process"],
            "created_at": "20260929T000000Z",
        },
    ],
    "decision": None,
    "denominator_policy": "include_failed",
}


def _write_environment_run_fixture() -> None:
    """Column-level environments (GRO-1292): two columns, one setup_failed cell."""
    import copy

    data = copy.deepcopy(RUN_WITH_SUBJECT)
    data["id"] = "run-environment-fixture"
    data["project_name"] = "environment-fixture"
    open_env = {
        "schema_version": "1.0",
        "isolation_level": "logical",
        "trust_level": "trusted",
        "network_policy": "full",
        "resource_limits": {},
    }
    closed_env = {
        "schema_version": "1.0",
        "isolation_level": "container",
        "trust_level": "untrusted",
        "network_policy": "none",
        "resource_limits": {"memory_mb": 2048, "cpu_cores": 2.0},
    }
    snapshot = data["same_start_snapshot"]
    snapshot["environments"] = {
        "a": {"task-subject": open_env},
        "b": {"task-subject": closed_env},
    }
    snapshot["subjects"] = {"a": None, "b": None}
    snapshot["dimension_digests"] = {
        "a": _dimension_digests(environment="open"),
        "b": _dimension_digests(environment="closed"),
    }
    failed = data["results"][1]
    failed["status"] = "error"
    failed["pass_fail"] = "fail"
    failed["score"] = 0.0
    failed["exit_code"] = None
    failed["failure_mode"] = "setup_failed"
    failed["output_summary"] = "setup command failed"
    data["results"][0]["subject_mount"] = None
    data["results"][0]["evidence_refs"] = ["cell-a1::evidence::process"]
    data["evidence"] = [e for e in data["evidence"] if e["kind"] != "subject_mount"]
    record = RunRecord.model_validate(data)
    _write("run-environments.json", record.model_dump(mode="json"))


def _write_subject_run_fixture() -> None:
    """Validate through the real model, then persist the full dump."""
    record = RunRecord.model_validate(RUN_WITH_SUBJECT)
    _write("run-subject-mount.json", record.model_dump(mode="json"))


# ---------------------------------------------------------------------------
# SubjectListing — GRO-1063: the read-only selectable-subject listing shared
# with the zod schema in ui/src/lib/subject-schema.ts (R10/R30).
# ---------------------------------------------------------------------------

SUBJECT_DIGEST_A = "b" * 64
SUBJECT_DIGEST_B = "c" * 64

SUBJECT_LISTING: dict = {  # type: ignore[type-arg]
    "schema_version": "1.0",
    "roots": [
        {"alias": "claude-user", "available": True, "subject_count": 1, "truncated": False},
        {"alias": "agents-user", "available": True, "subject_count": 1, "truncated": False},
        {"alias": "codex-user", "available": False, "subject_count": 0, "truncated": False},
    ],
    "subjects": [
        {
            "id": "claude-user:review-helper",
            "alias": "claude-user",
            "relative_path": "review-helper",
            "name": "review-helper",
            "version": "1.2",
            "digest": SUBJECT_DIGEST_A,
        },
        {
            "id": "agents-user:dbs-foo",
            "alias": "agents-user",
            "relative_path": "dbs-foo",
            "name": "dbs-foo",
            "version": None,
            "digest": SUBJECT_DIGEST_B,
        },
    ],
    "skipped": [
        {"alias": "claude-user", "relative_path": "dbs-foo", "reason": "symlink"},
    ],
    "skipped_truncated": False,
    "truncated": False,
}


def _write_subject_listing_fixture() -> None:
    """Validate through the real model, then persist the full dump."""
    from micro_eval.engine.subjects import SubjectListing

    listing = SubjectListing.model_validate(SUBJECT_LISTING)
    _write("subject-listing.json", listing.model_dump(mode="json"))


# ---------------------------------------------------------------------------
# Legacy v0.1.x variant — raw dict literal (old format, cannot be produced by
# current Pydantic models; kept as-is for backward-compat testing)
# ---------------------------------------------------------------------------

RUN_LEGACY_V01X: dict = {  # type: ignore[type-arg]
    "schema_version": "1.0",
    "id": "run-legacy-v01",
    "project_name": "legacy-project",
    "status": "completed",
    "created_at": "2026-05-01T00:00:00+00:00",
    "completed_at": "2026-05-01T00:01:00+00:00",
    "failure_reason": None,
    "output_dir": ".micro-eval/runs",
    "config_hash": "config-hash-legacy",
    "tasks": ["task-1"],
    "configurations": ["baseline", "candidate"],
    "cells": ["cell-1", "cell-2"],
    "results": [
        {
            "schema_version": "1.0",
            "cell_id": "cell-1",
            "run_id": "run-legacy-v01",
            "task_id": "task-1",
            "configuration_id": "baseline",
            "configuration_name": "Baseline",
            "repetition": 1,
            "status": "pass",
            "score": 1.0,
            "pass_fail": "pass",
            "output_summary": "ok",
            "stdout_summary": "ok",
            "stderr_summary": "",
            "exit_code": 0,
            "latency_s": 0.1,
            "failure_mode": None,
            "artifact_refs": [],
            "evidence_refs": [],
            "evaluation_refs": [],
            "trace_refs": [],
            "cell_snapshot": None,
            "snapshot_gate_result": None,
        },
        {
            "schema_version": "1.0",
            "cell_id": "cell-2",
            "run_id": "run-legacy-v01",
            "task_id": "task-1",
            "configuration_id": "candidate",
            "configuration_name": "Candidate",
            "repetition": 1,
            "status": "fail",
            "score": 0.0,
            "pass_fail": "fail",
            "output_summary": "fail",
            "stdout_summary": "wrong",
            "stderr_summary": "",
            "exit_code": 0,
            "latency_s": 0.2,
            "failure_mode": None,
            "artifact_refs": [],
            "evidence_refs": [],
            "evaluation_refs": [],
            "trace_refs": [],
            "cell_snapshot": None,
            "snapshot_gate_result": None,
        },
    ],
    "migration_warnings": [],
    "same_start_snapshot": None,
    "replay_canonical": None,
    "artifacts": [],
    "evidence": [],
    "traces": [],
    "evaluations": [],
    "decision": {
        "schema_version": "1.0",
        "decision_report_id": "",
        "verdict": "regressed",
        "confidence": "low",
        "evaluation_refs": [],
        "evidence_refs": [],
        "caveats": ["low sample size for baseline: repetitions < 3"],
        # Legacy aggregation format — no per_configuration wrapper, uses total/passed/failed
        "aggregation": {
            "schema_version": "1.0",
            "baseline": {
                "schema_version": "1.0",
                "total": 1,
                "passed": 1,
                "failed": 0,
                "pass_rate": 1.0,
                "mean_latency_ms": 100.0,
            },
            "candidate": {
                "schema_version": "1.0",
                "total": 1,
                "passed": 0,
                "failed": 1,
                "pass_rate": 0.0,
                "mean_latency_ms": 200.0,
            },
        },
        "recommended_action": "review evidence",
        "timestamp": "20260501T000000Z",
        "created_at": "20260501T000000Z",
    },
}


# ---------------------------------------------------------------------------
# Decision algorithm equivalence fixture (issue #1)
#
# The UI `recomputeDecision` (ui/src/lib/evaluation.ts) hand-mirrors the Python
# `build_decision` algorithm. The schema golden only protects shape, not
# algorithmic equivalence. This fixture pins one canonical input run together
# with the decision the *Python* algorithm produces for it, so the vitest
# contract can feed the same input to `recomputeDecision` and assert an
# identical (normalised) decision. Time-dependent fields are stripped and all
# floats are rounded so the comparison is deterministic across languages.
# ---------------------------------------------------------------------------

FLOAT_ROUND_DIGITS = 12


def _write_budget_stopped_fixture() -> None:
    """A run whose scheduling stopped on budget_usd (GRO-1294).

    Built through the real models and the real decision builder so the
    caveats are what the engine writes; the decision timestamps are pinned to
    keep generation idempotent.
    """
    cells = [f"cell-{index}" for index in range(1, 7)]
    results = [
        _equiv_result(cell_id=cell, configuration_id=configuration, configuration_name=configuration.title(), repetition=repetition, status="pass", pass_fail="pass", latency_s=0.1)
        for cell, configuration, repetition in (
            ("cell-1", "baseline", 1), ("cell-2", "candidate", 1), ("cell-3", "baseline", 2),
        )
    ]
    run = {
        **DECISION_EQUIVALENCE_RUN,
        "id": "run-budget-stopped",
        "status": "partial",
        "stop_reason": "budget_exceeded",
        "cells": cells,
        "execution_order": cells[:3],
        "results": results,
        "traces": [
            _equiv_trace("cell-1", 0.4, "agent_reported", "claude-code"),
            _equiv_trace("cell-2", 0.4, "agent_reported", "claude-code"),
            _equiv_trace("cell-3", 0.4, "agent_reported", "claude-code"),
        ],
        "configuration_roles": {"baseline": "baseline", "candidate": "candidate"},
        "evaluation_contract": {"decision_threshold": 0.1, "budget": {"budget_usd": 1.0}},
    }
    for result in run["results"]:
        result["run_id"] = "run-budget-stopped"
    for trace in run["traces"]:
        # Match the cells' ``process:<cell_id>`` trace refs.
        trace["provider"] = "process"
    record = RunRecord.model_validate(run)
    record.decision = build_decision(record)
    record.decision.decision_report_id = "run-budget-stopped::decision::20260930T000000"
    record.decision.timestamp = record.decision.created_at = "20260930T000000"
    _write("run-budget-stopped.json", _round_floats(record.model_dump(mode="json")))


def _round_floats(value):  # type: ignore[no-untyped-def]
    """Recursively round floats so cross-language float noise does not break equality."""
    if isinstance(value, float):
        return round(value, FLOAT_ROUND_DIGITS)
    if isinstance(value, dict):
        return {key: _round_floats(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_round_floats(item) for item in value]
    return value


def normalize_decision(decision: dict) -> dict:  # type: ignore[type-arg]
    """Strip time-dependent fields and round floats for equivalence comparison."""
    normalized = dict(decision)
    normalized.pop("decision_report_id", None)
    normalized.pop("timestamp", None)
    normalized.pop("created_at", None)
    return _round_floats(normalized)


def _equiv_result(
    *,
    cell_id: str,
    configuration_id: str,
    configuration_name: str,
    repetition: int,
    status: str,
    pass_fail: str | None,
    latency_s: float,
) -> dict:  # type: ignore[type-arg]
    """Build a minimal CellResult dict carrying evaluation/evidence refs."""
    return {
        "schema_version": "1.0",
        "cell_id": cell_id,
        "run_id": "run-decision-equivalence",
        "task_id": "task-eq",
        "configuration_id": configuration_id,
        "configuration_name": configuration_name,
        "repetition": repetition,
        "status": status,
        "score": 1.0 if pass_fail == "pass" else 0.0,
        "pass_fail": pass_fail,
        "output_summary": status,
        "stdout_summary": status,
        "stderr_summary": "",
        "exit_code": 0,
        "latency_s": latency_s,
        "failure_mode": None,
        "artifact_refs": [],
        "evidence_refs": [f"{cell_id}::evidence::process"],
        "evaluation_refs": [f"{cell_id}::validator::eq"],
        "trace_refs": [f"process:{cell_id}"],
        "cell_snapshot": None,
        "snapshot_gate_result": None,
    }


def _equiv_trace(
    cell_id: str, amount: float | None, source: str, reporter: str | None = None
) -> dict:  # type: ignore[type-arg]
    """Build a TraceRef dict matched to a cell by trace_id == cell_id."""
    cost = {"schema_version": "1.0", "amount": amount, "currency": "USD", "source": source}
    if reporter is not None:
        cost["reporter"] = reporter
    return {
        "schema_version": "1.0",
        "trace_id": cell_id,
        "provider": "langfuse",
        "external_url": None,
        "cost": cost,
        "summary": {},
    }


# Two configurations: `baseline` (3 successful cells, real trace costs, not
# low_sample) and `candidate` (1 fail + 1 error, low_sample, one null-cost
# trace) — exercises cost aggregation, denominator/pass_rate, pass@k/pass^k,
# low_sample caveats, and same-start caveat merging in a single input.
DECISION_EQUIVALENCE_RUN: dict = {  # type: ignore[type-arg]
    "schema_version": "1.0",
    "id": "run-decision-equivalence",
    "project_name": "decision-equivalence",
    "status": "completed",
    "created_at": "2026-06-14T00:00:00+00:00",
    "completed_at": "2026-06-14T00:01:00+00:00",
    "failure_reason": None,
    "output_dir": ".micro-eval/runs",
    "config_hash": "config-hash-eq",
    "tasks": ["task-eq"],
    "configurations": ["baseline", "candidate"],
    "cells": ["cell-b1", "cell-b2", "cell-b3", "cell-c1", "cell-c2"],
    "results": [
        _equiv_result(cell_id="cell-b1", configuration_id="baseline", configuration_name="Baseline", repetition=1, status="pass", pass_fail="pass", latency_s=0.1),
        _equiv_result(cell_id="cell-b2", configuration_id="baseline", configuration_name="Baseline", repetition=2, status="pass", pass_fail="pass", latency_s=0.2),
        _equiv_result(cell_id="cell-b3", configuration_id="baseline", configuration_name="Baseline", repetition=3, status="fail", pass_fail="fail", latency_s=0.3),
        _equiv_result(cell_id="cell-c1", configuration_id="candidate", configuration_name="Candidate", repetition=1, status="fail", pass_fail="fail", latency_s=0.15),
        _equiv_result(cell_id="cell-c2", configuration_id="candidate", configuration_name="Candidate", repetition=2, status="error", pass_fail=None, latency_s=0.0),
    ],
    "migration_warnings": [],
    "same_start_snapshot": {
        "schema_version": "1.0",
        "workspace_type": "blank",
        "git_commit": None,
        "dirty": None,
        "config_hash": "config-hash-eq",
        "configuration_digests": {"baseline": "digest-b", "candidate": "digest-c"},
        "task_revisions": {"task-eq": "revision-eq"},
        "python_version": "3.11.0",
        "setup_commands_digest": None,
        "guardrails_digest": "guardrails-eq",
        "sandbox_resource_limits": None,
        "workspace_map": None,
        "timestamp": "2026-06-14T00:00:00+00:00",
        "dimension_digests": {
            "baseline": _dimension_digests(subject="none"),
            "candidate": _dimension_digests(subject="skill"),
        },
        "caveats": ["example same-start caveat"],
    },
    "replay_canonical": None,
    "artifacts": [],
    "evidence": [],
    "traces": [
        _equiv_trace("cell-b1", 0.01, "langfuse"),
        _equiv_trace("cell-b2", 0.02, "langfuse"),
        _equiv_trace("cell-b3", None, "unavailable"),
        _equiv_trace("cell-c1", 0.05, "agent_reported", "claude-code"),
    ],
    "evaluations": [],
    "denominator_policy": "include_failed",
    "decision": None,
}


def _write_decision_equivalence_fixture() -> None:
    """Pin the Python decision output for the canonical equivalence input run."""
    record = RunRecord.model_validate(DECISION_EQUIVALENCE_RUN)
    decision = build_decision(record)
    expected = normalize_decision(decision.model_dump(mode="json"))
    # Store the canonical (model_dump) form of the run so the zod schema accepts
    # it verbatim, alongside the normalised Python decision.
    payload = {
        "run": _round_floats(record.model_dump(mode="json")),
        "expected_decision": expected,
    }
    _write("decision-equivalence.json", payload)


def _write_project_draft_fixture() -> None:
    """Produce project-draft.json via the real `config show` logic (GRO-550).

    Seeds a throwaway project directory with the exact init.py starter
    content (2 configurations + 1 task) and calls build_project_draft, the
    same function `micro-eval config show` calls, so the fixture exercises
    the real contract instead of a hand-written literal. The output never
    contains absolute paths (task paths are project-relative; revision_id is
    a content hash), so it stays byte-identical across machines and reruns.
    """
    with tempfile.TemporaryDirectory() as tmp:
        # Resolve like the CLI does (config_cmd.resolve_project_dir) so
        # build_project_draft's realpath containment checks compare like
        # for like — on macOS /tmp is itself a symlink (/var -> /private/var).
        project_dir = Path(tmp).resolve()
        (project_dir / "eval.yaml").write_text(CANONICAL_EVAL_YAML, encoding="utf-8")
        tasks_dir = project_dir / "tasks"
        tasks_dir.mkdir(parents=True, exist_ok=True)
        (tasks_dir / "hello.yaml").write_text(STARTER_TASK, encoding="utf-8")
        draft = build_project_draft(project_dir)
    _write("project-draft.json", draft)


COMPONENT_EVAL_YAML = """\
project_name: components-fixture
configurations:
  - id: claude
    harness: claude-code
    model: claude-sonnet-5-5
    params: {max_turns: 5, allowed_tools: [WebSearch, WebFetch]}
    agent: {timeout_s: 120}
  - id: echo
    harness: echo
  - id: wrapper
    name: wrapper
    harness: custom
    agent: {name: wrapper, command: [python, run-agent.py, "{subject_file}"]}
    subject: {kind: prompt, path: subjects/tone.md}
    mount:
      skill: {target_dir: .agent/skills}
      instructions: {target_file: AGENT.md}
      prompt: {}
tasks_dir: tasks
"""


ENVIRONMENT_EVAL_YAML = """\
project_name: environment-fixture
defaults:
  environment: {network_policy: none}
configurations:
  - id: open
    harness: echo
    environment: {network_policy: full}
  - id: closed
    harness: echo
    environment: {isolation_level: container, trust_level: untrusted, resource_limits: {memory_mb: 2048, cpu_cores: 2}}
tasks_dir: tasks
"""


def _write_environment_project_fixtures() -> None:
    """``config show`` and the plan manifest for a project with column environments."""
    from micro_eval.config.planner import build_workspace_plan
    from micro_eval.models.artifact import Manifest

    with tempfile.TemporaryDirectory() as tmp:
        project_dir = Path(tmp).resolve()
        (project_dir / "eval.yaml").write_text(ENVIRONMENT_EVAL_YAML, encoding="utf-8")
        tasks_dir = project_dir / "tasks"
        tasks_dir.mkdir(parents=True, exist_ok=True)
        (tasks_dir / "hello.yaml").write_text(STARTER_TASK, encoding="utf-8")
        draft = build_project_draft(project_dir)
        plan = build_workspace_plan(project_dir)
    _write("project-draft-environments.json", draft)
    manifest = Manifest(
        run_id="run-environments-fixture",
        derived_argv=plan.derived_argv,
        environments=plan.same_start_snapshot.environments,
    )
    _write("manifest-environments.json", manifest.model_dump(mode="json"))


def _write_component_fixtures() -> None:
    """Component-field fixtures (GRO-1285), produced by the real code paths.

    * project-draft-components.json: ``config show`` over a project with a
      claude-code, an echo and a custom column;
    * manifest-components.json: a Manifest whose ``derived_argv`` is the real
      plan-time argv of that project;
    * harness-catalog.json: the ``harness list --format json`` document;
    * config-preview-components.json / config-preview-errors.json: the
      ``config preview`` result (GRO-1293) for that project's document as a
      valid draft and with a broken column;
    * config-preview-matrix.json / config-preview-matrix-errors.json: the same
      result for a ``matrix:`` draft (GRO-1286), valid and with a duplicate id.
    """
    from micro_eval.cli.harness_cmd import catalog_payload
    from micro_eval.config.planner import build_workspace_plan
    from micro_eval.config.preview import preview_draft
    from micro_eval.models.artifact import Manifest

    with tempfile.TemporaryDirectory() as tmp:
        project_dir = Path(tmp).resolve()
        (project_dir / "eval.yaml").write_text(COMPONENT_EVAL_YAML, encoding="utf-8")
        # The custom column declares a prompt subject (GRO-1296).
        (project_dir / "subjects").mkdir()
        (project_dir / "subjects" / "tone.md").write_text("Answer briefly.\n", encoding="utf-8")
        tasks_dir = project_dir / "tasks"
        tasks_dir.mkdir(parents=True, exist_ok=True)
        (tasks_dir / "hello.yaml").write_text(STARTER_TASK, encoding="utf-8")
        draft = build_project_draft(project_dir)
        plan = build_workspace_plan(project_dir)
        document = yaml.safe_load(COMPONENT_EVAL_YAML)
        preview_ok = preview_draft(document, project_dir)
        broken = json.loads(json.dumps(document))
        broken["configurations"][0]["params"]["bogus"] = 1
        preview_errors = preview_draft(broken, project_dir)
        # A matrix draft (GRO-1286): expanded by the loader, valid and broken.
        matrix_document = {
            "project_name": "matrix-fixture",
            "matrix": {
                "harnesses": ["claude-code"],
                "models": [None, "claude-sonnet-5-5"],
                "params": [{"id": "turns5", "max_turns": 5}],
            },
            "tasks_dir": "tasks",
        }
        preview_matrix = preview_draft(matrix_document, project_dir)
        broken_matrix = json.loads(json.dumps(matrix_document))
        broken_matrix["matrix"]["params"] = [{"id": "a", "max_turns": 5}, {"id": "a"}]
        preview_matrix_errors = preview_draft(broken_matrix, project_dir)
    _write("config-preview-components.json", preview_ok)
    _write("config-preview-errors.json", preview_errors)
    _write("config-preview-matrix.json", preview_matrix)
    _write("config-preview-matrix-errors.json", preview_matrix_errors)
    _write("project-draft-components.json", draft)
    manifest = Manifest(run_id="run-components-fixture", derived_argv=plan.derived_argv)
    _write("manifest-components.json", manifest.model_dump(mode="json"))
    _write("harness-catalog.json", catalog_payload())


# Pydantic side of the zod parity check (GRO-289). Root models only: nested
# models (CellResult, DecisionReport, AgentSpec, ...) are covered through
# their parents' $defs, matching how the zod schemas are composed in
# ui/src/lib/schema.ts and ui/src/lib/project-schema.ts.
#
# GRO-1250: the dict-built payloads (ProjectDraft with its ConfigurationError /
# TaskEntry members, RawConfig, QuickCompareResponse, ...) use the describe-only
# shapes in micro_eval.models.dto_shapes.
MIRRORED_MODELS: tuple[type[BaseModel], ...] = (
    BlindPairwiseView,
    ConfigurationSpec,
    HarnessCatalog,
    JobDTO,
    PairwiseVoteRequest,
    PairwiseVoteResponse,
    ProjectDraft,
    QuickCompareLimits,
    QuickCompareRequest,
    QuickCompareResponse,
    RawConfig,
    RunRecord,
    SetRawResult,
    SubjectListing,
    TaskSpec,
    WorkspaceMeta,
)


def _strip_prose(node: Any, *, in_properties: bool = False) -> Any:
    """Drop ``title``/``description`` prose so docstring edits do not churn the snapshot."""
    if isinstance(node, dict):
        return {
            key: _strip_prose(value, in_properties=(key == "properties"))
            for key, value in node.items()
            if in_properties or key not in ("title", "description")
        }
    if isinstance(node, list):
        return [_strip_prose(item) for item in node]
    return node


def export_model_json_schemas() -> dict[str, Any]:
    """Return ``{ModelName: validation-mode JSON Schema}`` sorted by model name."""
    return {
        model.__name__: _strip_prose(model.model_json_schema(mode="validation"))
        for model in sorted(MIRRORED_MODELS, key=lambda m: m.__name__)
    }


def _write_pydantic_json_schemas() -> None:
    """Export Pydantic model_json_schema() output for the zod parity test (GRO-289)."""
    schema_dir = GOLDEN_DIR / "json-schema"
    schema_dir.mkdir(parents=True, exist_ok=True)
    path = schema_dir / "pydantic-models.json"
    path.write_text(json.dumps(export_model_json_schemas(), indent=2) + "\n", encoding="utf-8")
    print(f"  wrote {path.relative_to(REPO_ROOT)}")


def generate_all() -> None:
    """Write all golden fixtures."""
    print("Generating golden fixtures...")

    _write("run-phase2-full.json", RUN_PHASE2_FULL)
    _write("run-minimal.json", RUN_MINIMAL)
    _write("decision-report.json", DECISION_REPORT)
    _write("trace-ref.json", TRACE_REF)
    _write("evaluation-result.json", EVALUATION_RESULT)
    _write("evaluation-result-pairwise.json", EVALUATION_RESULT_PAIRWISE)
    _write("evaluation-result-failure-tags.json", EVALUATION_RESULT_FAILURE_TAGS)
    _write("run-plan.json", RUN_PLAN)
    _write("run-legacy-v01x.json", RUN_LEGACY_V01X)
    _write_decision_equivalence_fixture()
    _write_budget_stopped_fixture()
    _write_project_draft_fixture()
    _write_component_fixtures()
    _write_subject_run_fixture()
    _write_environment_run_fixture()
    _write_environment_project_fixtures()
    _write_subject_listing_fixture()
    _write_pydantic_json_schemas()

    # Write canonical-run-p0.json to its original path for check-version-consistency.py.
    # This is the P0 fixture that the release preflight script reads tool_version from.
    # Content is identical to canonical-run-p0.json produced by test_contract_fixture.py
    # assertions (id=run-contract-fixture, replay_canonical.tool_version must match VERSION).
    _write_p0_fixture()

    print("Done.")


def _write_p0_fixture() -> None:
    """Write canonical-run-p0.json to ui/src/lib/fixtures/ for release preflight."""
    # Read current VERSION to keep tool_version in sync.
    version_path = REPO_ROOT / "VERSION"
    tool_version = version_path.read_text(encoding="utf-8").strip()

    p0_data: dict = {  # type: ignore[type-arg]
        "schema_version": "1.0",
        "id": "run-contract-fixture",
        "project_name": "contract-fixture",
        "status": "completed",
        "created_at": "2026-06-02T00:00:00+00:00",
        "completed_at": "2026-06-02T00:00:01+00:00",
        "failure_reason": None,
        "output_dir": ".micro-eval/runs",
        "config_hash": "config-hash",
        "tasks": ["task-1"],
        "configurations": ["baseline", "candidate"],
        "cells": ["cell-1"],
        "results": [
            {
                "schema_version": "1.0",
                "cell_id": "cell-1",
                "run_id": "run-contract-fixture",
                "task_id": "task-1",
                "configuration_id": "baseline",
                "configuration_name": "Baseline",
                "repetition": 1,
                "status": "pass",
                "score": 1.0,
                "pass_fail": "pass",
                "output_summary": "ok",
                "stdout_summary": "ok",
                "stderr_summary": "",
                "exit_code": 0,
                "latency_s": 0.1,
                "failure_mode": None,
                "artifact_refs": ["cell-1::stdout::abc123"],
                "evidence_refs": ["cell-1::evidence::process"],
                "evaluation_refs": ["cell-1::validator::abc123"],
                "trace_refs": [],
                "cell_snapshot": {
                    "schema_version": "1.0",
                    "workspace_path": "/tmp/workspace",
                    "git_commit": None,
                    "dirty": None,
                    "setup_exit_code": None,
                    "timestamp": "2026-06-02T00:00:00+00:00",
                    "cleanup_status": "cleaned",
                    "cleanup_error": None,
                },
                "snapshot_gate_result": {
                    "schema_version": "1.0",
                    "status": "pass",
                    "mismatch_fields": [],
                    "gate_version": "1.0",
                    "caveats": [],
                },
            },
        ],
        "migration_warnings": [],
        "same_start_snapshot": {
            "schema_version": "1.0",
            "workspace_type": "blank",
            "git_commit": None,
            "dirty": None,
            "config_hash": "config-hash",
            "configuration_digests": {"baseline": "digest-a", "candidate": "digest-b"},
            "task_revisions": {"task-1": "revision-a"},
            "python_version": "3.11.0",
            "setup_commands_digest": None,
            "guardrails_digest": "guardrails-digest",
            "sandbox_resource_limits": None,
            "workspace_map": None,
            "timestamp": "2026-06-02T00:00:00+00:00",
            "caveats": [],
        },
        "replay_canonical": {
            "schema_version": "1.0",
            "tool_version": tool_version,
            "config_hash": "config-hash",
            "task_ids": ["task-1"],
            "task_revisions": {"task-1": "revision-a"},
            "configuration_ids": ["baseline", "candidate"],
            "configuration_digests": {"baseline": "digest-a", "candidate": "digest-b"},
            "workspace_type": "blank",
            "git_commit": None,
            "workspace_map": None,
            "workspace_fingerprint": "workspace-fingerprint",
            "setup_commands_digest": None,
            "guardrails_digest": "guardrails-digest",
            "max_concurrency": 2,
            "digest": "replay-digest",
        },
        "artifacts": [
            {
                "schema_version": "1.0",
                "artifact_id": "cell-1::stdout::abc123",
                "kind": "stdout",
                "path": "cells/cell-1/stdout.txt",
                "sha256": "abc123",
                "size_bytes": 2,
                "media_type": "text/plain",
                "redacted": True,
                "warning": None,
            },
        ],
        "evidence": [
            {
                "schema_version": "1.0",
                "evidence_id": "cell-1::evidence::process",
                "kind": "process",
                "summary": "status=pass exit_code=0",
                "source_kind": "artifact_ref",
                "source_ref": "cell-1::stdout::abc123",
                "cell_id": "cell-1",
                "status": "passed",
                "severity": "info",
                "artifact_refs": ["cell-1::stdout::abc123"],
                "metadata": {"exit_code": 0},
            },
        ],
        "traces": [],
        "evaluations": [
            {
                "schema_version": "1.0",
                "evaluation_id": "cell-1::validator::abc123",
                "cell_id": "cell-1",
                "evaluator_type": "validator",
                "evaluator": "micro-eval-deterministic-validator",
                "pass_fail": "pass",
                "score": 1.0,
                "scores": {},
                "evaluator_meta": None,
                "rubric_hash": None,
                "comment": "ok",
                "evidence_refs": ["cell-1::evidence::process"],
                "created_at": "20260602T000000Z",
            },
        ],
        "decision": {
            "schema_version": "1.0",
            "decision_report_id": "run-contract-fixture::decision::20260602T000000Z",
            "verdict": "inconclusive",
            "confidence": "low",
            "evaluation_refs": ["cell-1::validator::abc123"],
            "evidence_refs": ["cell-1::evidence::process"],
            "caveats": ["low sample size for baseline: repetitions < 3"],
            "aggregation": {
                "schema_version": "1.0",
                "per_configuration": {
                    "baseline": {
                        "schema_version": "1.0",
                        "n_cells": 1,
                        "n_successful": 1,
                        "pass_rate": 1.0,
                        "pass_at_k": {"1": 1.0},
                        "pass_hat_k": {"1": 1.0},
                        "mean_latency_ms": 100.0,
                        "median_latency_ms": 100.0,
                        "total_cost": None,
                        "denominator_policy": "include_failed",
                        "caveats": ["low_sample"],
                    },
                },
            },
            "timestamp": "20260602T000000Z",
            "recommended_action": "review evidence",
            "created_at": "20260602T000000Z",
        },
    }

    # Write to the original location (no trailing newline difference)
    p0_path = REPO_ROOT / "ui" / "src" / "lib" / "fixtures" / "canonical-run-p0.json"
    p0_path.write_text(json.dumps(p0_data, indent=2) + "\n", encoding="utf-8")
    print(f"  wrote {p0_path.relative_to(REPO_ROOT)}")

    # Also write a copy into golden/ so the golden-sync diff covers it
    golden_p0_path = GOLDEN_DIR / "run-p0-contract.json"
    golden_p0_path.write_text(json.dumps(p0_data, indent=2) + "\n", encoding="utf-8")
    print(f"  wrote {golden_p0_path.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    generate_all()
    sys.exit(0)
