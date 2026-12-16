/**
 * Blind pairwise comparison (I9.1 step 5): zod contract mirror of
 * src/micro_eval/models/pairwise.py plus the pure compare-page state machine.
 *
 * Every schema is `.strict()`: the blind payload must not carry any identity
 * field (configuration ids/names, cell ids, artifact ids/paths, argv...), so
 * an unknown key from the Python side turns into a 502 at the route instead
 * of silently leaking a column identity (plan section 5.3).
 */
import { z } from "zod";
import { FailureTagsSchema, validateTagInput } from "./failure-tags";

export const PAIR_ID_RE = /^pair-[a-f0-9]{16}$/;
export const PAIRWISE_MAX_PAIRS = 60;

export const Slot = z.enum(["left", "right"]);
export const Winner = z.enum(["left", "right", "same"]);

/**
 * Length limits count Unicode code points, matching Python's len() on the
 * other side of the contract (a 61-code-point emoji source passes on both
 * sides; a 121-code-point one fails on both; review round 4, finding 2).
 */
const codePointLength = (max: number) => (value: string) => [...value].length <= max;

export const SideCostSchema = z.object({
  amount: z.number().finite().nonnegative(),
  currency: z.string().refine(codePointLength(16), "currency must be at most 16 code points"),
  source: z.string().refine(codePointLength(120), "source must be at most 120 code points"),
  // Harness that self-reported the amount; drives the nominal-value note.
  reporter: z.string().refine(codePointLength(120), "reporter must be at most 120 code points").nullable().optional(),
}).strict();

export const BlindSideSchema = z.object({
  status: z.enum(["pass", "fail", "error", "timeout"]), // mirrors CellStatus
  text: z.string(),
  text_source: z.enum(["output", "stdout", "none"]),
  truncated: z.boolean(),
  original_bytes: z.number().int().nonnegative(),
  cost: SideCostSchema.nullable(), // null => "Cost unavailable"
}).strict();

export const BlindPairSchema = z.object({
  pair_id: z.string().regex(PAIR_ID_RE),
  index: z.number().int().positive(),
  task_id: z.string(),
  repetition: z.number().int().positive(),
  voted: z.boolean(),
  // Persisted records for this pair are corrupt: not votable, the page
  // explains instead of offering vote buttons (round 5, #7).
  blocked: z.boolean(),
  my_vote: Winner.nullable(),
  left: BlindSideSchema,
  right: BlindSideSchema,
}).strict();

export const RevealSideSchema = z.object({
  configuration_id: z.string(),
  configuration_name: z.string(),
  role: z.string().nullable(),
}).strict();

export const RevealSchema = z.object({
  pairs: z.array(z.object({
    pair_id: z.string().regex(PAIR_ID_RE),
    left: RevealSideSchema,
    right: RevealSideSchema,
  }).strict()),
}).strict();

export const BlindPairwiseViewSchema = z.object({
  schema_version: z.literal("1.0"),
  state: z.enum(["blind", "revealed"]),
  total_pairs: z.number().int().nonnegative(),
  voted_pairs: z.number().int().nonnegative(),
  skipped_pairs: z.number().int().nonnegative(),
  pairs: z.array(BlindPairSchema),
  reveal: RevealSchema.nullable(),
}).strict().superRefine((v, ctx) => {
  // Identity may only travel once every pair is voted by this member.
  if ((v.state === "blind") !== (v.reveal === null)) {
    ctx.addIssue({ code: "custom", path: ["reveal"], message: "reveal must be null while blind" });
  }
  const ids = new Set(v.pairs.map((p) => p.pair_id));
  if (v.total_pairs !== v.pairs.length || ids.size !== v.total_pairs || v.total_pairs > PAIRWISE_MAX_PAIRS
      || v.voted_pairs !== v.pairs.filter((p) => p.voted).length
      || v.pairs.some((p) => p.voted !== (p.my_vote !== null))
      || v.pairs.some((p) => p.blocked && p.voted)
      || (v.state === "revealed" && (v.total_pairs === 0 || v.voted_pairs !== v.total_pairs))) {
    ctx.addIssue({ code: "custom", message: "inconsistent pairwise progress" });
  }
});

