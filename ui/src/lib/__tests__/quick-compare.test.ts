// @vitest-environment node
/**
 * GRO-1064 vitest contract for the quick compare schemas and pure state
 * rules (plan §7.2): canSubmit branches, the byte-based prompt cap, the
 * both-none message shared with the server, selection reconciliation after
 * a listing refresh, the three-key request body, and — reusing GRO-1063's
 * schema and golden — the listing boundaries the form depends on.
 */

import { describe, it, expect } from "vitest";
import fs from "node:fs";
import path from "node:path";
import {
  BOTH_NONE_MESSAGE,
  PROJECT_ROOT_MESSAGE,
  PROMPT_BLANK_MESSAGE,
  PROMPT_TOO_LONG_MESSAGE,
  QUICK_PROMPT_MAX_BYTES,
  QuickCompareRequestSchema,
  QuickCompareResultSchema,
  SAME_SUBJECT_MESSAGE,
  SubjectIdSchema,
  canSubmit,
  promptIssue,
  reconcileSelection,
  sameSubjectNotice,
  toRequestBody,
  hasFloatRepetitionsLiteral,
  TWO_DIMENSIONS_MESSAGE,
  columnTiersFromRun,
  toolPermissionCaveats,
} from "../quick-compare";
import { SubjectListingSchema, type SubjectListing } from "../subject-schema";

const GOLDEN_PATH = path.resolve(
  __dirname,
  "../../../../tests/contract/golden/subject-listing.json",
);

function makeListing(overrides: Partial<SubjectListing> = {}): SubjectListing {
  return {
    schema_version: "1.0",
    roots: [{ alias: "team", available: true, subject_count: 1, truncated: false }],
    subjects: [
      {
        id: "team:demo",
        alias: "team",
        relative_path: "demo",
        name: "demo",
        version: "1.2",
        digest: "a".repeat(64),
      },
    ],
    skipped: [],
    skipped_truncated: false,
    truncated: false,
    ...overrides,
  };
}

describe("QuickCompareRequestSchema (strict, R13/R14/R9)", () => {
  it("accepts the canonical request; repetitions stays optional in the parsed output", () => {
    expect(() =>
      QuickCompareRequestSchema.parse({ a: null, b: "team:demo", prompt: "hi" }),
    ).not.toThrow();
    const parsed = QuickCompareRequestSchema.parse({ a: null, b: "team:demo", prompt: "hi" });
    expect(parsed).toEqual({ a: null, b: "team:demo", prompt: "hi" });
    expect(parsed.repetitions).toBeUndefined();
    expect(() =>
      QuickCompareRequestSchema.parse({ a: null, b: "team:demo", prompt: "hi", repetitions: 1 }),
    ).not.toThrow();
  });

  it("rejects extra keys such as path/command/argv/root", () => {
    for (const key of ["path", "command", "argv", "root", "config_overrides"]) {
      expect(() =>
        QuickCompareRequestSchema.parse({ a: null, b: "team:demo", prompt: "hi", [key]: "x" }),
      ).toThrow();
    }
  });

  it("accepts repetitions 3 (the GRO-1066 \"run 3 times\" switch) and rejects other values (R13)", () => {
    expect(() =>
      QuickCompareRequestSchema.parse({ a: null, b: "team:demo", prompt: "hi", repetitions: 3 }),
    ).not.toThrow();
    for (const bad of [2, 100, 0]) {
      expect(() =>
        QuickCompareRequestSchema.parse({ a: null, b: "team:demo", prompt: "hi", repetitions: bad }),
      ).toThrow();
    }
  });

  it("rejects both sides none with the shared message (R14)", () => {
    const result = QuickCompareRequestSchema.safeParse({ a: null, b: null, prompt: "hi" });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues.some((issue) => issue.message === BOTH_NONE_MESSAGE)).toBe(true);
    }
  });

  it("rejects project: ids with the fixed message (R9)", () => {
    const result = QuickCompareRequestSchema.safeParse({
      a: "project:skills/demo",
      b: null,
      prompt: "hi",
    });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues.some((issue) => issue.message === PROJECT_ROOT_MESSAGE)).toBe(true);
    }
  });

  it("accepts the same subject on both sides (R14 variance-only)", () => {
    expect(() =>
      QuickCompareRequestSchema.parse({ a: "team:demo", b: "team:demo", prompt: "hi" }),
    ).not.toThrow();
    expect(sameSubjectNotice("team:demo", "team:demo")).toBe(SAME_SUBJECT_MESSAGE);
    expect(sameSubjectNotice("team:demo", null)).toBeNull();
    expect(sameSubjectNotice("team:demo", "team:other")).toBeNull();
  });
});

