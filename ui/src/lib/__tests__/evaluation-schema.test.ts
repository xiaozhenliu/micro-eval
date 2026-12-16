/**
 * Cross-language validation parity for EvaluationResult (issue #6).
 *
 * Python EvaluationResult enforces, via a model validator, that a pass/fail
 * verdict must carry at least one evidence reference
 * (test_pass_fail_evaluation_requires_evidence_refs in
 * tests/unit/test_canonical_models.py). The zod schema previously only mirrored
 * the pass_fail enum, not this cross-field rule, so the UI would silently accept
 * an evidence-less pass/fail evaluation that the Python side rejects.
 */

import { describe, it, expect } from "vitest";
import { EvaluationResultSchema } from "../schema";

const base = {
  evaluation_id: "e1",
  cell_id: "c1",
  evaluator: "human",
};

describe("EvaluationResult: pass_fail requires evidence_refs (#6)", () => {
  it("rejects a pass verdict with no evidence_refs (mirrors Python)", () => {
    const result = EvaluationResultSchema.safeParse({ ...base, pass_fail: "pass" });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues.some((issue) => issue.path.includes("evidence_refs"))).toBe(true);
    }
  });

  it("rejects a fail verdict with empty evidence_refs", () => {
    const result = EvaluationResultSchema.safeParse({ ...base, pass_fail: "fail", evidence_refs: [] });
    expect(result.success).toBe(false);
  });

  it("accepts a pass verdict backed by evidence_refs", () => {
    const result = EvaluationResultSchema.safeParse({
      ...base,
      pass_fail: "pass",
      evidence_refs: ["c1::evidence::process"],
    });
    expect(result.success).toBe(true);
  });

  it("accepts a null verdict with no evidence_refs", () => {
    const result = EvaluationResultSchema.safeParse({ ...base, pass_fail: null });
    expect(result.success).toBe(true);
  });
});

describe("EvaluationResult: relaxed evaluator_meta (R1)", () => {
  it("accepts one level of nested scalar dicts (pairwise_vote, R27)", () => {
    const result = EvaluationResultSchema.safeParse({
      ...base,
      evaluator_type: "human",
      pass_fail: "pass",
      evidence_refs: ["c1::evidence::human"],
      evaluator_meta: {
        pairwise_vote: {
          schema_version: "1.0",
          pair_id: "pair-0123456789abcdef",
          winner_configuration_id: "a",
          same: false,
          left_configuration_id: "a",
          right_configuration_id: "b",
          winner_slot: "left",
          slot: "right",
        },
      },
    });
    expect(result.success).toBe(true);
  });

  it("still accepts flat scalar meta and keeps it unchanged", () => {
    const result = EvaluationResultSchema.safeParse({
      ...base,
      evaluator_meta: { model: "gpt-4o-mini", temperature: 0.0 },
    });
    expect(result.success).toBe(true);
    if (result.success) {
      expect(result.data.evaluator_meta).toEqual({ model: "gpt-4o-mini", temperature: 0 });
    }
  });

  it("rejects two levels of nesting", () => {
    const result = EvaluationResultSchema.safeParse({
      ...base,
      evaluator_meta: { a: { b: { c: 1 } } },
    });
    expect(result.success).toBe(false);
  });
});
