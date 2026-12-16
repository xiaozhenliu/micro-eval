"""Models for blind pairwise comparison (I9.1 step 5, PRD R4 A6/A7/D6/D7).

Only the persisted session (``BlindPairSession``) and the top-level
view/response payloads carry ``schema_version``; nested structures stay flat
so the zod mirror in ``ui/src/lib/pairwise.ts`` can be ``.strict()`` on every
level. The blind view models deliberately have no identity fields
(configuration ids/names, cell ids, artifact ids/paths, argv, traces): see
plan section 5.3 for the field whitelist.
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from micro_eval.models.evaluation import normalize_failure_tags

SCHEMA_VERSION = "1.0"

Slot = Literal["left", "right"]
WinnerChoice = Literal["left", "right", "same"]
TextSource = Literal["output", "stdout", "none"]
PairwiseState = Literal["blind", "revealed"]

# Mirrors the zod SideCostSchema limits (ui/src/lib/pairwise.ts): both sides
# of the contract reject non-finite or negative amounts and over-long
# currency/source strings the same way (review rounds 3-4). Lengths count
# Unicode code points on both sides (Python len(); [...value] in zod), so a
# 61-code-point emoji source is accepted everywhere and a 121-code-point one
# is rejected everywhere (review round 4, finding 2).
SIDE_COST_MAX_CURRENCY_CHARS = 16
SIDE_COST_MAX_SOURCE_CHARS = 120


class BlindPair(BaseModel):
    """One persisted pair mapping: opaque id plus the left/right cell slots."""

    # The session file is machine-written; anything extra means it was
    # tampered with and must fail closed (review round 3, finding 8).
    model_config = ConfigDict(extra="forbid")

    pair_id: str
    task_id: str
    repetition: int
    left_cell_id: str
    right_cell_id: str


class BlindPairSession(BaseModel):
    """Persisted left/right randomization for one run (run_dir/blind-pairs.json).

    The file is an audit record of which column was shown on the left when
    the blind comparison started; it is never returned by any artifact API.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: str = SCHEMA_VERSION
    run_id: str
    pairs: list[BlindPair] = Field(default_factory=list)


class SideCost(BaseModel):
    """Observed cost for one side; null becomes "Cost unavailable" (R16)."""

    # Response-only model: the zod mirror is .strict() so an identity field can
    # never ride along; forbid keeps the schema honest about that (GRO-1250).
    model_config = ConfigDict(extra="forbid")

    amount: float = Field(ge=0)
    currency: str = Field(max_length=SIDE_COST_MAX_CURRENCY_CHARS)
    source: str = Field(max_length=SIDE_COST_MAX_SOURCE_CHARS)
    # Harness catalog id that self-reported the amount; drives the nominal-
    # value note. Not an identity field: it names a harness, not a column.
    reporter: str | None = Field(default=None, max_length=SIDE_COST_MAX_SOURCE_CHARS)

    @field_validator("amount")
    @classmethod
    def amount_must_be_finite(cls, value: float) -> float:
        # Field(ge=0) accepts +inf; JSON serialization then emits a non-
        # standard value the zod mirror rejects, failing the whole view.
        if not math.isfinite(value):
            raise ValueError("cost amount must be finite")
        return value


class BlindSideView(BaseModel):
    """Blind view of one side of a pair (no identity fields)."""

    # Response-only model: the zod mirror is .strict() so an identity field can
    # never ride along; forbid keeps the schema honest about that (GRO-1250).
    model_config = ConfigDict(extra="forbid")

    status: Literal["pass", "fail", "error", "timeout"]
    text: str
    text_source: TextSource
    truncated: bool
    original_bytes: int
    cost: SideCost | None = None


class BlindPairView(BaseModel):
    """Blind view of one pair."""

    # Response-only model: the zod mirror is .strict() so an identity field can
    # never ride along; forbid keeps the schema honest about that (GRO-1250).
    model_config = ConfigDict(extra="forbid")

    pair_id: str
    index: int
    task_id: str
    repetition: int
    voted: bool
    # True when the member's persisted records for this pair are corrupt:
    # the pair is not votable (POST will refuse with vote_incomplete), so
    # the page renders an explanation instead of vote buttons (review
    # round 5, finding 7).
    blocked: bool = False
    my_vote: WinnerChoice | None = None
    left: BlindSideView
    right: BlindSideView


class PairRevealSide(BaseModel):
    """Revealed identity for one side of a pair."""

    # Response-only model: the zod mirror is .strict() so an identity field can
    # never ride along; forbid keeps the schema honest about that (GRO-1250).
    model_config = ConfigDict(extra="forbid")

    configuration_id: str
    configuration_name: str
    role: str | None = None


class PairRevealEntry(BaseModel):
    """Revealed left/right mapping for one pair."""

    # Response-only model: the zod mirror is .strict() so an identity field can
    # never ride along; forbid keeps the schema honest about that (GRO-1250).
    model_config = ConfigDict(extra="forbid")

    pair_id: str
    left: PairRevealSide
    right: PairRevealSide


class PairReveal(BaseModel):
    """Reveal payload, only present once every pair is voted by the member."""

    # Response-only model: the zod mirror is .strict() so an identity field can
    # never ride along; forbid keeps the schema honest about that (GRO-1250).
    model_config = ConfigDict(extra="forbid")

    pairs: list[PairRevealEntry] = Field(default_factory=list)


class BlindPairwiseView(BaseModel):
    """GET payload for the blind compare page."""

    # Response-only model: the zod mirror is .strict() so an identity field can
    # never ride along; forbid keeps the schema honest about that (GRO-1250).
    model_config = ConfigDict(extra="forbid")

    schema_version: str = SCHEMA_VERSION
    state: PairwiseState
    total_pairs: int
    voted_pairs: int
    skipped_pairs: int
    pairs: list[BlindPairView] = Field(default_factory=list)
    reveal: PairReveal | None = None


class PairwiseVoteRequest(BaseModel):
    """POST payload; evaluator comes from the member header, never the body."""

    model_config = ConfigDict(extra="forbid")

    pair_id: str
    winner: WinnerChoice
    comment: str = ""
    evaluator: str
    # Per-slot failure tags (I9.2 item 6): the blind page shows two slots, so
    # tags are keyed by the slot the reviewer saw, never by column identity.
    left_failure_tags: list[str] = Field(default_factory=list)
    right_failure_tags: list[str] = Field(default_factory=list)

    @field_validator("left_failure_tags", "right_failure_tags", mode="before")
    @classmethod
    def failure_tags_valid(cls, value: object) -> list[str]:
        return normalize_failure_tags(value)


class PairwiseVoteResponse(BaseModel):
    """POST result; carries no identity, the page re-GETs to reveal."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = SCHEMA_VERSION
    state: PairwiseState
    voted_pairs: int
    total_pairs: int
