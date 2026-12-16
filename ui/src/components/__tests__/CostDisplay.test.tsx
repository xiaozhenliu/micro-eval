/**
 * GRO-1290: cost totals carry coverage ("at least", never a partial sum shown
 * as complete) and Claude Code self-reported cost carries the nominal-value
 * note, on the review cost panel and on the blind compare sides. The /proto
 * variants are covered in prototype/__tests__/ProtoCostDisplay.test.tsx.
 */

import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { BlindCompare } from "../BlindCompare";
import { CostPanel } from "../CostPanel";
import { CostMetricSchema, DecisionReportSchema, TraceRefSchema } from "@/lib/schema";
import { MEMBER_NAME_KEY } from "@/lib/member-identity";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: () => {}, replace: () => {}, prefetch: () => {} }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => "/proto",
}));

function stats(total_cost: Record<string, unknown>) {
  return {
    schema_version: "1.0",
    n_cells: 2,
    n_successful: 2,
    pass_rate: 1,
    pass_at_k: null,
    pass_hat_k: null,
    mean_latency_ms: 1000,
    median_latency_ms: 1000,
    total_cost,
    denominator_policy: "include_failed",
    caveats: [],
  };
}

function decision(base: Record<string, unknown>, cand: Record<string, unknown>, runTotal: Record<string, unknown>) {
  return DecisionReportSchema.parse({
    schema_version: "1.0",
    verdict: "improved",
    aggregation: {
      schema_version: "1.0",
      per_configuration: { base: stats(base), cand: stats(cand) },
      total_cost: runTotal,
    },
  });
}

const REPORTED = { amount: 0.0123, source: "agent_reported", reporter: "claude-code" };
const PARTIAL = decision(
  { ...REPORTED, covered_cells: 2, total_cells: 2 },
  { amount: null, source: "unavailable", covered_cells: 0, total_cells: 2 },
  { ...REPORTED, covered_cells: 2, total_cells: 4 },
);

afterEach(cleanup);

describe("CostPanel", () => {
  it("shows per-column cost, the nominal note and a run total that says 'at least' when partial", () => {
    render(<CostPanel decision={PARTIAL} />);
    expect(screen.getAllByText(/\$0\.0123/).length).toBeGreaterThan(0);
    const total = screen.getByTestId("run-cost-total");
    expect(total.textContent).toContain("at least $0.0123 (2/4 cells)");
    const notes = screen.getAllByTestId("nominal-cost-note");
    expect(notes.length).toBe(2);
    expect(notes[0].getAttribute("title")).toMatch(/nominal value, not a bill/);
    expect(screen.getByText("Cost data unavailable")).toBeTruthy();
  });

  it("does not say 'at least' for a complete total and omits the note for other reporters", () => {
    const complete = decision(
      { amount: 0.5, source: "langfuse_cost", covered_cells: 2, total_cells: 2 },
      { amount: 0.5, source: "langfuse_cost", covered_cells: 2, total_cells: 2 },
      { amount: 1, source: "langfuse_cost", covered_cells: 4, total_cells: 4 },
    );
    render(<CostPanel decision={complete} />);
    expect(document.body.textContent).not.toContain("at least");
    expect(screen.queryByTestId("nominal-cost-note")).toBeNull();
  });
});

describe("BlindCompare", () => {
  it("shows a self-reported side cost with the nominal note and none for other sources", async () => {
    const store = new Map<string, string>([[MEMBER_NAME_KEY, "alice"]]);
    Object.defineProperty(window, "localStorage", {
      configurable: true,
      value: {
        getItem: (key: string) => store.get(key) ?? null,
        setItem: (key: string, value: string) => void store.set(key, value),
        removeItem: (key: string) => void store.delete(key),
      },
    });
    const side = (cost: unknown) => ({
      status: "pass", text: "answer", text_source: "output", truncated: false, original_bytes: 6, cost,
    });
    const view = {
      schema_version: "1.0",
      state: "blind",
      total_pairs: 1,
      voted_pairs: 0,
      skipped_pairs: 0,
      pairs: [{
        pair_id: "pair-0000000000000001", index: 1, task_id: "t", repetition: 1, voted: false,
        blocked: false, my_vote: null,
        left: side({ amount: 0.0123, currency: "USD", source: "agent_reported", reporter: "claude-code" }),
        right: side({ amount: 0.5, currency: "USD", source: "langfuse_cost" }),
      }],
      reveal: null,
    };
    (globalThis as { fetch: unknown }).fetch = vi.fn(async () => ({
      ok: true, status: 200, json: async () => view,
    }));
    render(<BlindCompare workspaceId="ws" runId="run" advancedSlot={null} />);
    await waitFor(() => screen.getByText(/\$0\.0123 \(agent_reported\)/));
    expect(screen.getAllByTestId("nominal-cost-note")).toHaveLength(1);
    expect(document.body.textContent).toContain("$0.5000 (langfuse_cost)");
  });
});

describe("cost schemas", () => {
  it("parses old cost records that have no reporter or coverage", () => {
    const cost = CostMetricSchema.parse({ amount: 1, currency: "USD", source: "langfuse_cost" });
    expect(cost.reporter).toBeNull();
    expect(cost.covered_cells).toBeNull();
    const trace = TraceRefSchema.parse({ trace_id: "t", provider: "process" });
    expect(trace.cost_sources).toEqual([]);
  });
});
