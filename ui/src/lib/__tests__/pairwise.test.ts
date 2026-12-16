/**
 * Blind pairwise comparison pure-logic tests (GRO-1065): reducer state
 * machine, cost formatting, slot mapping, and the strict zod contract that
 * refuses identity fields in the blind payload.
 */
import { describe, expect, it } from "vitest";
import {
  BlindPairwiseViewSchema,
  PairwiseVoteRequestSchema,
  compareReducer,
  firstUnvotedIndex,
  formatSideCost,
  sideStatusLabel,
  votingInstruction,
  initialCompareState,
  slotForButton,
  type BlindPairwiseView,
} from "../pairwise";

interface PairFixture {
  pair_id: string;
  index: number;
  task_id: string;
  repetition: number;
  voted: boolean;
  blocked: boolean;
  my_vote: string | null;
  left: Record<string, unknown>;
  right: Record<string, unknown>;
}

function pair(overrides: Partial<PairFixture> = {}): PairFixture {
  return {
    pair_id: "pair-0000000000000001",
    index: 1,
    task_id: "task-1",
    repetition: 1,
    voted: false,
    blocked: false,
    my_vote: null,
    left: side(),
    right: side(),
    ...overrides,
  };
}

function side(overrides: Record<string, unknown> = {}) {
  return {
    status: "pass",
    text: "some output",
    text_source: "output",
    truncated: false,
    original_bytes: 12,
    cost: null,
    ...overrides,
  };
}

function view(overrides: Record<string, unknown> = {}): BlindPairwiseView {
  // Raw construction without schema parsing: tests deliberately build
  // inconsistent payloads for the negative cases.
  return {
    schema_version: "1.0",
    state: "blind",
    total_pairs: 1,
    voted_pairs: 0,
    skipped_pairs: 0,
    pairs: [pair()],
    reveal: null,
    ...overrides,
  } as unknown as BlindPairwiseView;
}

// ---------------------------------------------------------------------------
// Schema strictness
// ---------------------------------------------------------------------------

describe("BlindPairwiseViewSchema", () => {
  it("accepts a well-formed blind payload", () => {
    const parsed = BlindPairwiseViewSchema.safeParse(view());
    expect(parsed.success).toBe(true);
  });

  it("rejects unknown identity keys such as configuration_id (strict)", () => {
    const raw = view() as unknown as Record<string, unknown>;
    ((raw.pairs as unknown[])[0] as Record<string, unknown>).configuration_id = "cfg-alpha-7f3";
    const parsed = BlindPairwiseViewSchema.safeParse(raw);
    expect(parsed.success).toBe(false);
  });

  it("rejects state=blind with a non-null reveal", () => {
    const raw = view({
      reveal: { pairs: [{ pair_id: "pair-0000000000000001", left: revealSide(), right: revealSide() }] },
    });
    const parsed = BlindPairwiseViewSchema.safeParse(raw);
    expect(parsed.success).toBe(false);
  });

  it("rejects inconsistent progress counters", () => {
    const raw = view({ total_pairs: 3 });
    expect(BlindPairwiseViewSchema.safeParse(raw).success).toBe(false);
  });

  it("rejects revealed with zero pairs or uncounted votes", () => {
    expect(
      BlindPairwiseViewSchema.safeParse(view({ state: "revealed", reveal: { pairs: [] } })).success,
    ).toBe(false);
    const voted = view({
      state: "revealed",
      total_pairs: 1,
      voted_pairs: 1,
      pairs: [pair({ voted: true, my_vote: "left" })],
      reveal: { pairs: [{ pair_id: "pair-0000000000000001", left: revealSide(), right: revealSide() }] },
    });
    expect(BlindPairwiseViewSchema.safeParse(voted).success).toBe(true);
  });

  it("counts currency/source lengths in code points, matching Python len() (round 4, #2)", () => {
    // 61 emoji = 61 code points = 122 UTF-16 units: inside the 120 limit
    // under the code-point reading, outside it under a .max() reading.
    const emojiSource = "\u{1F600}".repeat(61);
    const withEmoji = view();
    (withEmoji.pairs[0].left as unknown as Record<string, unknown>).cost = {
      amount: 1,
      currency: "USD",
      source: emojiSource,
    };
    expect(BlindPairwiseViewSchema.safeParse(withEmoji).success).toBe(true);

    const overLimit = view();
    (overLimit.pairs[0].left as unknown as Record<string, unknown>).cost = {
      amount: 1,
      currency: "USD",
      source: "\u{1F600}".repeat(121),
    };
    expect(BlindPairwiseViewSchema.safeParse(overLimit).success).toBe(false);
  });

  it("rejects non-finite amounts", () => {
    const withInfinity = view();
    (withInfinity.pairs[0].left as unknown as Record<string, unknown>).cost = {
      amount: Infinity,
      currency: "USD",
      source: "langfuse",
    };
    expect(BlindPairwiseViewSchema.safeParse(withInfinity).success).toBe(false);
  });

  it("rejects costs outside the shared contract (negative amount, long source)", () => {
    const withNegative = view();
    (withNegative.pairs[0].left as unknown as Record<string, unknown>).cost = {
      amount: -1,
      currency: "USD",
      source: "langfuse",
    };
    expect(BlindPairwiseViewSchema.safeParse(withNegative).success).toBe(false);
    const withLongSource = view();
    (withLongSource.pairs[0].left as unknown as Record<string, unknown>).cost = {
      amount: 1,
      currency: "USD",
      source: "s".repeat(121),
    };
    expect(BlindPairwiseViewSchema.safeParse(withLongSource).success).toBe(false);
  });

  it("accepts the blocked flag but rejects blocked together with voted", () => {
    const blocked = view({
      total_pairs: 1,
      pairs: [pair({ blocked: true })],
    });
    expect(BlindPairwiseViewSchema.safeParse(blocked).success).toBe(true);
    const contradiction = view({
      total_pairs: 1,
      voted_pairs: 1,
      pairs: [pair({ blocked: true, voted: true, my_vote: "left" })],
    });
    expect(BlindPairwiseViewSchema.safeParse(contradiction).success).toBe(false);
  });

  it("rejects malformed pair ids", () => {
    const raw = view() as unknown as Record<string, unknown>;
    ((raw.pairs as unknown[])[0] as Record<string, unknown>).pair_id = "pair-ZZZZ";
    expect(BlindPairwiseViewSchema.safeParse(raw).success).toBe(false);
  });
});

