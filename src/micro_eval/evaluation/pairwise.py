"""Blind pairwise comparison for two-configuration runs (I9.1 step 5).

One (task, repetition) across the two configurations is one pair. Before a
member has voted on every pair, the view payload carries no column identity:
pair ids are opaque, slots are randomized once per run and persisted in
``blind-pairs.json``. One vote maps to two human ``EvaluationResult`` records
(plan section 6); aggregation and decision logic are untouched.
"""

from __future__ import annotations

import json
import math
import os
import re
import secrets as secrets_module
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from micro_eval.engine.adapter import Redactor
from micro_eval.evaluation.human import build_human_evaluation
from micro_eval.models.artifact import ArtifactRef
from micro_eval.models.evaluation import PairwiseVoteMeta
from micro_eval.models.ids import compact_timestamp, safe_path_segment
from micro_eval.models.pairwise import (
    SCHEMA_VERSION,
    BlindPair,
    BlindPairSession,
    BlindPairView,
    BlindPairwiseView,
    BlindSideView,
    PairReveal,
    PairRevealEntry,
    PairRevealSide,
    PairwiseVoteRequest,
    PairwiseVoteResponse,
    SideCost,
)
from micro_eval.models.run import CellResult, RunRecord
from micro_eval.store.run_store import TERMINAL_RUN_STATUSES, RunStore, RunStoreError

PAIRWISE_MAX_PAIRS = 60
PAIRWISE_DISPLAY_CAP_BYTES = 64 * 1024
PAIRWISE_RESPONSE_CAP_BYTES = 12 * 1024 * 1024
# blind-pairs.json with 60 pairs is a few KiB; 1 MiB is a generous ceiling
# that still refuses attacker-swapped oversized files.
PAIRWISE_SESSION_CAP_BYTES = 1024 * 1024
MAX_COMMENT_CHARS = 5000

PAIR_ID_RE = re.compile(r"^pair-[a-f0-9]{16}$")
MEMBER_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")

# Fixed placeholder shown instead of oversized/binary/unreadable artifacts so
# the two sides always display the same kind of content (plan 3.7.4).
PLACEHOLDER_UNAVAILABLE = "Artifact not available for blind display."


class PairwiseError(Exception):
    """Structured failure; the CLI maps kind/reason onto the JSON error contract."""

    def __init__(self, message: str, *, kind: str, reason: str) -> None:
        super().__init__(message)
        self.kind = kind  # validation | conflict | not_found | internal
        self.reason = reason


def _system_random() -> Any:
    return secrets_module.SystemRandom()


@dataclass(frozen=True)
class Pairing:
    """One (task, repetition) pair resolved to its two cell results."""

    task_id: str
    repetition: int
    left: CellResult
    right: CellResult


@dataclass(frozen=True)
class VotePlan:
    """Mapped outcome for one side of a vote (plan section 6.1)."""

    cell_id: str
    configuration_id: str
    slot: str  # "left" | "right"
    pass_fail: str
    score: float


@dataclass
class MemberPairVote:
    """Detected vote state of one member on one pair."""

    voted: bool
    winner_slot: str | None = None
    incomplete: bool = False


def build_pairs(record: RunRecord) -> tuple[list[Pairing], int]:
    """Pair (task, repetition) combinations across the two configurations.

    Returns the pairs (sorted by task id, then repetition) and the number of
    combinations where one side has no cell result.
    """
    _require_pairwise_run(record)
    configs = sorted(record.configurations)
    skipped = 0
    pairs: list[Pairing] = []
    tasks = sorted({result.task_id for result in record.results})
    for task_id in tasks:
        reps = sorted(
            {result.repetition for result in record.results if result.task_id == task_id}
        )
        for repetition in reps:
            sides = {
                result.configuration_id: result
                for result in record.results
                if result.task_id == task_id
                and result.repetition == repetition
                and result.configuration_id in configs
            }
            first = sides.get(configs[0])
            second = sides.get(configs[1])
            if first is None or second is None:
                skipped += 1
                continue
            pairs.append(Pairing(task_id=task_id, repetition=repetition, left=first, right=second))
    if len(pairs) > PAIRWISE_MAX_PAIRS:
        raise PairwiseError(
            f"run has more than {PAIRWISE_MAX_PAIRS} pairs; use a smaller run",
            kind="validation",
            reason="too_many_pairs",
        )
    return pairs, skipped