describe("SubjectIdSchema shape rules", () => {
  it("requires an alias separator and refuses control chars/backslashes", () => {
    expect(() => SubjectIdSchema.parse("team:demo")).not.toThrow();
    for (const bad of ["/etc/passwd", "../x", "nodots", "team:\\abs", "a\0b:c", "x".repeat(1101)]) {
      expect(() => SubjectIdSchema.parse(bad)).toThrow();
    }
  });

  it("refuses an absolute path smuggled into the alias part (review 3)", () => {
    expect(() => SubjectIdSchema.parse("/home/alice/private:foo")).toThrow();
    expect(() => SubjectIdSchema.parse("a/b:foo")).toThrow();
    // A slash inside the relative path stays legal.
    expect(() => SubjectIdSchema.parse("team:skills/demo")).not.toThrow();
  });

  it("counts id length in code points, not UTF-16 units (review 6)", () => {
    // 4 + 600 code points = 604, but 1204 UTF-16 units: Python and the
    // listing schema accept it, so this schema must too.
    const emojiId = "team:" + "😀".repeat(600);
    expect(() => SubjectIdSchema.parse(emojiId)).not.toThrow();
    // 1101 code points is still rejected.
    expect(() => SubjectIdSchema.parse("team:" + "😀".repeat(1100) + "x")).toThrow();
  });
});

describe("hasFloatRepetitionsLiteral lexical guard (review 1, round 3)", () => {
  it("flags float spellings behind plain and escaped key names", () => {
    const floats = [
      '{"repetitions": 3.0}',
      '{"repetitions" :3.00}',
      '{"repetitions": 3e0}',
      '{"repetitions": 1.0E2}',
      '{"repetitions": -0.0}',
      // Escaped keys parse to `repetitions`; a literal regex never matches.
      '{"repetitio\\u006es": 3.0}',
      '{"\\u0072epetitions": 1.5}',
      '{"re\\u0070etitions": 3e0}',
      // Nested occurrences count too.
      '{"a": null, "prompt": "x", "nested": {"repetitions": 2.5}}',
    ];
    for (const raw of floats) {
      expect(hasFloatRepetitionsLiteral(raw), raw).toBe(true);
    }
  });

  it("does not flag integer spellings, other keys, or text inside string values", () => {
    const clean = [
      '{"repetitions": 3}',
      '{"repetitions": 1}',
      '{"repetitio\\u006es": 3}',
      '{"repetitions": "3.0"}', // string value, not a number token
      '{"other": 3.0}',
      // The snippet inside the prompt value is data, not a member key.
      '{"a": null, "prompt": "never write \\"repetitions\\":3.0 in the prompt"}',
      "",
      "{}",
      "not json",
    ];
    for (const raw of clean) {
      expect(hasFloatRepetitionsLiteral(raw), raw).toBe(false);
    }
  });
});

describe("request fields are strictly required and typed (review 7)", () => {
  it("rejects a missing side — null must be explicit", () => {
    expect(() => QuickCompareRequestSchema.parse({ b: "team:demo", prompt: "hi" })).toThrow();
    expect(() => QuickCompareRequestSchema.parse({ a: "team:demo", prompt: "hi" })).toThrow();
  });

  it("rejects boolean and non-integer repetitions like the Python model", () => {
    expect(() =>
      QuickCompareRequestSchema.parse({ a: null, b: "team:demo", prompt: "hi", repetitions: true }),
    ).toThrow();
    expect(() =>
      QuickCompareRequestSchema.parse({ a: null, b: "team:demo", prompt: "hi", repetitions: "1" }),
    ).toThrow();
  });
});

