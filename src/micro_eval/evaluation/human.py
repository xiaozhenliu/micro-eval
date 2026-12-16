"""Human evaluation helpers."""

from __future__ import annotations

import os

from micro_eval.models.artifact import EvidenceItem
from micro_eval.engine.adapter import Redactor
from micro_eval.models.evaluation import EvaluationResult, MetaValue, normalize_failure_tags
from micro_eval.models.ids import canonical_json, compact_timestamp, sha256_text


def build_human_evaluation(
    *,
    cell_id: str,
    pass_fail: str | None,
    score: float | None,
    scores: dict[str, float] | None = None,
    comment: str = "",
    evaluator: str = "human",
    evaluator_meta: dict[str, MetaValue] | None = None,
    created_at: str | None = None,
    failure_tags: list[str] | None = None,
) -> tuple[EvaluationResult, EvidenceItem]:
    """Create an append-only human evaluation plus its evidence item.

    ``evaluator_meta`` and ``created_at`` exist for the pairwise vote path:
    both evaluations of one vote must share a timestamp, and each carries a
    ``pairwise_vote`` object (R27). The meta participates in the
    ``evaluation_id`` digest so two votes on the same cell stay distinct.
    Callers that omit them keep the historical behaviour unchanged.
    """
    tags = normalize_failure_tags(failure_tags)
    # Use the full redaction table, not the comment helper's length floor: a
    # short secret value must not be persisted as (or inside) a tag either.
    secret_redactor = Redactor.from_env()
    for tag in tags:
        if secret_redactor.redact(tag) != tag:
            raise ValueError("a failure tag matches a configured secret value")
    timestamp = created_at if created_at is not None else compact_timestamp()
    safe_comment = _redact_env_secrets(comment)
    meta_material = canonical_json(evaluator_meta) if evaluator_meta else ""
    # Tags join the digest only when present so ids of untagged records stay
    # identical to the historical ones.
    tag_material = f"|tags={','.join(tags)}" if tags else ""
    digest = sha256_text(
        f"{cell_id}|{pass_fail}|{score}|{scores}|{safe_comment}|{evaluator}|{timestamp}|{meta_material}{tag_material}"
    )[:12]
    evaluation_id = f"{cell_id}::human::{digest}"
    evidence_id = f"{cell_id}::evidence::human-{digest}"
    metadata: dict[str, str | int | float | bool | None] = {"evaluator": evaluator}
    pairwise = evaluator_meta.get("pairwise_vote") if evaluator_meta else None
    if isinstance(pairwise, dict):
        # Flat provenance keys so the evidence item stays queryable without
        # knowing the pairwise contract (plan section 4).
        pair_id = pairwise.get("pair_id")
        slot = pairwise.get("slot")
        if isinstance(pair_id, str):
            metadata["pairwise_pair_id"] = pair_id
        if isinstance(slot, str):
            metadata["pairwise_slot"] = slot
    evidence = EvidenceItem(
        evidence_id=evidence_id,
        kind="annotation",
        source_kind="evaluation_id",
        source_ref=evaluation_id,
        cell_id=cell_id,
        status="passed" if pass_fail == "pass" else "failed" if pass_fail == "fail" else "skipped",
        severity="info",
        summary=(safe_comment or f"human evaluation: {pass_fail or 'unscored'}")[:500],
        metadata=metadata,
    )
    evaluation = EvaluationResult(
        evaluation_id=evaluation_id,
        cell_id=cell_id,
        evaluator_type="human",
        evaluator=evaluator,
        pass_fail=pass_fail,
        score=score,
        scores=scores or {},
        comment=safe_comment,
        evidence_refs=[evidence_id],
        created_at=timestamp,
        evaluator_meta=evaluator_meta,
        failure_tags=tags,
    )
    return evaluation, evidence


def _redact_env_secrets(text: str) -> str:
    redacted = text
    for name, value in os.environ.items():
        if name.startswith("MICRO_EVAL_SECRET_") and value and len(value) >= 4:
            redacted = redacted.replace(value, f"[REDACTED:{name}]")
    return redacted