def build_session(record: RunRecord, rng: Any) -> BlindPairSession:
    """Create a fresh randomized session for a terminal two-column run."""
    pairs, _skipped = build_pairs(record)
    blind_pairs: list[BlindPair] = []
    for pairing in pairs:
        left, right = pairing.left, pairing.right
        if rng.randrange(2) == 1:
            left, right = right, left
        blind_pairs.append(
            BlindPair(
                pair_id=f"pair-{rng.getrandbits(64):016x}",
                task_id=pairing.task_id,
                repetition=pairing.repetition,
                left_cell_id=left.cell_id,
                right_cell_id=right.cell_id,
            )
        )
    return BlindPairSession(run_id=record.id, pairs=blind_pairs)


def load_or_create_session(
    store: RunStore,
    record: RunRecord,
    rng: Any,
    *,
    locked: bool = True,
) -> BlindPairSession:
    """Load (and validate) the blind-pairs session, creating it on first use.

    Creation happens under the cross-process project lock so two concurrent
    first GETs produce exactly one mapping (plan 3.3). Callers already inside
    ``RunStore.annotate_run`` must pass ``locked=False`` (the lock is not
    reentrant). Reads go through ``RunStore.read_run_dir_file``: symlinked or
    multi-linked or oversized session files are refused (``pairs_stale``),
    never followed. A session that does not match the current terminal
    results is ``pairs_stale`` and is never silently rebuilt.
    """
    session = _read_and_validate_session(store, record)
    if session is not None:
        return session
    path = store.blind_pairs_path(record)
    fresh = build_session(record, rng)
    payload = fresh.model_dump_json(indent=2)

    def create() -> None:
        # Both checks live inside the project lock: a pre-lock occupancy
        # check raced with a concurrent first GET winning the create and
        # misreported pairs_stale (review round 8, finding 2). A session
        # file that exists but cannot be securely read (symlink, hard link,
        # oversized, unreadable) still fails closed here — silently
        # re-creating it would replace the audit record and change the
        # mapping under live votes.
        if _read_and_validate_session(store, record) is not None:
            return
        if _session_path_occupied(path):
            raise PairwiseError(
                "blind pair session is unreadable",
                kind="internal",
                reason="pairs_stale",
            )
        # Anchored atomic write: directory segments are opened O_NOFOLLOW
        # relative to the project root and the temp file never escapes the
        # run directory (plan 3.12.6).
        store.atomic_write_text(path, payload)

    if locked:
        from micro_eval.config.editor import project_lock

        with project_lock(store.project_root):
            create()
    else:
        create()
    # Re-read through the validation path: another process may have won the
    # create race, and the persisted mapping is authoritative either way.
    session = _read_and_validate_session(store, record)
    if session is None:
        raise PairwiseError(
            "blind pair session is unreadable",
            kind="internal",
            reason="pairs_stale",
        )
    return session


def _read_and_validate_session(store: RunStore, record: RunRecord) -> BlindPairSession | None:
    """Securely read and validate the session file; None when absent/refused.

    Every read failure mode (missing, symlink, hard link, oversized, invalid
    JSON, run mismatch) is surfaced as ``pairs_stale`` by the callers that
    must fail closed; a plain absence returns None so the caller can create
    the initial session.
    """
    data = store.read_run_dir_file(record, "blind-pairs.json", PAIRWISE_SESSION_CAP_BYTES)
    if data is None:
        return None
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise PairwiseError(
            "blind pair session is unreadable",
            kind="internal",
            reason="pairs_stale",
        ) from exc
    # The model has a schema_version default, so validate the raw payload:
    # a persisted session without an explicit, current version is stale
    # rather than silently upgraded (review round 4, finding 5).
    if not isinstance(raw, dict) or raw.get("schema_version") != SCHEMA_VERSION:
        raise PairwiseError(
            "blind pair session version is unsupported",
            kind="internal",
            reason="pairs_stale",
        )
    try:
        session = BlindPairSession.model_validate(raw)
    except ValueError as exc:
        raise PairwiseError(
            "blind pair session is unreadable",
            kind="internal",
            reason="pairs_stale",
        ) from exc
    _validate_session(record, session)
    return session


