/** ComparisonTable failure tag counts (GRO-1283). */
import { describe, it, expect, afterEach } from "vitest";
import { render, screen, cleanup, within } from "@testing-library/react";
import { ComparisonTable } from "../ComparisonTable";
import type { CellResult, EvaluationResult } from "@/lib/schema";

function cellResult(cellId: string, configuration: string, task: string): CellResult {
  return {
    cell_id: cellId, task_id: task, configuration_id: configuration, repetition: 1,
    status: "fail", pass_fail: "fail", score: 0, latency_s: 1, snapshot_gate_result: { status: "pass" },
  } as unknown as CellResult;
}

function human(cellId: string, tags: string[], n: number): EvaluationResult {
  return {
    evaluation_id: `${cellId}::human::${n}`, cell_id: cellId, evaluator_type: "human", evaluator: "xz",
    failure_tags: tags,
  } as unknown as EvaluationResult;
}

const results = [
  cellResult("a1", "base", "t1"),
  cellResult("a2", "base", "t2"),
  cellResult("b1", "cand", "t1"),
  cellResult("b2", "cand", "t2"),
];

afterEach(cleanup);

function columnCounts(): Record<string, string> {
  const out: Record<string, string> = {};
  for (const el of screen.queryAllByTestId("failure-tag-counts")) {
    out[el.closest("th")!.firstElementChild!.textContent!] = el.textContent!;
  }
  return out;
}

describe("ComparisonTable failure tag counts", () => {
  it("counts tags per column with the reviewed-cell denominator", () => {
    render(
      <ComparisonTable
        tasks={["t1", "t2"]}
        configurations={["base", "cand"]}
        results={results}
        evaluations={[
          human("a1", ["wrong-format", "slow"], 1),
          human("a2", ["wrong-format"], 2),
          human("b1", ["slow"], 3),
        ]}
      />,
    );
    const counts = columnCounts();
    expect(counts.base).toContain("2 reviewed");
    expect(counts.base).toContain("wrong-format 2");
    expect(counts.base).toContain("slow 1");
    expect(counts.cand).toContain("1 reviewed");
    expect(counts.cand).toContain("slow 1");
    expect(counts.cand).not.toContain("wrong-format");
  });

  it("counts only the last human review of a cell", () => {
    render(
      <ComparisonTable
        tasks={["t1", "t2"]}
        configurations={["base", "cand"]}
        results={results}
        evaluations={[human("a1", ["old-tag"], 1), human("a1", ["new-tag"], 2), human("b1", ["x"], 3), human("b1", [], 4)]}
      />,
    );
    const counts = columnCounts();
    expect(counts.base).toContain("new-tag 1");
    expect(counts.base).not.toContain("old-tag");
    // The later untagged review clears the earlier tag, so cand shows no counts at all.
    expect(counts.cand).toBeUndefined();
  });

  it("ignores non-human evaluations and shows nothing when no tags exist", () => {
    render(
      <ComparisonTable
        tasks={["t1"]}
        configurations={["base"]}
        results={results}
        evaluations={[{ evaluation_id: "v", cell_id: "a1", evaluator_type: "validator", failure_tags: [] } as unknown as EvaluationResult]}
      />,
    );
    expect(screen.queryByTestId("failure-tag-counts")).toBeNull();
  });

  it("renders tags containing HTML characters as plain text", () => {
    // Old or hand-edited data must still never be interpreted as markup.
    render(
      <ComparisonTable
        tasks={["t1"]}
        configurations={["base"]}
        results={results}
        evaluations={[human("a1", ["<img src=x onerror=alert(1)>", "**bold**"], 1)]}
      />,
    );
    const box = screen.getByTestId("failure-tag-counts");
    expect(box.querySelector("img")).toBeNull();
    expect(box.querySelector("strong")).toBeNull();
    expect(within(box).getByText("<img src=x onerror=alert(1)>")).toBeTruthy();
    expect(within(box).getByText("**bold**")).toBeTruthy();
  });
});
