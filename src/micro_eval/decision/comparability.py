"""Per-dimension comparability of the baseline and candidate columns.

Spec: architecture.md Part I section 7 "分项可比性" (GRO-1282). Inputs come
only from run.json (snapshot dimension digests and the persisted evaluation
contract), so recomputing a decision after a vote gives the same answer.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from micro_eval.models.configuration import EvaluationContract
from micro_eval.models.decision import LEGACY_COMPARABILITY_CAVEAT, Comparability
from micro_eval.models.environment import SameStartSnapshot

LEGACY_CAVEAT = LEGACY_COMPARABILITY_CAVEAT
AA_CAVEAT = "no configuration dimension differs; differences reflect run-to-run variance"
RECOMMENDED_ACTION = "change one dimension at a time, or declare evaluation.tested_dimensions"

# Display / storage order of differing dimensions. When the two columns use
# different harnesses the harness, model and params differences are reported as
# the single folded ``agent`` dimension (a differing harness never appears on
# its own).
_ORDER = ("harness", "agent", "model", "params", "subject", "environment")
_AGENT_MEMBERS = {"harness", "model", "params"}


@dataclass(frozen=True)
class ComparabilityOutcome:
    """Comparability record plus the caveats it contributes to the decision."""

    comparability: Comparability
    caveats: list[str] = field(default_factory=list)

    @property
    def blocks(self) -> bool:
        return self.comparability.status == "not_comparable"


def legacy_outcome() -> ComparabilityOutcome:
    return ComparabilityOutcome(Comparability(status="legacy"), [LEGACY_CAVEAT])


def differing_dimensions(left: dict[str, str], right: dict[str, str]) -> list[str]:
    """Names of the dimensions whose digests differ, with agent folding."""
    harness_differs = left.get("harness") != right.get("harness")
    names: set[str] = set()
    if harness_differs:
        names.add("agent")
    for dimension in ("model", "params"):
        if not harness_differs and left.get(dimension) != right.get(dimension):
            names.add(dimension)
    for dimension in ("subject", "environment"):
        if left.get(dimension) != right.get(dimension):
            names.add(dimension)
    return [name for name in _ORDER if name in names]


def _covered(dimension: str, declared: set[str]) -> bool:
    if dimension in declared:
        return True
    if dimension == "agent":
        return "harness" in declared
    # Same harness: ``agent`` stands for harness x model x params.
    return dimension in _AGENT_MEMBERS and "agent" in declared


def assess_comparability(
    snapshot: SameStartSnapshot | None,
    contract: EvaluationContract | None,
    baseline_id: str,
    candidate_id: str,
) -> ComparabilityOutcome | None:
    """Judge the two columns, or ``None`` when no judgement is possible.

    A run without ``dimension_digests`` is ``legacy``. When digests exist but
    one of the two columns has none, nothing can be judged and the caller keeps
    its older logic untouched.
    """
    if snapshot is None or not snapshot.dimension_digests:
        return legacy_outcome()
    left = snapshot.dimension_digests.get(baseline_id)
    right = snapshot.dimension_digests.get(candidate_id)
    if left is None or right is None:
        return None

    harness_differs = left.get("harness") != right.get("harness")
    differing = differing_dimensions(left, right)
    declared_list = list(contract.tested_dimensions) if contract is not None else []
    declared = set(declared_list)
    tested = declared_list or None
    caveats: list[str] = []

    for dimension in declared_list:
        if harness_differs and dimension in {"model", "params"}:
            caveats.append(f"declared tested dimension is folded into agent: {dimension}")
        elif not _declared_differs(dimension, differing):
            caveats.append(f"declared tested dimension did not differ: {dimension}")

    if not differing:
        caveats.insert(0, AA_CAVEAT)
        return ComparabilityOutcome(Comparability(status="comparable", tested_dimensions=tested), caveats)
    if len(differing) == 1:
        return ComparabilityOutcome(
            Comparability(status="comparable", differing_dimensions=differing, tested_dimensions=tested),
            caveats,
        )
    names = ", ".join(differing)
    if all(_covered(dimension, declared) for dimension in differing):
        caveats.insert(
            0,
            f"multiple dimensions differ ({names}); this is an intentional multi-dimension "
            "comparison declared in evaluation.tested_dimensions",
        )
        return ComparabilityOutcome(
            Comparability(status="comparable", differing_dimensions=differing, tested_dimensions=tested),
            caveats,
        )
    caveats.insert(
        0,
        f"multiple dimensions differ ({names}) and are not all declared in "
        "evaluation.tested_dimensions; a difference cannot be attributed to one dimension",
    )
    return ComparabilityOutcome(
        Comparability(status="not_comparable", differing_dimensions=differing, tested_dimensions=tested),
        caveats,
    )


def _declared_differs(dimension: str, differing: list[str]) -> bool:
    if dimension in differing:
        return True
    if dimension == "agent":
        return bool(set(differing) & {"agent", "harness", "model", "params"})
    if dimension == "harness":
        return "agent" in differing
    return False