def _session_path_occupied(path: Path) -> bool:
    """True when anything (including a symlink) exists at the session path.

    Uses lstat so a symlink is "occupied" rather than followed; an
    un-inspectable path also counts as occupied (fail closed).
    """
    try:
        os.lstat(path)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _validate_session(record: RunRecord, session: BlindPairSession) -> None:
    if session.run_id != record.id:
        raise PairwiseError("blind pair session belongs to another run", kind="internal", reason="pairs_stale")
    if session.schema_version != SCHEMA_VERSION:
        # An unknown session version cannot be interpreted safely; fail
        # closed instead of reusing a mapping we may misread (review round
        # 3, finding 8).
        raise PairwiseError("blind pair session version is unsupported", kind="internal", reason="pairs_stale")
    results_by_cell = {result.cell_id: result for result in record.results}
    seen_pair_ids: set[str] = set()
    seen_keys: set[tuple[str, int]] = set()
    for pair in session.pairs:
        if not PAIR_ID_RE.match(pair.pair_id) or pair.pair_id in seen_pair_ids:
            raise PairwiseError("blind pair session has invalid pair ids", kind="internal", reason="pairs_stale")
        seen_pair_ids.add(pair.pair_id)
        key = (pair.task_id, pair.repetition)
        if key in seen_keys:
            raise PairwiseError("blind pair session has duplicate pairs", kind="internal", reason="pairs_stale")
        seen_keys.add(key)
        if pair.left_cell_id == pair.right_cell_id:
            raise PairwiseError("blind pair session maps one cell to both slots", kind="internal", reason="pairs_stale")
        left = results_by_cell.get(pair.left_cell_id)
        right = results_by_cell.get(pair.right_cell_id)
        if left is None or right is None:
            raise PairwiseError("blind pair session references unknown cells", kind="internal", reason="pairs_stale")
        if left.task_id != pair.task_id or right.task_id != pair.task_id:
            raise PairwiseError("blind pair session task mismatch", kind="internal", reason="pairs_stale")
        if left.repetition != pair.repetition or right.repetition != pair.repetition:
            raise PairwiseError("blind pair session repetition mismatch", kind="internal", reason="pairs_stale")
        if left.configuration_id == right.configuration_id:
            raise PairwiseError("blind pair session sides share a configuration", kind="internal", reason="pairs_stale")
    expected, _skipped = build_pairs(record)
    # Left/right order is the randomized choice persisted by build_session;
    # validation must compare the unordered pairing, not the slot order.
    expected_keys = {
        (pairing.task_id, pairing.repetition, frozenset((pairing.left.cell_id, pairing.right.cell_id)))
        for pairing in expected
    }
    actual_keys = {
        (pair.task_id, pair.repetition, frozenset((pair.left_cell_id, pair.right_cell_id)))
        for pair in session.pairs
    }
    if expected_keys != actual_keys:
        raise PairwiseError("blind pair session does not match the run results", kind="internal", reason="pairs_stale")


# The eight persisted pairwise fields (R27); a vote record is only complete
# when every one of them is present.
_PAIRWISE_META_FIELDS = frozenset(
    {
        "schema_version",
        "pair_id",
        "winner_configuration_id",
        "same",
        "left_configuration_id",
        "right_configuration_id",
        "winner_slot",
        "slot",
    }
)


def _pairwise_meta(evaluation: Any) -> dict[str, Any] | None:
    meta = getattr(evaluation, "evaluator_meta", None)
    if not isinstance(meta, dict):
        return None
    vote = meta.get("pairwise_vote")
    return vote if isinstance(vote, dict) else None