function revealSide() {
  return { configuration_id: "a", configuration_name: "Alpha", role: "baseline" };
}

// ---------------------------------------------------------------------------
// Pure helpers
// ---------------------------------------------------------------------------

describe("PairwiseVoteRequestSchema comment limit", () => {
  it("counts comment length in code points (round 5, #6)", () => {
    const emoji = "\u{1F600}".repeat(3000); // 3000 code points, 6000 UTF-16 units
    const ok = PairwiseVoteRequestSchema.safeParse({
      pair_id: "pair-0000000000000001",
      winner: "left",
      comment: emoji,
    });
    expect(ok.success).toBe(true);
    const over = PairwiseVoteRequestSchema.safeParse({
      pair_id: "pair-0000000000000001",
      winner: "left",
      comment: "x".repeat(5001),
    });
    expect(over.success).toBe(false);
  });
});

describe("formatSideCost", () => {
  it("returns 'Cost unavailable' for null cost", () => {
    expect(formatSideCost(null)).toBe("Cost unavailable");
  });

  it("returns 'Cost unavailable' when no amount exists regardless of source", () => {
    // The Python side sends cost: null when amount is null, but the guard
    // must also hold for a malformed {amount: null} object.
    expect(formatSideCost({ amount: null as unknown as number, currency: "USD", source: "langfuse" })).toBe(
      "Cost unavailable",
    );
  });

  it("formats an observed amount with its source", () => {
    expect(formatSideCost({ amount: 0.5, currency: "USD", source: "langfuse" })).toBe(
      "$0.5000 (langfuse)",
    );
  });

  it("shows non-USD currencies explicitly instead of a dollar sign (round 3, #9)", () => {
    expect(formatSideCost({ amount: 0.5, currency: "EUR", source: "langfuse" })).toBe(
      "0.5000 EUR (langfuse)",
    );
  });
});

describe("slotForButton", () => {
  it("maps the three buttons to slots without A/B wording", () => {
    expect(slotForButton("left")).toBe("left");
    expect(slotForButton("right")).toBe("right");
    expect(slotForButton("same")).toBe("same");
  });
});

