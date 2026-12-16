"""Cross-run drift of one configuration column, per dimension.

Spec: architecture.md Part I section 7 "分项可比性", cross-run drift
(GRO-1284). Two consecutive runs of the same column are compared digest by
digest over ``SameStartSnapshot.dimension_digests``. Settings that belong to no
dimension (repetitions, display names, roles) never show up here. Only digests
are read and rendered, so nothing in this module can carry a raw config value.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

# Report order. A dimension added later sorts after the known ones.
_ORDER = ("harness", "model", "params", "subject", "environment")
_DIGEST_PREVIEW = 8


@dataclass(frozen=True)
class DimensionChange:
    """One dimension whose digest differs between two runs of a column."""

    dimension: str
    previous_digest: str
    current_digest: str


def changed_dimensions(
    previous: Mapping[str, str], current: Mapping[str, str]
) -> list[DimensionChange]:
    """Dimensions present on both sides whose digests differ.

    A dimension known to only one side is skipped: a newly introduced
    dimension is not drift of the column.
    """
    names = [name for name in {*previous, *current} if name in previous and name in current]
    names.sort(key=lambda name: (_ORDER.index(name) if name in _ORDER else len(_ORDER), name))
    return [
        DimensionChange(name, previous[name], current[name])
        for name in names
        if previous[name] != current[name]
    ]


def dimension_drift_caveat(
    configuration_id: str, previous_run_id: str, changes: list[DimensionChange]
) -> str:
    """Caveat text naming the column and the changed dimensions (digests only)."""
    detail = ", ".join(
        f"{change.dimension} "
        f"({change.previous_digest[:_DIGEST_PREVIEW]}→{change.current_digest[:_DIGEST_PREVIEW]})"
        for change in changes
    )
    noun = "dimension" if len(changes) == 1 else "dimensions"
    return (
        f"configuration '{configuration_id}' changed in {noun} {detail} since run "
        f"{previous_run_id}; results may not be comparable across runs"
    )