def _check_pair_records(record: RunRecord, pair: BlindPair, records: list[Any]) -> bool:
    """Full two-record validation of one session pair; False when invalid.

    Checks: exactly two records, one per cell of the pair, all eight fields
    present on both, the slot matching each record's own cell side, the
    persisted left/right mapping matching the cells' actual configurations,
    identical shared fields, a literally current schema_version, and a
    winner consistent with the slot/mapping.
    """
    if len(records) != 2:
        return False
    first, second = records
    first_meta = _pairwise_meta(first)
    second_meta = _pairwise_meta(second)
    if first_meta is None or second_meta is None:
        return False
    if not _PAIRWISE_META_FIELDS.issubset(first_meta) or not _PAIRWISE_META_FIELDS.issubset(second_meta):
        return False
    if {first.cell_id, second.cell_id} != {pair.left_cell_id, pair.right_cell_id}:
        return False
    results_by_cell = {result.cell_id: result for result in record.results}
    left_result = results_by_cell.get(pair.left_cell_id)
    right_result = results_by_cell.get(pair.right_cell_id)
    if left_result is None or right_result is None:
        return False
    for evaluation, meta in ((first, first_meta), (second, second_meta)):
        expected_slot = "left" if evaluation.cell_id == pair.left_cell_id else "right"
        if meta.get("slot") != expected_slot:
            return False
        if meta.get("left_configuration_id") != left_result.configuration_id:
            return False
        if meta.get("right_configuration_id") != right_result.configuration_id:
            return False
    shared_fields = (
        "schema_version",
        "pair_id",
        "winner_configuration_id",
        "same",
        "left_configuration_id",
        "right_configuration_id",
        "winner_slot",
    )
    for field in shared_fields:
        if first_meta.get(field) != second_meta.get(field):
            return False
    # Two records that merely agree on a wrong version are still corrupt:
    # the persisted schema_version must literally be current (review round
    # 4, finding 5).
    if first_meta.get("schema_version") != SCHEMA_VERSION:
        return False
    if first_meta.get("slot") == second_meta.get("slot"):
        return False
    winner_slot = first_meta.get("winner_slot")
    if winner_slot not in {"left", "right", "same"}:
        return False
    left_config = first_meta.get("left_configuration_id")
    right_config = first_meta.get("right_configuration_id")
    winner_config = first_meta.get("winner_configuration_id")
    same = first_meta.get("same")
    if not isinstance(same, bool):
        return False
    if winner_slot == "left" and winner_config != left_config:
        return False
    if winner_slot == "right" and winner_config != right_config:
        return False
    if winner_slot == "same" and (winner_config is not None or not same):
        return False
    if winner_slot != "same" and same:
        return False
    # The persisted verdicts must match the recorded winner: a flipped
    # pass_fail pair would still count as voted and reveal a choice that
    # contradicts the scores feeding the decision (review round 5, finding 3).
    for evaluation in (first, second):
        is_left = evaluation.cell_id == pair.left_cell_id
        expected_pass = winner_slot == "same" or (winner_slot == "left") == is_left
        if evaluation.pass_fail != ("pass" if expected_pass else "fail"):
            return False
        if evaluation.score != (1.0 if expected_pass else 0.0):
            return False
    return True


def member_pair_vote(
    record: RunRecord,
    evaluator: str,
    pair: BlindPair,
    session: BlindPairSession | None = None,
) -> MemberPairVote:
    """Detect whether ``evaluator`` already voted on ``pair`` (plan 3.4).

    The decision uses only persisted evaluations and audits the member's
    pairwise records against the whole session: a record whose pair_id is
    missing, points at a pair that is not in the session, or forms an
    invalid group for its own pair (wrong cells, missing fields, retargeted
    from another pair) makes the member's vote state ``incomplete`` — not
    counted as voted, and re-voting is refused so corruption cannot be
    masked by writing a fresh pair of records (review rounds 3-4, findings
    2/6).
    """
    by_pair: dict[str, list[Any]] = {}
    unattributed = 0
    for evaluation in record.evaluations:
        if evaluation.evaluator_type != "human" or evaluation.evaluator != evaluator:
            continue
        meta_obj = getattr(evaluation, "evaluator_meta", None)
        if not isinstance(meta_obj, dict) or "pairwise_vote" not in meta_obj:
            continue  # an ordinary human evaluation, not a pairwise record
        meta = _pairwise_meta(evaluation)
        if meta is None:
            # The pairwise_vote key exists but its value is not a mapping
            # (e.g. null): that is corruption, not the absence of a vote —
            # count it as unattributed so it cannot be masked by a fresh
            # pair of records (review round 5, finding 2).
            unattributed += 1
            continue
        pair_id = meta.get("pair_id")
        if isinstance(pair_id, str) and pair_id:
            by_pair.setdefault(pair_id, []).append(evaluation)
        else:
            unattributed += 1
    session_pairs = {item.pair_id: item for item in session.pairs} if session is not None else {pair.pair_id: pair}
    own_valid = False
    own_winner: str | None = None
    for pair_id, group in by_pair.items():
        target = session_pairs.get(pair_id)
        if target is None:
            # Points at a pair that is not part of this run's session.
            unattributed += len(group)
            continue
        if not _check_pair_records(record, target, group):
            # A corrupt group anywhere in the member's history (including
            # records retargeted onto another pair's id) poisons the state.
            unattributed += 1
            continue
        if pair_id == pair.pair_id:
            own_valid = True
            own_winner = _pairwise_meta(group[0]).get("winner_slot")
    if unattributed:
        return MemberPairVote(voted=False, incomplete=True)
    if not own_valid:
        return MemberPairVote(voted=False)
    return MemberPairVote(voted=True, winner_slot=own_winner)