describe("firstUnvotedIndex", () => {
  it("returns the first unvoted pair", () => {
    const v = view({
      total_pairs: 3,
      pairs: [
        pair({ pair_id: "pair-0000000000000001", voted: true, my_vote: "left" }),
        pair({ pair_id: "pair-0000000000000002", index: 2 }),
        pair({ pair_id: "pair-0000000000000003", index: 3 }),
      ],
    });
    expect(firstUnvotedIndex(v)).toBe(1);
  });

  it("returns pairs.length when all are voted", () => {
    const v = view({
      total_pairs: 1,
      voted_pairs: 1,
      state: "revealed",
      pairs: [pair({ voted: true, my_vote: "same" })],
      reveal: { pairs: [{ pair_id: "pair-0000000000000001", left: revealSide(), right: revealSide() }] },
    });
    expect(firstUnvotedIndex(v)).toBe(1);
  });
});

// ---------------------------------------------------------------------------
// Reducer state machine (plan section 7)
// ---------------------------------------------------------------------------

describe("compareReducer", () => {
  it("loads a blind view into voting at the first unvoted pair", () => {
    const state = compareReducer(initialCompareState(), { type: "LOAD_OK", view: view() });
    expect(state.phase).toBe("voting");
    if (state.phase === "voting") {
      expect(state.draft.index).toBe(0);
      expect(state.draft.winner).toBeNull();
    }
  });

  it("loads a revealed view", () => {
    const revealed = view({
      state: "revealed",
      total_pairs: 1,
      voted_pairs: 1,
      pairs: [pair({ voted: true, my_vote: "left" })],
      reveal: { pairs: [{ pair_id: "pair-0000000000000001", left: revealSide(), right: revealSide() }] },
    });
    const state = compareReducer(initialCompareState(), { type: "LOAD_OK", view: revealed });
    expect(state.phase).toBe("revealed");
  });

  it("loads an empty view into empty (zero pairs never reveal)", () => {
    const state = compareReducer(
      initialCompareState(),
      { type: "LOAD_OK", view: view({ total_pairs: 0, pairs: [] }) },
    );
    expect(state.phase).toBe("empty");
  });

  it("routes a missing member to needs_member and back to loading", () => {
    const noMember = compareReducer(initialCompareState(), { type: "NO_MEMBER" });
    expect(noMember.phase).toBe("needs_member");
    const again = compareReducer(noMember, { type: "MEMBER_SET" });
    expect(again.phase).toBe("loading");
  });

  it("routes 404/409/422 load failures to unavailable with reasons", () => {
    const state = compareReducer(initialCompareState(), { type: "LOAD_FAIL", status: 422, reason: "not_pairwise" });
    expect(state.phase).toBe("unavailable");
    if (state.phase === "unavailable") {
      expect(state.reason).toContain("exactly two configurations");
    }
    const stale = compareReducer(initialCompareState(), { type: "LOAD_FAIL", status: 409, reason: "run_not_finished" });
    expect(stale.phase).toBe("unavailable");
  });

  it("routes a member_required 400 back to the member prompt (round 3, #7)", () => {
    const state = compareReducer(initialCompareState(), {
      type: "LOAD_FAIL",
      status: 400,
      reason: "member_required",
    });
    expect(state.phase).toBe("needs_member");
  });

  it("lets error and unavailable states change the member name", () => {
    const failed = compareReducer(initialCompareState(), { type: "LOAD_FAIL", status: 502 });
    expect(compareReducer(failed, { type: "CHANGE_MEMBER" }).phase).toBe("needs_member");
    const unavailable = compareReducer(initialCompareState(), {
      type: "LOAD_FAIL",
      status: 422,
      reason: "not_pairwise",
    });
    expect(compareReducer(unavailable, { type: "CHANGE_MEMBER" }).phase).toBe("needs_member");
  });

  it("routes other load failures to error with retry", () => {
    const failed = compareReducer(initialCompareState(), { type: "LOAD_FAIL", status: 502 });
    expect(failed.phase).toBe("error");
    expect(compareReducer(failed, { type: "RETRY" }).phase).toBe("loading");
  });

  it("keeps draft on SELECT and COMMENT", () => {
    let state = compareReducer(initialCompareState(), { type: "LOAD_OK", view: view() });
    state = compareReducer(state, { type: "SELECT", winner: "left" });
    state = compareReducer(state, { type: "COMMENT", text: "note" });
    expect(state.phase).toBe("voting");
    if (state.phase === "voting") {
      expect(state.draft.winner).toBe("left");
      expect(state.draft.comment).toBe("note");
    }
  });

  it("submits only with a winner and refetches after VOTE_OK", () => {
    let state = compareReducer(initialCompareState(), { type: "LOAD_OK", view: view() });
    expect(compareReducer(state, { type: "SUBMIT" }).phase).toBe("voting"); // no winner yet
    state = compareReducer(state, { type: "SELECT", winner: "same" });
    const submitting = compareReducer(state, { type: "SUBMIT" });
    expect(submitting.phase).toBe("submitting");
    const after = compareReducer(submitting, {
      type: "VOTE_OK",
      response: { schema_version: "1.0", state: "blind", voted_pairs: 1, total_pairs: 3 },
    });
    expect(after.phase).toBe("loading");
  });

  it("refetches after a vote conflict (already voted elsewhere)", () => {
    let state = compareReducer(initialCompareState(), { type: "LOAD_OK", view: view() });
    state = compareReducer(state, { type: "SELECT", winner: "right" });
    state = compareReducer(state, { type: "SUBMIT" });
    const after = compareReducer(state, { type: "VOTE_CONFLICT" });
    expect(after.phase).toBe("loading");
  });

  it("preserves the draft on VOTE_FAIL", () => {
    let state = compareReducer(initialCompareState(), { type: "LOAD_OK", view: view() });
    state = compareReducer(state, { type: "SELECT", winner: "left" });
    state = compareReducer(state, { type: "COMMENT", text: "kept" });
    state = compareReducer(state, { type: "SUBMIT" });
    const failed = compareReducer(state, { type: "VOTE_FAIL" });
    expect(failed.phase).toBe("voting");
    if (failed.phase === "voting") {
      expect(failed.draft.winner).toBe("left");
      expect(failed.draft.comment).toBe("kept");
      expect(failed.error).toBeTruthy();
    }
  });

  it("votes three pairs one by one into the revealed state", () => {
    const three = view({
      total_pairs: 3,
      pairs: [
        pair({ pair_id: "pair-0000000000000001" }),
        pair({ pair_id: "pair-0000000000000002", index: 2 }),
        pair({ pair_id: "pair-0000000000000003", index: 3 }),
      ],
    });
    let state = compareReducer(initialCompareState(), { type: "LOAD_OK", view: three });
    for (let round = 1; round <= 3; round += 1) {
      expect(state.phase).toBe("voting");
      state = compareReducer(state, { type: "SELECT", winner: "left" });
      state = compareReducer(state, { type: "SUBMIT" });
      const voted: BlindPairwiseView =
        round < 3
          ? view({
              total_pairs: 3,
              voted_pairs: round,
              pairs: three.pairs.map((p, i) => (i < round ? { ...p, voted: true, my_vote: "left" as const } : p)),
            })
          : view({
              state: "revealed",
              total_pairs: 3,
              voted_pairs: 3,
              pairs: three.pairs.map((p) => ({ ...p, voted: true, my_vote: "left" as const })),
              reveal: {
                pairs: three.pairs.map((p) => ({
                  pair_id: p.pair_id,
                  left: revealSide(),
                  right: { configuration_id: "b", configuration_name: "Beta", role: "candidate" },
                })),
              },
            });
      state = compareReducer(state, { type: "VOTE_OK", response: { schema_version: "1.0", state: "blind", voted_pairs: round, total_pairs: 3 } });
      state = compareReducer(state, { type: "LOAD_OK", view: voted });
    }
    expect(state.phase).toBe("revealed");
  });
});

describe("sideStatusLabel", () => {
  it("hides a normal finish and labels abnormal outcomes", () => {
    expect(sideStatusLabel("pass")).toBeNull();
    expect(sideStatusLabel("fail")).toEqual({ text: "Did not pass checks", tone: "warn" });
    expect(sideStatusLabel("error")).toEqual({ text: "Run error", tone: "error" });
    expect(sideStatusLabel("timeout")).toEqual({ text: "Timed out", tone: "error" });
  });
});

describe("votingInstruction", () => {
  const mk = (status: "pass" | "fail" | "error" | "timeout") => ({
    status, text: "", text_source: "output" as const, truncated: false, original_bytes: 0, cost: null,
  });
  it("differs when a side did not finish normally", () => {
    expect(votingInstruction({ left: mk("pass"), right: mk("pass") })).toMatch(/^Both columns have finished\./);
    expect(votingInstruction({ left: mk("pass"), right: mk("timeout") })).toMatch(/did not finish normally/);
  });
});
