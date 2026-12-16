"""Decision report and aggregation models."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

SCHEMA_VERSION = "1.0"


class DecisionStatus(str, Enum):
    """Honest MVP decision taxonomy."""

    improved = "improved"
    regressed = "regressed"
    mixed = "mixed"
    inconclusive = "inconclusive"
    not_comparable = "not_comparable"
    needs_human_review = "needs_human_review"


class CostMetric(BaseModel):
    """Normalized cost metric for decision aggregation."""

    schema_version: str = SCHEMA_VERSION
    amount: float | None = None
    currency: str = "USD"
    source: str = "unavailable"
    # Harness catalog id that reported the amount (``claude-code``); null for
    # sources that are not a harness self-report (Langfuse, legacy values).
    reporter: str | None = None
    # Totals only: cells that carry an amount out of all cells summed over.
    # Both null on per-cell metrics and on totals written before coverage
    # existed, which are then treated as complete.
    covered_cells: int | None = None
    total_cells: int | None = None


class ConfigurationStats(BaseModel):
    """Aggregated honest stats per configuration."""

    schema_version: str = SCHEMA_VERSION
    n_cells: int = 0
    n_successful: int = 0
    pass_rate: float | None = None
    pass_at_k: dict[int, float] | None = None
    pass_hat_k: dict[int, float] | None = None
    mean_latency_ms: float | None = None
    median_latency_ms: float | None = None
    total_cost: CostMetric | None = None
    denominator_policy: Literal["include_failed", "exclude_failed"] = "include_failed"
    caveats: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_stats(cls, value: Any) -> Any:
        """Accept MVP AggregationStats JSON embedded in older run.json files."""
        if not isinstance(value, dict) or "total" not in value:
            return value
        cost_usd = value.get("cost_usd")
        caveats: list[str] = []
        total = int(value.get("total") or 0)
        if total < 3:
            caveats.append("low_sample")
        return {
            "schema_version": value.get("schema_version", SCHEMA_VERSION),
            "n_cells": total,
            "n_successful": total,
            "pass_rate": value.get("pass_rate"),
            "pass_at_k": {1: value.get("pass_rate", 0.0)} if total == 1 else None,
            "pass_hat_k": {1: value.get("pass_rate", 0.0)} if total == 1 else None,
            "mean_latency_ms": _seconds_to_ms(value.get("mean_latency_s")),
            "median_latency_ms": _seconds_to_ms(value.get("median_latency_s")),
            "total_cost": None
            if cost_usd is None
            else {"amount": cost_usd, "currency": "USD", "source": "legacy_cost_usd"},
            "denominator_policy": "include_failed",
            "caveats": caveats,
        }


# Backward-compatible import name used by older tests/extensions.
AggregationStats = ConfigurationStats


class AggregationResult(BaseModel):
    """Run-level aggregation grouped by configuration."""

    schema_version: str = SCHEMA_VERSION
    per_configuration: dict[str, ConfigurationStats] = Field(default_factory=dict)
    # Run-level cost total over every configuration, with coverage.
    total_cost: CostMetric | None = None

    def __getitem__(self, key: str) -> ConfigurationStats:
        """Provide read compatibility with legacy aggregation mappings."""
        return self.per_configuration[key]

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_mapping(cls, value: Any) -> Any:
        """Accept legacy {config_id: stats} aggregation mappings."""
        if isinstance(value, dict) and "per_configuration" not in value:
            # Only schema_version is reserved: every other key of a legacy
            # mapping is a configuration id, even one named "total_cost".
            # (Run-level totals only exist in the per_configuration form.)
            per_configuration = {key: item for key, item in value.items() if key != "schema_version"}
            return {"schema_version": value.get("schema_version", SCHEMA_VERSION), "per_configuration": per_configuration}
        return value


class TaskComparison(BaseModel):
    """Auditable baseline/candidate comparison for one task."""

    schema_version: str = SCHEMA_VERSION
    task_id: str
    baseline_sample_count: int
    candidate_sample_count: int
    baseline_pass_rate: float
    candidate_pass_rate: float
    delta: float
    direction: Literal["improved", "regressed", "unchanged"]
    cell_refs: list[str] = Field(default_factory=list)
    evaluation_refs: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    artifact_refs: list[str] = Field(default_factory=list)
    trace_refs: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)


class ComparisonResult(BaseModel):
    """One baseline/candidate comparison embedded in a DecisionReport."""

    schema_version: str = SCHEMA_VERSION
    baseline_configuration_id: str
    candidate_configuration_id: str
    decision_threshold: float
    tasks: list[TaskComparison] = Field(default_factory=list)


# Caveat attached to decisions of runs planned before per-dimension
# comparability existed (architecture.md section 7).
LEGACY_COMPARABILITY_CAVEAT = "run predates per-dimension comparability; only same-start checks applied"


class Comparability(BaseModel):
    """Per-dimension comparability of the baseline and candidate columns.

    Derived only from ``SameStartSnapshot.dimension_digests`` and the persisted
    evaluation contract, so a recompute from run.json is identical.
    ``legacy`` means the run has no dimension digests (planned before the
    feature) and the older same-start logic alone applied.
    """

    schema_version: str = SCHEMA_VERSION
    status: Literal["comparable", "not_comparable", "legacy"]
    differing_dimensions: list[str] = Field(default_factory=list)
    tested_dimensions: list[str] | None = None


class DecisionReport(BaseModel):
    """Evidence-linked decision report."""

    schema_version: str = SCHEMA_VERSION
    decision_report_id: str = ""
    verdict: DecisionStatus = DecisionStatus.inconclusive
    confidence: Literal["high", "medium", "low"] = "low"
    evaluation_refs: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)
    aggregation: AggregationResult = Field(default_factory=AggregationResult)
    comparison: ComparisonResult | None = None
    timestamp: str = ""
    recommended_action: str = "review evidence"
    created_at: str = ""
    # Null on decisions written before per-dimension comparability existed.
    comparability: Comparability | None = None

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_decision(cls, value: Any) -> Any:
        """Accept MVP decision JSON while preferring Phase 2 timestamp fields."""
        if not isinstance(value, dict):
            return value
        migrated = dict(value)
        if not migrated.get("timestamp") and migrated.get("created_at"):
            migrated["timestamp"] = migrated["created_at"]
        if not migrated.get("created_at") and migrated.get("timestamp"):
            migrated["created_at"] = migrated["timestamp"]
        return migrated


def _seconds_to_ms(value: Any) -> float | None:
    if value is None:
        return None
    return float(value) * 1000.0