describe("prompt cap counts UTF-8 bytes, not characters", () => {
  it("rejects a prompt over the byte cap with fewer characters", () => {
    const prompt = "€".repeat(Math.floor(QUICK_PROMPT_MAX_BYTES / 3) + 1);
    expect(prompt.length).toBeLessThan(QUICK_PROMPT_MAX_BYTES);
    expect(promptIssue(prompt)).toContain("prompt too long");
  });

  it("accepts a prompt exactly at the byte cap and rejects blank text", () => {
    expect(promptIssue("a".repeat(QUICK_PROMPT_MAX_BYTES))).toBeNull();
    expect(promptIssue("hi")).toBeNull();
  });

  it("distinguishes the blank and too-long messages, matching Python (review 8)", () => {
    expect(promptIssue("   \n ")).toBe(PROMPT_BLANK_MESSAGE);
    expect(promptIssue("€".repeat(QUICK_PROMPT_MAX_BYTES))).toBe(PROMPT_TOO_LONG_MESSAGE);
    expect(PROMPT_BLANK_MESSAGE).toBe("prompt must not be blank");
    expect(PROMPT_TOO_LONG_MESSAGE).toBe(
      `prompt too long (max ${QUICK_PROMPT_MAX_BYTES} UTF-8 bytes)`,
    );
    // The schema surfaces the same two messages, not a generic "invalid prompt".
    const blank = QuickCompareRequestSchema.safeParse({ a: null, b: "team:demo", prompt: "  " });
    expect(
      blank.success ? null : blank.error.issues.map((issue) => issue.message),
    ).toContain(PROMPT_BLANK_MESSAGE);
    const tooLong = QuickCompareRequestSchema.safeParse({
      a: null,
      b: "team:demo",
      prompt: "€".repeat(QUICK_PROMPT_MAX_BYTES),
    });
    expect(
      tooLong.success ? null : tooLong.error.issues.map((issue) => issue.message),
    ).toContain(PROMPT_TOO_LONG_MESSAGE);
  });
});

describe("canSubmit branches", () => {
  const ready = { subjects: { status: "ready" as const, listing: makeListing() } };

  it("blocks while loading, on listing error, both-none, bad prompt, and in flight", () => {
    expect(canSubmit({ ...ready, a: null, b: "team:demo", prompt: "x", submit: "idle" }).ok).toBe(true);
    expect(
      canSubmit({ subjects: { status: "loading" }, a: "team:demo", b: null, prompt: "x", submit: "idle" }),
    ).toEqual({ ok: false, reason: "loading subjects…" });
    expect(
      canSubmit({
        subjects: { status: "error", message: "boom" },
        a: "team:demo",
        b: null,
        prompt: "x",
        submit: "idle",
      }),
    ).toEqual({ ok: false, reason: "boom" });
    const bothNone = canSubmit({ ...ready, a: null, b: null, prompt: "x", submit: "idle" });
    expect(bothNone).toEqual({ ok: false, reason: BOTH_NONE_MESSAGE });
    const blank = canSubmit({ ...ready, a: null, b: "team:demo", prompt: "  ", submit: "idle" });
    expect(blank.ok).toBe(false);
    expect(blank.reason).toContain("blank");
    const inFlight = canSubmit({ ...ready, a: null, b: "team:demo", prompt: "x", submit: "submitting" });
    expect(inFlight).toEqual({ ok: false, reason: null });
  });
});

describe("reconcileSelection after a listing refresh", () => {
  it("resets vanished ids and keeps known ones", () => {
    const listing = makeListing();
    expect(reconcileSelection(listing, "team:demo", "team:demo")).toEqual({
      a: "team:demo",
      b: "team:demo",
      changed: false,
    });
    expect(reconcileSelection(listing, "team:gone", "team:demo")).toEqual({
      a: null,
      b: "team:demo",
      changed: true,
    });
    expect(reconcileSelection(listing, null, null)).toEqual({ a: null, b: null, changed: false });
  });
});