def build_view(
    store: RunStore,
    record: RunRecord,
    session: BlindPairSession,
    evaluator: str,
) -> BlindPairwiseView:
    """Build the blind (or revealed) view payload for one member."""
    results_by_cell = {result.cell_id: result for result in record.results}
    pair_views: list[BlindPairView] = []
    voted_count = 0
    for index, pair in enumerate(session.pairs, start=1):
        vote = member_pair_vote(record, evaluator, pair, session)
        left = results_by_cell[pair.left_cell_id]
        right = results_by_cell[pair.right_cell_id]
        if vote.voted:
            voted_count += 1
        pair_views.append(
            BlindPairView(
                pair_id=pair.pair_id,
                index=index,
                task_id=pair.task_id,
                repetition=pair.repetition,
                voted=vote.voted,
                blocked=vote.incomplete,
                my_vote=vote.winner_slot,
                left=_build_side(store, record, left),
                right=_build_side(store, record, right),
            )
        )
    _pairs, pairs_skipped = build_pairs(record)
    total = len(pair_views)
    revealed = total > 0 and voted_count == total
    reveal: PairReveal | None = None
    if revealed:
        reveal = PairReveal(
            pairs=[
                PairRevealEntry(
                    pair_id=pair.pair_id,
                    left=_reveal_side(record, results_by_cell[pair.left_cell_id]),
                    right=_reveal_side(record, results_by_cell[pair.right_cell_id]),
                )
                for pair in session.pairs
            ]
        )
    view = BlindPairwiseView(
        state="revealed" if revealed else "blind",
        total_pairs=total,
        voted_pairs=voted_count,
        skipped_pairs=pairs_skipped,
        pairs=pair_views,
        reveal=reveal,
    )
    _validate_view_invariants(view)
    return view


def _reveal_side(record: RunRecord, result: CellResult) -> PairRevealSide:
    return PairRevealSide(
        configuration_id=result.configuration_id,
        configuration_name=result.configuration_name,
        role=record.configuration_roles.get(result.configuration_id),
    )


def _build_side(store: RunStore, record: RunRecord, result: CellResult) -> BlindSideView:
    artifact = _select_artifact(record, result)
    truncated = False
    original_bytes = 0
    if artifact is None:
        text = ""
        text_source = "none"
    else:
        text_source = artifact.kind if artifact.kind in {"output", "stdout"} else "none"
        original_bytes = artifact.size_bytes
        # Source truncation: the artifact was already cut when it was
        # written, so its tail can hold a partial cell path that the page
        # read cannot detect. Both flags are combined deliberately: in
        # stdout mode the truncated stdout is stored as the output artifact
        # with output_truncated=False (engine behavior, adapter.py), so the
        # per-kind distinction is unreliable and either flag means the page
        # text came from a truncated read (review round 7, finding 1).
        truncated = result.output_truncated or result.stdout_truncated
        if artifact.media_type != "text/plain" or _warning_blocks_display(artifact.warning):
            text = PLACEHOLDER_UNAVAILABLE
        else:
            read = store.read_text_artifact(
                record,
                artifact,
                PAIRWISE_DISPLAY_CAP_BYTES,
                expected_cell_id=result.cell_id,
            )
            if read is None:
                text = PLACEHOLDER_UNAVAILABLE
            else:
                text, page_truncated = read
                truncated = truncated or page_truncated
                # Identity masking must apply the truncation-edge handling
                # whenever the page text came from a truncated read — source
                # OR page truncation, not just the page cut.
                text = mask_identity(
                    text,
                    record=record,
                    project_root=store.project_root,
                    truncated=truncated,
                )
    return BlindSideView(
        status=result.status.value,
        text=text,
        text_source=text_source,
        truncated=truncated,
        original_bytes=original_bytes,
        cost=_side_cost(record, result),
    )


def _warning_blocks_display(warning: str | None) -> bool:
    if not warning:
        return False
    return any(
        token in warning
        for token in ("skipped_oversized", "linked_artifact_skipped", "binary_redaction_skipped")
    )


