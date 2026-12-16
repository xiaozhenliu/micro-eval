"""Guarded, auditable baseline/candidate decision summaries."""

from __future__ import annotations

from micro_eval.decision.aggregation import SETUP_FAILED, build_aggregation
from micro_eval.decision.budget import budget_stop_caveats, unknown_cost_caveats
from micro_eval.decision.comparability import RECOMMENDED_ACTION as DIMENSION_ACTION
from micro_eval.decision.comparability import ComparabilityOutcome, assess_comparability, legacy_outcome
from micro_eval.models.decision import ComparisonResult, DecisionReport, DecisionStatus, TaskComparison
from micro_eval.models.environment import OS_POLICY_FALLBACK_PREFIX, SnapshotGateResult, is_isolation_caveat
from micro_eval.models.ids import compact_timestamp
from micro_eval.models.run import CellResult, CellStatus, RunRecord, RunStatus, StopReason


TOOL_COMPARISON_NOTE = "This comparison tests tool permissions, not a skill."


def build_decision(record: RunRecord) -> DecisionReport:
    """Build a decision using only facts persisted in the run artifact.

    Tool-permission facts (GRO-1238) come from the ``tool_permissions``
    evidence of the cells, so a recompute from run.json alone yields the same
    caveats. When only the tool tier differs between baseline and candidate the
    summary says so, because the difference is not about a skill.
    """
    report = _build_core_decision(record)
    tool_caveats, tier_only = _tool_permission_caveats(record)
    if tool_caveats:
        report.caveats = _dedupe([*report.caveats, *tool_caveats])
    if tier_only:
        report.recommended_action = f"{TOOL_COMPARISON_NOTE} {report.recommended_action}"
    return report


def _tool_permission_caveats(record: RunRecord) -> tuple[list[str], bool]:
    """Caveats for every cell tier above ``edit`` plus the tier-only flag."""
    caveats: list[str] = []
    tier_by_config: dict[str, set[str]] = {}
    config_by_cell = {result.cell_id: result.configuration_id for result in record.results}
    for item in record.evidence:
        if item.kind != "tool_permissions":
            continue
        meta = item.metadata
        tier = meta.get("tier")
        config_id = config_by_cell.get(item.cell_id or "")
        if config_id is not None and isinstance(tier, str):
            tier_by_config.setdefault(config_id, set()).add(tier)
        if tier in {"web", "shell"}:
            caveats.append(
                "tool_permissions:web: WebSearch and WebFetch were allowed; WebFetch runs "
                "from the server host and can reach internal network addresses "
                "(no address filtering)"
            )
        if tier in {"web", "shell"} and meta.get("agent_started") is False:
            caveats.append(
                "tool_permissions:blocked: a cell failed before the agent started (for example "
                "the requested os_policy sandbox was unavailable or the subject mount failed); "
                "the agent never ran in it"
            )
        if tier == "shell" and meta.get("agent_started") is not False:
            provider = meta.get("sandbox_provider")
            if meta.get("unsandboxed"):
                caveats.append(
                    "tool_permissions:shell: Bash was allowed WITHOUT an OS sandbox; the "
                    "agent ran with the full permissions of the user who started the server "
                    "and could read or write any of that user's files"
                    + ("" if meta.get("confirmed_unsandboxed") else " (no confirmation recorded)")
                )
            else:
                extra = _json_list(meta.get("extra_writable_paths"))
                caveats.append(
                    f"tool_permissions:shell: Bash was allowed under {provider} with network "
                    "full; the sandbox limits writes only, so the agent could still read host "
                    "files and credentials and use the network; extra writable paths beyond "
                    "the cell workspace: " + (", ".join(extra) if extra else "none")
                )
                if provider == "bubblewrap":
                    caveats.append(
                        "tool_permissions:shell: Linux Bubblewrap was not verified with Claude "
                        "Code; login credentials may be unreadable inside the sandbox"
                    )
    tier_only = False
    roles = record.configuration_roles
    baseline_ids = [key for key, role in roles.items() if role == "baseline"]
    candidate_ids = [key for key, role in roles.items() if role == "candidate"]
    if len(baseline_ids) == 1 and len(candidate_ids) == 1:
        left = tier_by_config.get(baseline_ids[0])
        right = tier_by_config.get(candidate_ids[0])
        subjects = {
            config_id: {
                None if result.subject_mount is None else result.subject_mount.digest
                for result in record.results if result.configuration_id == config_id
            }
            for config_id in (baseline_ids[0], candidate_ids[0])
        }
        if left and right and left != right and subjects[baseline_ids[0]] == subjects[candidate_ids[0]]:
            tier_only = True
            caveats.append("tool_permissions:comparison: " + TOOL_COMPARISON_NOTE)
    return caveats, tier_only