describe("toRequestBody emits exactly the browser inputs", () => {
  it("never carries derived state or extra keys", () => {
    expect(toRequestBody({ a: "team:demo", b: null, prompt: "hi" })).toEqual({
      a: "team:demo",
      b: null,
      prompt: "hi",
    });
    expect(Object.keys(toRequestBody({ a: null, b: "team:demo", prompt: "p" })).sort()).toEqual([
      "a",
      "b",
      "prompt",
    ]);
  });

  it("maps the run-3-times switch onto the request body (GRO-1066, R13)", () => {
    // Unchecked or explicit 1: no repetitions key — the default request
    // shape stays byte-identical to a single run.
    expect("repetitions" in toRequestBody({ a: null, b: "team:demo", prompt: "p" })).toBe(false);
    expect(
      "repetitions" in toRequestBody({ a: null, b: "team:demo", prompt: "p", repetitions: 1 }),
    ).toBe(false);
    // Checked: the body carries 3.
    expect(toRequestBody({ a: null, b: "team:demo", prompt: "p", repetitions: 3 })).toEqual({
      a: null,
      b: "team:demo",
      prompt: "p",
      repetitions: 3,
    });
  });
});

describe("QuickCompareResultSchema position semantics (review round 3)", () => {
  const base = {
    workspace_id: "ws-20260929T000000Z-abcdef01",
    job_id: "job-20260929T000000Z-5e6f7a8b",
    status: "queued",
  };

  it("accepts position 0 — an already-picked-up job is not a failure", () => {
    expect(() => QuickCompareResultSchema.parse({ ...base, position: 0 })).not.toThrow();
    expect(() => QuickCompareResultSchema.parse({ ...base, position: null })).not.toThrow();
    expect(() => QuickCompareResultSchema.parse({ ...base, position: 3 })).not.toThrow();
  });

  it("still rejects negative or fractional positions", () => {
    expect(() => QuickCompareResultSchema.parse({ ...base, position: -1 })).toThrow();
    expect(() => QuickCompareResultSchema.parse({ ...base, position: 1.5 })).toThrow();
  });
});

describe("listing boundaries the form depends on (golden, R30)", () => {
  it("parses the GRO-1063 golden fixture", () => {
    const parsed = SubjectListingSchema.parse(JSON.parse(fs.readFileSync(GOLDEN_PATH, "utf-8")));
    expect(parsed.skipped.length).toBeGreaterThan(0);
  });

  it("accepts 500 skipped entries and rejects 501", () => {
    const skip = { alias: "team", relative_path: "linked", reason: "symlink" as const };
    expect(() => SubjectListingSchema.parse(makeListing({ skipped: Array(500).fill(skip) }))).not.toThrow();
    expect(() => SubjectListingSchema.parse(makeListing({ skipped: Array(501).fill(skip) }))).toThrow();
  });

  it("requires skipped_truncated and treats it independently from truncated", () => {
    const { skipped_truncated: _removed, ...withoutFlag } = makeListing();
    void _removed;
    expect(() => SubjectListingSchema.parse(withoutFlag)).toThrow();
    expect(() =>
      SubjectListingSchema.parse(makeListing({ skipped_truncated: true, truncated: false })),
    ).not.toThrow();
    expect(() =>
      SubjectListingSchema.parse(makeListing({ skipped_truncated: false, truncated: true })),
    ).not.toThrow();
  });

  it("refuses extra fields, absolute paths, and unknown skip reasons", () => {
    expect(() =>
      SubjectListingSchema.parse(makeListing({ extra: 1 } as unknown as Partial<SubjectListing>)),
    ).toThrow();
    expect(() =>
      SubjectListingSchema.parse(
        makeListing({
          skipped: [{ alias: "team", relative_path: "/abs", reason: "symlink" }],
        }),
      ),
    ).toThrow();
    expect(() =>
      SubjectListingSchema.parse(
        makeListing({
          skipped: [{ alias: "team", relative_path: "x", reason: "evil" as never }],
        }),
      ),
    ).toThrow();
  });
});