def _select_artifact(record: RunRecord, result: CellResult) -> ArtifactRef | None:
    """Pick the final-output artifact for one cell (plan 3.7)."""
    prefix = f"cells/{safe_path_segment(result.cell_id)}/"
    candidates = [
        artifact
        for artifact in record.artifacts
        if artifact.artifact_id in result.artifact_refs
        and artifact.path.startswith(prefix)
    ]
    for kind in ("output", "stdout"):
        for artifact in candidates:
            if artifact.kind == kind:
                return artifact
    return None


def _side_cost(record: RunRecord, result: CellResult) -> SideCost | None:
    """Cost for one side; None renders as "Cost unavailable" (R16).

    Trace values outside the shared contract (negative amount, over-long
    currency/source) degrade to None instead of failing the whole view:
    the zod mirror in ui/src/lib/pairwise.ts enforces the same limits, and a
    valid view must never 502 because one trace carried a 121-char source
    (review round 3, finding 6).
    """
    from micro_eval.models.pairwise import (
        SIDE_COST_MAX_CURRENCY_CHARS,
        SIDE_COST_MAX_SOURCE_CHARS,
    )

    for trace in record.traces:
        if trace.trace_id != result.cell_id:
            continue
        cost = trace.cost
        if cost is None or cost.amount is None:
            # An amount-less or invalid trace for this cell must not shadow
            # a later valid one (review round 5, finding 5).
            continue
        if (
            not math.isfinite(cost.amount)
            or cost.amount < 0
            or len(cost.currency) > SIDE_COST_MAX_CURRENCY_CHARS
            or len(cost.source) > SIDE_COST_MAX_SOURCE_CHARS
            or (cost.reporter is not None and len(cost.reporter) > SIDE_COST_MAX_SOURCE_CHARS)
        ):
            continue
        return SideCost(
            amount=cost.amount, currency=cost.currency, source=cost.source, reporter=cost.reporter
        )
    return None


def mask_identity(
    text: str,
    *,
    record: RunRecord,
    project_root: Path,
    truncated: bool,
) -> str:
    """Mask cell ids and host paths that would leak column identity (plan 3.9)."""
    redactor = Redactor.from_env()
    if truncated:
        text = redactor.redact_bounded(text, truncated=True, cap_bytes=PAIRWISE_DISPLAY_CAP_BYTES)
    else:
        text = redactor.redact(text)
    segments: set[str] = set()
    for result in record.results:
        segments.add(result.cell_id)
        segments.add(safe_path_segment(result.cell_id))
    root = str(project_root.resolve())
    home = str(Path.home())
    needles: list[tuple[str, str]] = [(segment, "[cell]") for segment in segments if segment]
    if root:
        needles.append((root, "[project]"))
    if home:
        needles.append((home, "[home]"))
    # The tail strip is unconditional: besides page-level and source
    # truncation, redaction expansion can silently cut the persisted
    # artifact without any truncated flag (adapter.py replaces a secret with
    # a longer placeholder and re-clips to the byte cap), leaving a partial
    # cell path that no flag reports. Any trailing partial needle prefix is
    # therefore treated as a cut edge — a conservative over-strip of at most
    # one short tail fragment (review round 8, finding 1).
    text = _strip_partial_needle_suffix(text, needles)
    for needle, marker in sorted(needles, key=lambda item: -len(item[0])):
        text = text.replace(needle, marker)
    return text.encode("utf-8")[:PAIRWISE_DISPLAY_CAP_BYTES].decode("utf-8", errors="ignore")


# Shortest trailing fragment worth stripping: shorter fragments are unlikely
# to identify a column and stripping them would mangle ordinary text.
_MIN_NEEDLE_PREFIX_CHARS = 4


def _strip_partial_needle_suffix(text: str, needles: list[tuple[str, str]]) -> str:
    """Remove the longest trailing partial needle prefix from truncated text.

    Only the very tail is examined: page-level truncation can only cut content
    at the end, so partial needle content anywhere else cannot exist — every
    other occurrence is complete and handled by the substitution pass.

    The match must be the globally longest over all needles. Stopping at the
    first needle that matches (even when sorted by needle length) can keep a
    shorter suffix of a longer needle — e.g. cells ``run-123::t::secret-run-123::rep-1``
    and ``run-123::zzzz…::rep-99`` would strip only ``run-123::`` from a tail
    cut inside the first id, leaking ``run-123::t::secret-`` (review round 3,
    finding 1).
    """
    best_length = 0
    best_marker: str | None = None
    for needle, marker in needles:
        limit = min(len(needle) - 1, len(text))
        # Only look for a strictly longer match than the current best.
        for length in range(limit, max(_MIN_NEEDLE_PREFIX_CHARS - 1, best_length), -1):
            if text.endswith(needle[:length]):
                best_length = length
                best_marker = marker
                break
    if best_marker is not None:
        return text[: len(text) - best_length] + best_marker
    return text


