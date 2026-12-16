import type { CostMetric } from "@/lib/schema";

/**
 * Harness whose self-reported amount is a nominal value under a subscription
 * (architecture.md Part II section 5.4.2). Keyed by reporter, not by source.
 */
export const NOMINAL_COST_REPORTER = "claude-code";

export function isNominalCostReporter(reporter: string | null | undefined): boolean {
  return reporter === NOMINAL_COST_REPORTER;
}

/** How a cost total is shown: a partial sum is never shown as complete. */
export type CostTotalView =
  | { kind: "unavailable"; source: string }
  | { kind: "complete"; amount: number; source: string; reporter: string | null }
  | {
      kind: "partial";
      amount: number;
      covered: number;
      total: number;
      source: string;
      reporter: string | null;
    };

export function costTotalView(cost: CostMetric | null | undefined): CostTotalView {
  if (!cost || cost.amount === null || cost.amount === undefined) {
    return { kind: "unavailable", source: cost?.source ?? "unavailable" };
  }
  const { covered_cells: covered, total_cells: total } = cost;
  // Null coverage = a total written before coverage existed: shown as before.
  if (covered !== null && total !== null && covered < total) {
    return { kind: "partial", amount: cost.amount, covered, total, source: cost.source, reporter: cost.reporter };
  }
  return { kind: "complete", amount: cost.amount, source: cost.source, reporter: cost.reporter };
}

/** Plain-English text for the legacy (English-only) pages. */
export function formatCostTotal(cost: CostMetric | null | undefined): string {
  const view = costTotalView(cost);
  if (view.kind === "unavailable") return "Cost data unavailable";
  const amount = `$${view.amount.toFixed(4)}`;
  return view.kind === "partial" ? `at least ${amount} (${view.covered}/${view.total} cells)` : amount;
}

export const NOMINAL_COST_LABEL = "Nominal value";
export const NOMINAL_COST_TITLE =
  "Claude Code self-reported cost; under a subscription it may be a nominal value, not a bill.";
