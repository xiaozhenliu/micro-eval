import { describe, it, expect } from "vitest";
import {
  FailureTagsSchema, aggregateFailureTags, collectKnownTags, parseTagInput, validateTagInput,
} from "../failure-tags";
import { EvaluationResultSchema } from "../schema";

const base = { evaluation_id: "e1", cell_id: "c1", evaluator: "x" };

describe("FailureTagsSchema (mirrors Python normalize_failure_tags)", () => {
  it("defaults to [] and de-duplicates keeping order", () => {
    expect(FailureTagsSchema.parse(undefined)).toEqual([]);
    expect(FailureTagsSchema.parse(["b", "a", "b"])).toEqual(["b", "a"]);
  });

  it.each(["", "Upper", "-lead", "_lead", "a b", "a".repeat(41), "<b>", "a.b"])("rejects %j", (bad) => {
    expect(FailureTagsSchema.safeParse(["ok", bad]).success).toBe(false);
  });

  it("accepts boundary values and caps distinct tags at 10", () => {
    expect(FailureTagsSchema.safeParse(["a".repeat(40), "0", "a_b-c"]).success).toBe(true);
    const ten = Array.from({ length: 10 }, (_, i) => `t${i}`);
    expect(FailureTagsSchema.safeParse(ten).success).toBe(true);
    expect(FailureTagsSchema.safeParse([...ten, "t10"]).success).toBe(false);
    expect(FailureTagsSchema.safeParse([...ten, ...ten]).success).toBe(true);
  });

  it("issue messages never contain the tag text", () => {
    const result = FailureTagsSchema.safeParse(["<script>alert(1)</script>"]);
    expect(JSON.stringify(result.error?.issues)).not.toContain("script");
  });
});

describe("tag input parsing", () => {
  it("splits on commas and whitespace and validates", () => {
    expect(parseTagInput(" a,b  c,,a ")).toEqual(["a", "b", "c"]);
    expect(validateTagInput("a, B").error).toMatch(/#2/);
    expect(validateTagInput("a, b").error).toBeNull();
    expect(validateTagInput(Array.from({ length: 11 }, (_, i) => `t${i}`).join(",")).error).toMatch(/at most 10/);
  });
});

describe("EvaluationResult failure_tags", () => {
  it("old results without the field still parse with []", () => {
    expect(EvaluationResultSchema.parse(base).failure_tags).toEqual([]);
  });

  it("accepts tags on human results only", () => {
    expect(EvaluationResultSchema.safeParse({ ...base, evaluator_type: "human", failure_tags: ["x"] }).success).toBe(true);
    for (const kind of ["validator", "llm_judge", "conversational_judge"]) {
      expect(EvaluationResultSchema.safeParse({ ...base, evaluator_type: kind, failure_tags: ["x"] }).success).toBe(false);
    }
  });

  it("rejects an invalid tag", () => {
    expect(EvaluationResultSchema.safeParse({ ...base, evaluator_type: "human", failure_tags: ["BAD"] }).success).toBe(false);
  });
});

describe("aggregation", () => {
  const results = [
    { cell_id: "a", configuration_id: "base" },
    { cell_id: "b", configuration_id: "cand" },
    { cell_id: "c", configuration_id: "cand" },
  ];
  it("uses the last human result per cell and counts cells, not records", () => {
    const evaluations = [
      { cell_id: "a", evaluator_type: "human", failure_tags: ["old"] },
      { cell_id: "a", evaluator_type: "human", failure_tags: ["new"] },
      { cell_id: "a", evaluator_type: "validator", failure_tags: [] },
      { cell_id: "b", evaluator_type: "human", failure_tags: ["x", "x"] },
      { cell_id: "c", evaluator_type: "human", failure_tags: ["x"] },
    ];
    const summary = aggregateFailureTags(results, evaluations);
    expect(summary.base).toEqual({ reviewedCells: 1, counts: { new: 1 } });
    expect(summary.cand).toEqual({ reviewedCells: 2, counts: { x: 2 } });
  });

  it("counts tags named like Object properties as numbers", () => {
    const summary = aggregateFailureTags(results, [
      { cell_id: "a", evaluator_type: "human", failure_tags: ["constructor"] },
    ]);
    expect(summary.base.counts.constructor).toBe(1);
    expect(Object.entries(summary.base.counts)).toEqual([["constructor", 1]]);
  });

  it("summarizes a column whose id is named like an Object property", () => {
    const summary = aggregateFailureTags(
      [{ cell_id: "a", configuration_id: "constructor" }],
      [{ cell_id: "a", evaluator_type: "human", failure_tags: ["x"] }],
    );
    expect(summary.constructor).toEqual({ reviewedCells: 1, counts: { x: 1 } });
  });

  it("collects known tags from human results only, sorted", () => {
    expect(
      collectKnownTags([
        { cell_id: "a", evaluator_type: "human", failure_tags: ["b", "a"] },
        { cell_id: "a", evaluator_type: "validator", failure_tags: ["z"] },
      ]),
    ).toEqual(["a", "b"]);
  });
});