def map_vote(
    pair: BlindPair,
    *,
    left_configuration_id: str,
    right_configuration_id: str,
    winner: str,
) -> list[VotePlan]:
    """Map one vote onto two per-cell pass/fail plans (plan section 6.1)."""
    if winner not in {"left", "right", "same"}:
        raise PairwiseError("winner must be left, right or same", kind="validation", reason="invalid_winner")
    same = winner == "same"
    left_pass = same or winner == "left"
    right_pass = same or winner == "right"
    return [
        VotePlan(
            cell_id=pair.left_cell_id,
            configuration_id=left_configuration_id,
            slot="left",
            pass_fail="pass" if left_pass else "fail",
            score=1.0 if left_pass else 0.0,
        ),
        VotePlan(
            cell_id=pair.right_cell_id,
            configuration_id=right_configuration_id,
            slot="right",
            pass_fail="pass" if right_pass else "fail",
            score=1.0 if right_pass else 0.0,
        ),
    ]


def apply_vote(
    store: RunStore,
    run_id: str,
    request: PairwiseVoteRequest,
    evaluator: str,
    *,
    rng: Any = None,
    output_dir: str = ".micro-eval/runs",
) -> PairwiseVoteResponse:
    """Submit one vote as an annotation transaction (plan 3.5, 3.12)."""
    _validate_evaluator(evaluator)
    if not PAIR_ID_RE.match(request.pair_id):
        raise PairwiseError("invalid pair id", kind="validation", reason="invalid_pair_id")
    if len(request.comment) > MAX_COMMENT_CHARS:
        raise PairwiseError("comment is too long", kind="validation", reason="comment_too_long")
    random_source = rng if rng is not None else _system_random()

    def build(record: RunRecord) -> list:
        _require_pairwise_run(record)
        session = load_or_create_session(store, record, random_source, locked=False)
        pair = next((item for item in session.pairs if item.pair_id == request.pair_id), None)
        if pair is None:
            raise PairwiseError("pair not found", kind="not_found", reason="pair_not_found")
        existing = member_pair_vote(record, evaluator, pair, session)
        if existing.incomplete:
            raise PairwiseError(
                "existing vote records are incomplete",
                kind="internal",
                reason="vote_incomplete",
            )
        if existing.voted:
            raise PairwiseError("this member already voted on this pair", kind="conflict", reason="already_voted")
        results_by_cell = {result.cell_id: result for result in record.results}
        left = results_by_cell[pair.left_cell_id]
        right = results_by_cell[pair.right_cell_id]
        plans = map_vote(
            pair,
            left_configuration_id=left.configuration_id,
            right_configuration_id=right.configuration_id,
            winner=request.winner,
        )
        winner_configuration_id = (
            left.configuration_id
            if request.winner == "left"
            else right.configuration_id
            if request.winner == "right"
            else None
        )
        timestamp = compact_timestamp()
        items = []
        for plan in plans:
            meta = PairwiseVoteMeta(
                pair_id=pair.pair_id,
                winner_configuration_id=winner_configuration_id,
                same=request.winner == "same",
                left_configuration_id=left.configuration_id,
                right_configuration_id=right.configuration_id,
                winner_slot=request.winner,
                slot=plan.slot,  # type: ignore[arg-type]
            )
            try:
                evaluation, evidence = build_human_evaluation(
                    cell_id=plan.cell_id,
                    pass_fail=plan.pass_fail,
                    score=plan.score,
                    comment=request.comment,
                    evaluator=evaluator,
                    evaluator_meta={"pairwise_vote": meta.model_dump(mode="json")},
                    created_at=timestamp,
                    failure_tags=(
                        request.left_failure_tags if plan.slot == "left" else request.right_failure_tags
                    ),
                )
            except ValueError as exc:
                # Tag text never appears in the message (secret-match or format).
                raise PairwiseError(
                    "failure tags were rejected", kind="validation", reason="invalid_failure_tags"
                ) from exc
            items.append((evaluation, evidence))
        return items

    try:
        record = store.annotate_run(run_id, build, output_dir=output_dir)
    except RunStoreError as exc:
        if getattr(exc, "reason", None) == "run_not_found":
            raise PairwiseError("run not found", kind="not_found", reason="run_not_found") from exc
        # Projection refusals (e.g. an unreadable manifest) propagate as-is:
        # the CLI's last-resort guard maps them to a structured internal
        # error instead of misreporting a missing run.
        raise
    # annotate_run's lock is released by now; take it again for the reload.
    session = load_or_create_session(store, record, random_source)
    total = len(session.pairs)
    voted = sum(
        1 for pair in session.pairs if member_pair_vote(record, evaluator, pair, session).voted
    )
    return PairwiseVoteResponse(
        state="revealed" if total > 0 and voted == total else "blind",
        voted_pairs=voted,
        total_pairs=total,
    )