def _gate_blocks(gate: SnapshotGateResult) -> bool:
    """True when a gate result forbids a comparison (architecture.md section 7).

    A ``warn`` with no ``mismatch_fields`` carries only explanatory caveats and
    still allows a conclusion; any mismatch or ``fail`` blocks.
    """
    if gate.status == "pass":
        return False
    return not (gate.status == "warn" and not gate.mismatch_fields)


def _declared_environments_differ(record: RunRecord) -> bool:
    """True when the baseline and candidate columns declared different environments."""
    snapshot = record.same_start_snapshot
    roles = record.configuration_roles
    baseline_ids = [key for key, role in roles.items() if role == "baseline"]
    candidate_ids = [key for key, role in roles.items() if role == "candidate"]
    if snapshot is None:
        return False
    if len(baseline_ids) != 1 or len(candidate_ids) != 1:
        # No single baseline/candidate pair (for example three role-less
        # columns): any declared difference between the columns counts.
        digests = {
            column.get("environment") for column in snapshot.dimension_digests.values()
        }
        return len(digests) > 1
    left = snapshot.dimension_digests.get(baseline_ids[0])
    right = snapshot.dimension_digests.get(candidate_ids[0])
    if left is None or right is None:
        return False
    return left.get("environment") != right.get("environment")


def _isolation_caveats_differ(record: RunRecord) -> bool:
    """True when the columns did not run under the same isolation conditions.

    Only pre-run isolation caveats count. Post-run notes (cleanup failure,
    diff truncation, observation warnings) happen after the agent ran and are
    kept as caveats without affecting comparability.

    When the columns declared different environments, the provider notes that
    follow from that declaration (for example one column running under an OS
    sandbox) are expected and are judged by the ``environment`` dimension. Only
    a fallback caveat (a requested sandbox that was unavailable at run time)
    still counts, because it means a column did not get what it declared.
    """
    expected_difference = _declared_environments_differ(record)
    by_config: dict[str, set[str]] = {}
    for result in record.results:
        gate = result.snapshot_gate_result
        texts = {t for t in (gate.caveats if gate else []) if is_isolation_caveat(t)}
        if expected_difference:
            texts = {t for t in texts if t.startswith(OS_POLICY_FALLBACK_PREFIX)}
        by_config.setdefault(result.configuration_id, set()).update(texts)
    return len({frozenset(texts) for texts in by_config.values()}) > 1


def _json_list(value: object) -> list[str]:
    import json

    try:
        parsed = json.loads(value) if isinstance(value, str) else []
    except ValueError:
        return []
    return [str(item) for item in parsed] if isinstance(parsed, list) else []