describe("tool tiers (GRO-1239)", () => {
  const ready = {
    subjects: { status: "ready" as const, listing: {} as never },
    prompt: "x",
    submit: "idle" as const,
  };

  it("keeps the edit/edit request body exactly as before", () => {
    const body = toRequestBody({
      a: "team:demo",
      b: null,
      prompt: "p",
      aTools: "edit",
      bTools: "edit",
      confirmTools: true,
      confirmUnsandboxed: true,
    });
    expect(Object.keys(body).sort()).toEqual(["a", "b", "prompt"]);
  });

  it("emits tiers and confirmations only when a side is above edit", () => {
    expect(
      toRequestBody({ a: null, b: "team:demo", prompt: "p", aTools: "edit", bTools: "web", confirmTools: true }),
    ).toEqual({ a: null, b: "team:demo", prompt: "p", a_tools: "edit", b_tools: "web", confirm_tools: true });
    expect(
      toRequestBody({
        a: "team:demo", b: "team:demo", prompt: "p", aTools: "shell", bTools: "edit",
        confirmTools: true, confirmUnsandboxed: true,
      }),
    ).toMatchObject({ confirm_unsandboxed: true });
    // The unsandboxed flag never rides along on a web-only request.
    expect(
      "confirm_unsandboxed" in
        toRequestBody({
          a: "team:demo", b: "team:demo", prompt: "p", aTools: "web", bTools: "edit",
          confirmTools: true, confirmUnsandboxed: true,
        }),
    ).toBe(false);
  });

  it("mirrors the server rules in the request schema", () => {
    const parse = (v: unknown) => QuickCompareRequestSchema.safeParse(v);
    const base = { a: "team:x", b: "team:x", prompt: "p" };
    expect(parse(base).success).toBe(true);
    expect(parse({ ...base, a_tools: "web", confirm_tools: true }).success).toBe(true);
    expect(parse({ ...base, a_tools: "web" }).success).toBe(false); // no confirmation
    expect(parse({ ...base, a_tools: "root", confirm_tools: true }).success).toBe(false);
    expect(parse({ ...base, a_tools: "web", confirm_tools: "true" }).success).toBe(false);
    expect(parse({ a: "team:x", b: "team:y", prompt: "p", a_tools: "web", confirm_tools: true }).success).toBe(false);
    expect(parse({ a: null, b: null, prompt: "p" }).success).toBe(false);
    expect(parse({ a: null, b: null, prompt: "p", b_tools: "web", confirm_tools: true }).success).toBe(true);
    expect(parse({ ...base, extra: 1 }).success).toBe(false);
  });

  it("canSubmit enforces cap, confirmations and the one-difference rule", () => {
    const withTools = { ...ready, a: "team:x", b: "team:x" };
    expect(canSubmit({ ...withTools, bTools: "web", maxTools: "edit", confirmTools: true }).ok).toBe(false);
    expect(canSubmit({ ...withTools, bTools: "web", maxTools: "web" }).ok).toBe(false);
    expect(canSubmit({ ...withTools, bTools: "web", maxTools: "web", confirmTools: true }).ok).toBe(true);
    expect(
      canSubmit({ ...withTools, bTools: "shell", maxTools: "shell", sandboxAvailable: false, confirmTools: true }).ok,
    ).toBe(false);
    expect(
      canSubmit({
        ...withTools, bTools: "shell", maxTools: "shell", sandboxAvailable: false,
        confirmTools: true, confirmUnsandboxed: true,
      }).ok,
    ).toBe(true);
    expect(
      canSubmit({ ...ready, a: "team:x", b: "team:y", bTools: "web", maxTools: "web", confirmTools: true }).reason,
    ).toBe(TWO_DIMENSIONS_MESSAGE);
    expect(canSubmit({ ...ready, a: null, b: null, bTools: "web", maxTools: "web", confirmTools: true }).ok).toBe(true);
  });

  it("reads column tiers and tier caveats from a run", () => {
    const run = {
      results: [
        { cell_id: "c1", configuration_id: "a" },
        { cell_id: "c2", configuration_id: "b" },
      ],
      evidence: [
        { kind: "tool_permissions", cell_id: "c1", metadata: { tier: "edit" } },
        { kind: "tool_permissions", cell_id: "c2", metadata: { tier: "web" } },
        { kind: "other", cell_id: "c2", metadata: { tier: "shell" } },
      ],
    };
    expect(columnTiersFromRun(run)).toEqual([
      { configurationId: "a", tier: "edit" },
      { configurationId: "b", tier: "web" },
    ]);
    expect(columnTiersFromRun({ results: [], evidence: [] })).toEqual([]);
    expect(
      toolPermissionCaveats(["low_sample", "tool_permissions:web: WebFetch can reach internal addresses"]),
    ).toEqual(["WebFetch can reach internal addresses"]);
  });
});