def _require_pairwise_run(record: RunRecord) -> None:
    if record.status not in TERMINAL_RUN_STATUSES:
        raise PairwiseError(
            "run has not finished yet",
            kind="conflict",
            reason="run_not_finished",
        )
    if len(record.configurations) != 2:
        raise PairwiseError(
            "blind comparison requires a run with exactly two configurations",
            kind="validation",
            reason="not_pairwise",
        )


def _validate_evaluator(evaluator: str) -> None:
    if not evaluator or not MEMBER_RE.match(evaluator):
        raise PairwiseError(
            "a valid evaluator member name is required",
            kind="validation",
            reason="member_required",
        )


def _validate_view_invariants(view: BlindPairwiseView) -> None:
    """Mirror of the zod superRefine checks (plan section 5.1)."""
    if (view.state == "blind") != (view.reveal is None):
        raise PairwiseError("reveal must be null while blind", kind="internal", reason="inconsistent_state")
    pair_ids = [pair.pair_id for pair in view.pairs]
    if (
        view.total_pairs != len(view.pairs)
        or len(set(pair_ids)) != view.total_pairs
        or view.total_pairs > PAIRWISE_MAX_PAIRS
        or view.voted_pairs != sum(1 for pair in view.pairs if pair.voted)
        or any(pair.voted != (pair.my_vote is not None) for pair in view.pairs)
        or any(pair.blocked and pair.voted for pair in view.pairs)
        or (view.state == "revealed" and (view.total_pairs == 0 or view.voted_pairs != view.total_pairs))
    ):
        raise PairwiseError("inconsistent pairwise progress", kind="internal", reason="inconsistent_state")
    if view.reveal is not None:
        reveal_ids = {entry.pair_id for entry in view.reveal.pairs}
        if reveal_ids != set(pair_ids):
            raise PairwiseError("reveal pairs do not match", kind="internal", reason="inconsistent_state")


def build_pairwise_view(
    store: RunStore,
    run_id: str,
    evaluator: str,
    *,
    rng: Any = None,
    output_dir: str = ".micro-eval/runs",
) -> BlindPairwiseView:
    """GET orchestration: read run, load session, build the blind view."""
    _validate_evaluator(evaluator)
    record = _read_run(store, run_id, output_dir)
    _require_pairwise_run(record)
    random_source = rng if rng is not None else _system_random()
    session = load_or_create_session(store, record, random_source)
    view = build_view(store, record, session, evaluator)
    # Size the payload with the exact serialization the CLI emits
    # (model_dump_json passes non-ASCII through as UTF-8; json.dumps would
    # escape every multibyte character into \uXXXX and over-count by ~50%,
    # rejecting legitimate emoji-heavy views with response_too_large —
    # review round 6, finding 1).
    payload = view.model_dump_json(indent=2)
    if len(payload.encode("utf-8")) > PAIRWISE_RESPONSE_CAP_BYTES:
        raise PairwiseError(
            "blind comparison payload is too large",
            kind="validation",
            reason="response_too_large",
        )
    return view


def _read_run(store: RunStore, run_id: str, output_dir: str) -> RunRecord:
    try:
        return store.read_run(run_id, output_dir)
    except RunStoreError as exc:
        raise PairwiseError("run not found", kind="not_found", reason="run_not_found") from exc
    except (OSError, ValueError) as exc:
        raise PairwiseError("run record is unreadable", kind="not_found", reason="run_not_found") from exc