def _build_core_decision(record: RunRecord) -> DecisionReport:
    contract = record.evaluation_contract
    policy = contract.denominator_policy if contract is not None else record.denominator_policy
    aggregation = build_aggregation(record.results, traces=record.traces, denominator_policy=policy)
    all_eval_refs = _unique(ref for result in record.results for ref in result.evaluation_refs)
    all_evidence_refs = _unique(ref for result in record.results for ref in result.evidence_refs)
    caveats = list(record.migration_warnings)
    if record.same_start_snapshot:
        caveats.extend(record.same_start_snapshot.caveats)
    caveats.extend(budget_stop_caveats(record))
    caveats.extend(unknown_cost_caveats(record))
    # Setup failures are reported apart from agent failures: the agent never
    # ran in that cell, and the failing step is the column's own environment.
    caveats.extend(
        f"{SETUP_FAILED}:{result.task_id}:{result.configuration_id}"
        for result in record.results if result.failure_mode == SETUP_FAILED
    )
    snapshot_mismatches = [
        result for result in record.results
        if result.snapshot_gate_result and _gate_blocks(result.snapshot_gate_result)
    ]
    for result in snapshot_mismatches:
        gate = result.snapshot_gate_result
        fields = ", ".join(gate.mismatch_fields) if gate else "snapshot gate"
        caveats.append(f"snapshot gate warning for {result.cell_id}: {fields or gate.status}")
    # Caveat-only warnings (isolation provider notes, cleanup failure) keep
    # their text in the decision; they are explanations, not start mismatches.
    for result in record.results:
        gate = result.snapshot_gate_result
        if gate is not None and gate.status == "warn" and not gate.mismatch_fields:
            caveats.extend(f"snapshot gate caveat: {text}" for text in gate.caveats)
    isolation_differs = not snapshot_mismatches and _isolation_caveats_differ(record)
    if isolation_differs:
        caveats.append("isolation caveats differ between configurations")

    roles = record.configuration_roles
    baseline_ids = [key for key, role in roles.items() if role == "baseline"]
    candidate_ids = [key for key, role in roles.items() if role == "candidate"]
    # Per-dimension comparability (GRO-1282) is derived from snapshot evidence
    # only. Without exactly one baseline and one candidate there is nothing to
    # judge, and the older role checks below report that.
    outcome: ComparabilityOutcome | None = None
    if len(baseline_ids) == 1 and len(candidate_ids) == 1:
        outcome = assess_comparability(
            record.same_start_snapshot, contract, baseline_ids[0], candidate_ids[0]
        )
    elif not (record.same_start_snapshot and record.same_start_snapshot.dimension_digests):
        outcome = legacy_outcome()
    if outcome is not None:
        caveats.extend(outcome.caveats)
    base_kwargs = dict(
        aggregation=aggregation,
        evaluation_refs=all_eval_refs,
        evidence_refs=all_evidence_refs,
        confidence="low",
        comparability=None if outcome is None else outcome.comparability,
    )

    # Protection precedence: comparability first.
    if snapshot_mismatches:
        return _report(record, DecisionStatus.not_comparable, "fix same-start snapshot mismatches before comparing configurations", caveats, **base_kwargs)
    if isolation_differs:
        return _report(record, DecisionStatus.not_comparable, "run both configurations under the same isolation before comparing", caveats, **base_kwargs)
    if outcome is not None and outcome.blocks:
        return _report(record, DecisionStatus.not_comparable, DIMENSION_ACTION, caveats, **base_kwargs)

    if record.status == RunStatus.cancelled:
        caveats.append("run was cancelled; only completed cells were summarized")
        return _report(record, DecisionStatus.inconclusive, "review the completed cells; cancelled runs cannot establish a comparison", caveats, **base_kwargs)

    if record.stop_reason == StopReason.budget_exceeded:
        return _report(record, DecisionStatus.inconclusive, "raise budget_usd or remove cells, then re-run; a run stopped by its budget cannot establish a comparison", caveats, **base_kwargs)

    if len(baseline_ids) != 1 or len(candidate_ids) != 1 or set(baseline_ids + candidate_ids) != set(record.configurations):
        caveats.append("comparison_contract_unavailable" if contract is None else "configuration_roles_invalid")
        return _report(record, DecisionStatus.inconclusive, "record one baseline and one candidate role before comparing configurations", caveats, **base_kwargs)

    if contract is not None and set(contract.required_evaluators) != {"validator"}:
        caveats.append("unsupported_evaluator_contract")
        return _report(record, DecisionStatus.needs_human_review, "review non-validator evaluations before deciding", caveats, **base_kwargs)

    if contract is None:
        caveats.append("comparison_contract_unavailable")
        return _report(record, DecisionStatus.inconclusive, "recompute requires the persisted evaluation contract", caveats, **base_kwargs)

    if record.status != RunStatus.completed or len(record.results) < len(record.cells):
        caveats.append("run is partial; not all cells completed")
        return _report(record, DecisionStatus.inconclusive, "complete every planned cell before deciding", caveats, **base_kwargs)

    baseline_id, candidate_id = baseline_ids[0], candidate_ids[0]
    baseline_tasks = {r.task_id for r in record.results if r.configuration_id == baseline_id}
    candidate_tasks = {r.task_id for r in record.results if r.configuration_id == candidate_id}
    if baseline_tasks != candidate_tasks:
        caveats.append("task_set_mismatch")
        return _report(record, DecisionStatus.not_comparable, "align the task set on baseline and candidate before comparing", caveats, **base_kwargs)

    evaluations_by_id = {evaluation.evaluation_id: evaluation for evaluation in record.evaluations}
    evidence_by_id = {item.evidence_id: item for item in record.evidence}
    comparisons: list[TaskComparison] = []
    for task_id in sorted(baseline_tasks):
        left = [r for r in record.results if r.configuration_id == baseline_id and r.task_id == task_id]
        right = [r for r in record.results if r.configuration_id == candidate_id and r.task_id == task_id]
        left_sample = _denominator(left, contract.denominator_policy)
        right_sample = _denominator(right, contract.denominator_policy)
        if len(left_sample) < contract.min_repetitions or len(right_sample) < contract.min_repetitions:
            caveats.append(f"min_repetitions_not_met:{task_id}")
        if any(not _auditable(result, evaluations_by_id) for result in left_sample + right_sample):
            caveats.append(f"machine_evidence_missing:{task_id}")
        task_caveats: list[str] = []
        if len(left_sample) < 3 or len(right_sample) < 3:
            task_caveats.append("low_sample")
            caveats.append(f"low sample size for {task_id}: repetitions < 3")
        sample = left_sample + right_sample
        if any(
            result.status in {CellStatus.error, CellStatus.timeout} and result.failure_mode != SETUP_FAILED
            for result in sample
        ):
            task_caveats.append("execution_failure_counted")
            caveats.append(f"execution_failure_counted:{task_id}")
        # Read the raw cells here: setup failures are not in ``sample``.
        for result in left + right:
            tag = f"setup_failed:{result.configuration_id}"
            if result.failure_mode == SETUP_FAILED and tag not in task_caveats:
                task_caveats.append(tag)
        judge_skipped, judge_scored = _judge_coverage(left_sample + right_sample, evidence_by_id, evaluations_by_id)
        if judge_skipped:
            task_caveats.append("judge_skipped")
            caveats.append(f"judge_skipped:{task_id}")
            if judge_scored:
                # Part of the compared cells have judge scores and part do not.
                task_caveats.append("judge_coverage_mismatch")
                caveats.append(f"judge_coverage_mismatch:{task_id}")
        if not left_sample or not right_sample or any(not _auditable(result, evaluations_by_id) for result in left_sample + right_sample):
            continue
        left_rate = _pass_rate(left_sample)
        right_rate = _pass_rate(right_sample)
        delta = right_rate - left_rate
        direction = _direction(delta, contract.decision_threshold)
        if direction is None:
            caveats.append("decision_threshold_not_set")
            continue
        comparisons.append(TaskComparison(
            task_id=task_id,
            baseline_sample_count=len(left_sample),
            candidate_sample_count=len(right_sample),
            baseline_pass_rate=left_rate,
            candidate_pass_rate=right_rate,
            delta=delta,
            direction=direction,
            cell_refs=_unique(result.cell_id for result in left_sample + right_sample),
            evaluation_refs=_unique(ref for result in left_sample + right_sample for ref in result.evaluation_refs),
            evidence_refs=_unique(ref for result in left_sample + right_sample for ref in result.evidence_refs),
            artifact_refs=_unique(ref for result in left_sample + right_sample for ref in result.artifact_refs),
            trace_refs=_unique(ref for result in left_sample + right_sample for ref in result.trace_refs),
            caveats=task_caveats,
        ))

    if contract.decision_threshold is None:
        caveats.append("decision_threshold_not_set")
        return _report(record, DecisionStatus.inconclusive, "set decision_threshold before automatically deciding", caveats, **base_kwargs)
    if len(comparisons) != len(baseline_tasks):
        return _report(record, DecisionStatus.inconclusive, "complete auditable validator evidence and minimum repetitions before deciding", caveats, **base_kwargs)
    if any("min_repetitions_not_met:" in caveat for caveat in caveats):
        return _report(record, DecisionStatus.inconclusive, "meet min_repetitions on both sides of every task before deciding", caveats, **base_kwargs)
    if any("machine_evidence_missing:" in caveat for caveat in caveats):
        return _report(record, DecisionStatus.inconclusive, "collect validator evidence for every compared cell before deciding", caveats, **base_kwargs)

    directions = {item.direction for item in comparisons}
    if directions == {"unchanged"}:
        verdict = DecisionStatus.inconclusive
        recommended = "review the evidence; no task-level difference reached the decision threshold"
    elif "improved" in directions and "regressed" in directions:
        verdict = DecisionStatus.mixed
        recommended = "review the task-level trade-off before acting"
    elif "improved" in directions:
        verdict = DecisionStatus.improved
        recommended = "candidate meets the configured improvement threshold; review evidence before rollout"
    else:
        verdict = DecisionStatus.regressed
        recommended = "candidate regresses on at least one task; review evidence before rollout"
    comparison = ComparisonResult(
        baseline_configuration_id=baseline_id,
        candidate_configuration_id=candidate_id,
        decision_threshold=contract.decision_threshold,
        tasks=comparisons,
    )
    refs = _unique(ref for item in comparisons for ref in item.evaluation_refs)
    evidence = _unique(ref for item in comparisons for ref in item.evidence_refs)
    return _report(record, verdict, recommended, caveats, comparison=comparison, evaluation_refs=refs, evidence_refs=evidence, aggregation=aggregation, confidence="low", comparability=base_kwargs["comparability"])