export const PairwiseVoteRequestSchema = z.object({
  pair_id: z.string().regex(PAIR_ID_RE),
  winner: Winner,
  // Code-point limit, matching Python's len() on the other side (round 5, #6).
  comment: z.string().refine(codePointLength(5000), "comment must be at most 5000 code points").default(""),
  // Per-slot failure tags (I9.2 item 6); keyed by the slot the reviewer saw.
  left_failure_tags: FailureTagsSchema,
  right_failure_tags: FailureTagsSchema,
}).strict(); // an "evaluator" field is rejected; identity comes from the header only

export const PairwiseVoteResponseSchema = z.object({
  schema_version: z.literal("1.0"),
  state: z.enum(["blind", "revealed"]),
  voted_pairs: z.number().int().nonnegative(),
  total_pairs: z.number().int().nonnegative(),
}).strict();

export type SideCost = z.infer<typeof SideCostSchema>;
export type BlindSide = z.infer<typeof BlindSideSchema>;
export type BlindPair = z.infer<typeof BlindPairSchema>;
export type BlindPairwiseView = z.infer<typeof BlindPairwiseViewSchema>;
export type PairwiseVoteRequest = z.infer<typeof PairwiseVoteRequestSchema>;
export type PairwiseVoteResponse = z.infer<typeof PairwiseVoteResponseSchema>;
export type WinnerChoice = z.infer<typeof Winner>;
export type PairwiseState = "blind" | "revealed";

// ---------------------------------------------------------------------------
// Pure helpers (plan section 7)
// ---------------------------------------------------------------------------

/** Button label -> vote slot. "A/B" wording is deliberately avoided (R16). */
export function slotForButton(button: "left" | "right" | "same"): WinnerChoice {
  return button;
}

/** "Cost unavailable" whenever no observed amount exists (R16). */
export function formatSideCost(cost: SideCost | null): string {
  if (!cost || cost.amount === null || cost.amount === undefined) return "Cost unavailable";
  const amount = cost.amount.toFixed(4);
  // Non-USD currencies are shown explicitly instead of a hard-coded dollar
  // sign (review round 3, finding 9).
  const currency = cost.currency || "";
  if (currency === "USD") return `$${amount} (${cost.source})`;
  return currency ? `${amount} ${currency} (${cost.source})` : `${amount} (${cost.source})`;
}

export interface SideStatusLabel {
  text: string;
  tone: "warn" | "error";
}

/**
 * Label for a column's run status. A normal finish ("pass") returns null: it
 * only means the run exited cleanly, not that the answer is good, so showing
 * it reads like a quality verdict. Abnormal outcomes stay visible.
 */
export function sideStatusLabel(status: BlindSide["status"]): SideStatusLabel | null {
  switch (status) {
    case "pass":
      return null;
    case "fail":
      return { text: "Did not pass checks", tone: "warn" };
    case "error":
      return { text: "Run error", tone: "error" };
    case "timeout":
      return { text: "Timed out", tone: "error" };
  }
}

/** One-line call to action shown above each pair before voting. */
export function votingInstruction(pair: Pick<BlindPair, "left" | "right">): string {
  const normal = pair.left.status === "pass" && pair.right.status === "pass";
  return normal
    ? "Both columns have finished. Read the two outputs below, then vote."
    : "Both columns have finished, but at least one did not finish normally (see its label). Read the outputs below, then vote.";
}

/** Index of the first unvoted pair, or pairs.length when all are voted. */
export function firstUnvotedIndex(view: BlindPairwiseView): number {
  for (let i = 0; i < view.pairs.length; i += 1) {
    if (!view.pairs[i].voted) return i;
  }
  return view.pairs.length;
}

export type CompareEvent =
  | { type: "LOAD_OK"; view: BlindPairwiseView }
  | { type: "LOAD_FAIL"; status: number; reason?: string }
  | { type: "NO_MEMBER" }
  | { type: "MEMBER_SET" }
  | { type: "RETRY" }
  | { type: "SELECT"; winner: WinnerChoice }
  | { type: "COMMENT"; text: string }
  | { type: "TAGS"; slot: "left" | "right"; text: string }
  | { type: "SUBMIT" }
  | { type: "VOTE_OK"; response: PairwiseVoteResponse }
  | { type: "VOTE_CONFLICT" }
  | { type: "VOTE_FAIL"; message?: string }
  | { type: "RUN_OK"; run: unknown }
  | { type: "RUN_FAIL" }
  | { type: "CHANGE_MEMBER" };

