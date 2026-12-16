"""Cross-run trend analysis with drift-aware breakpoints.

Produces trend series for configurations across runs, marking breakpoints
where configuration content changed (#2 drift detection) so the trend line
doesn't misleadingly connect incomparable data points.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from micro_eval.store.sqlite_store import SqliteStore


@dataclass
class TrendPoint:
    """One point in a trend series."""

    run_id: str
    created_at: str
    value: float | None
    verdict: str | None
    confidence: str | None
    drift_break: bool = False
    # "dimension" (per-dimension digests), "legacy" (whole-run hash) or None.
    drift_basis: str | None = None
    previous_run_id: str | None = None
    drift_dimensions: list[dict[str, str]] = field(default_factory=list)


@dataclass
class TrendBreakpoint:
    """A discontinuity before one point, with the dimensions that changed."""

    run_id: str
    previous_run_id: str | None
    created_at: str
    basis: str | None
    dimensions: list[str] = field(default_factory=list)


@dataclass
class TrendSeries:
    """Complete trend for one configuration on one metric."""

    configuration_id: str
    metric: str
    points: list[TrendPoint] = field(default_factory=list)
    drift_count: int = 0
    # Breakpoints in time order; ``dimensions`` is empty for legacy ones.
    breakpoints: list[TrendBreakpoint] = field(default_factory=list)
    # dimension -> run ids whose digest for that dimension changed.
    dimension_breakpoints: dict[str, list[str]] = field(default_factory=dict)


def compute_trend(
    project_root: Path | str,
    configuration_id: str,
    *,
    metric: str = "pass_rate",
    limit: int = 50,
) -> TrendSeries:
    """Compute a trend series for a configuration, with drift breakpoints."""
    store = SqliteStore(project_root)
    try:
        raw = store.trend_series(configuration_id, metric=metric, limit=limit)
    finally:
        store.close()
    return _build_series(configuration_id, metric, raw)


def compute_all_trends(
    project_root: Path | str,
    *,
    metric: str = "pass_rate",
    limit: int = 50,
) -> list[TrendSeries]:
    """Compute trend series for all known configurations."""
    store = SqliteStore(project_root)
    try:
        return [
            _build_series(
                config_id,
                metric,
                store.trend_series(config_id, metric=metric, limit=limit),
            )
            for config_id in store.configuration_ids()
        ]
    finally:
        store.close()


def _build_series(configuration_id: str, metric: str, raw: list[dict]) -> TrendSeries:
    points = [
        TrendPoint(
            run_id=item["run_id"],
            created_at=item["created_at"],
            value=item["value"],
            verdict=item["verdict"],
            confidence=item["confidence"],
            drift_break=item.get("drift_break", False),
            drift_basis=item.get("drift_basis"),
            previous_run_id=item.get("previous_run_id"),
            drift_dimensions=list(item.get("drift_dimensions", [])),
        )
        for item in raw
    ]
    breakpoints: list[TrendBreakpoint] = []
    by_dimension: dict[str, list[str]] = {}
    for point in points:
        if not point.drift_break:
            continue
        names = [change["dimension"] for change in point.drift_dimensions]
        breakpoints.append(
            TrendBreakpoint(
                run_id=point.run_id,
                previous_run_id=point.previous_run_id,
                created_at=point.created_at,
                basis=point.drift_basis,
                dimensions=names,
            )
        )
        for name in names:
            by_dimension.setdefault(name, []).append(point.run_id)
    return TrendSeries(
        configuration_id=configuration_id,
        metric=metric,
        points=points,
        drift_count=len(breakpoints),
        breakpoints=breakpoints,
        dimension_breakpoints=by_dimension,
    )