def _report(record: RunRecord, verdict: DecisionStatus, recommended: str, caveats: list[str], **kwargs: object) -> DecisionReport:
    timestamp = compact_timestamp()
    return DecisionReport(
        decision_report_id=f"{record.id}::decision::{timestamp}",
        verdict=verdict,
        recommended_action=recommended,
        caveats=_dedupe(caveats) or ["decision_protected"],
        timestamp=timestamp,
        created_at=timestamp,
        **kwargs,
    )


def _denominator(results: list[CellResult], policy: str) -> list[CellResult]:
    """Cells that count as agent samples under ``policy``.

    A ``setup_failed`` cell never reached the agent, so it is excluded under
    every policy (``include_failed`` only keeps agent errors and timeouts).
    """
    ran = [r for r in results if r.failure_mode != SETUP_FAILED]
    if policy == "include_failed":
        return ran
    return [r for r in ran if r.status in {CellStatus.passed, CellStatus.failed}]


def _pass_rate(results: list[CellResult]) -> float:
    return sum(1 for result in results if result.pass_fail == "pass" or (result.pass_fail is None and result.status == CellStatus.passed)) / len(results)


def _auditable(result: CellResult, evaluations: dict[str, object]) -> bool:
    if result.status in {CellStatus.error, CellStatus.timeout}:
        return bool(result.artifact_refs or result.trace_refs or result.evidence_refs)
    return bool(result.evidence_refs) and any(
        evaluation is not None and getattr(evaluation, "evaluator_type", None) == "validator"
        for ref in result.evaluation_refs
        for evaluation in [evaluations.get(ref)]
    )


def _judge_coverage(
    results: list[CellResult],
    evidence_by_id: dict[str, object],
    evaluations_by_id: dict[str, object],
) -> tuple[bool, bool]:
    """Return (any judge skipped with a reason, any cell judge-scored) for compared cells."""
    skipped = scored = False
    for result in results:
        for ref in result.evidence_refs:
            item = evidence_by_id.get(ref)
            if (
                item is not None
                and getattr(item, "kind", None) == "judge_rationale"
                and getattr(item, "status", None) == "skipped"
                and getattr(item, "metadata", {}).get("reason")
            ):
                skipped = True
        for ref in result.evaluation_refs:
            evaluation = evaluations_by_id.get(ref)
            if evaluation is not None and getattr(evaluation, "evaluator_type", None) == "llm_judge":
                scored = True
    return skipped, scored


def _direction(delta: float, threshold: float | None) -> str | None:
    if threshold is None:
        return None
    if delta >= threshold:
        return "improved"
    if delta <= -threshold:
        return "regressed"
    return "unchanged"


def _unique(values) -> list[str]:  # type: ignore[no-untyped-def]
    return list(dict.fromkeys(str(value) for value in values))


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))