export interface VotingDraft {
  index: number;
  view: BlindPairwiseView;
  winner: WinnerChoice | null;
  comment: string;
  /** Raw failure tag input per slot (comma/space separated). */
  leftTags: string;
  rightTags: string;
}

export type CompareState =
  | { phase: "loading" }
  | { phase: "needs_member" }
  | { phase: "empty"; view: BlindPairwiseView }
  | { phase: "unavailable"; reason: string }
  | { phase: "error" }
  | { phase: "voting"; draft: VotingDraft; error: string | null }
  | { phase: "submitting"; draft: VotingDraft }
  | { phase: "revealed"; view: BlindPairwiseView; run: unknown | null; runError: string | null };

export function initialCompareState(): CompareState {
  return { phase: "loading" };
}

function unavailableReason(status: number, reason?: string): string {
  if (reason === "not_pairwise") return "Only runs with exactly two configurations support blind comparison.";
  if (reason === "run_not_finished") return "This run has not finished yet.";
  if (reason === "too_many_pairs" || reason === "response_too_large") return "This run is too large for blind comparison.";
  if (status === 404) return "Run not found.";
  return "Blind comparison is unavailable for this run.";
}

/**
 * Reducer for the compare page (plan section 7). The component only
 * dispatches events and renders; no business rule lives in the component.
 */
export function compareReducer(state: CompareState, event: CompareEvent): CompareState {
  switch (event.type) {
    case "LOAD_OK": {
      const view = event.view;
      if (view.state === "revealed") {
        return { phase: "revealed", view, run: null, runError: null };
      }
      if (view.total_pairs === 0) {
        return { phase: "empty", view };
      }
      return {
        phase: "voting",
        draft: { index: firstUnvotedIndex(view), view, winner: null, comment: "", leftTags: "", rightTags: "" },
        error: null,
      };
    }
    case "LOAD_FAIL": {
      if (event.status === 400 && event.reason === "member_required") {
        // A stored-but-invalid member name must lead back to the prompt, not
        // a dead-end error state (review round 3, finding 7).
        return { phase: "needs_member" };
      }
      if (event.status === 404 || event.status === 409 || event.status === 422) {
        return { phase: "unavailable", reason: unavailableReason(event.status, event.reason) };
      }
      return { phase: "error" };
    }
    case "NO_MEMBER":
      return { phase: "needs_member" };
    case "MEMBER_SET":
    case "RETRY":
      return { phase: "loading" };
    case "SELECT":
      if (state.phase === "voting") {
        return { ...state, draft: { ...state.draft, winner: event.winner }, error: null };
      }
      return state;
    case "COMMENT":
      if (state.phase === "voting") {
        return { ...state, draft: { ...state.draft, comment: event.text } };
      }
      return state;
    case "TAGS":
      if (state.phase === "voting") {
        const key = event.slot === "left" ? "leftTags" : "rightTags";
        return { ...state, draft: { ...state.draft, [key]: event.text }, error: null };
      }
      return state;
    case "SUBMIT":
      if (state.phase === "voting" && state.draft.winner !== null) {
        // The server validates again; checking here only saves a round trip.
        const problem = validateTagInput(state.draft.leftTags).error ?? validateTagInput(state.draft.rightTags).error;
        if (problem) return { ...state, error: problem };
        return { phase: "submitting", draft: state.draft };
      }
      return state;
    case "VOTE_OK":
    case "VOTE_CONFLICT":
      // Both paths re-fetch: the next GET lands on the next unvoted pair or
      // the revealed state.
      return { phase: "loading" };
    case "VOTE_FAIL":
      if (state.phase === "submitting") {
        return {
          phase: "voting",
          draft: state.draft,
          error: event.message ?? "Failed to record the vote.",
        };
      }
      return state;
    case "RUN_OK":
      if (state.phase === "revealed") {
        return { ...state, run: event.run };
      }
      return state;
    case "RUN_FAIL":
      if (state.phase === "revealed") {
        return { ...state, runError: "Failed to load the run summary." };
      }
      return state;
    case "CHANGE_MEMBER":
      return { phase: "needs_member" };
    default:
      return state;
  }
}
