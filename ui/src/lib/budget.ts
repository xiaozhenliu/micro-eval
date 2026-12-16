import type { Run } from "@/lib/schema";
import { BudgetSpecSchema } from "@/lib/schema";

/** Facts of a run whose scheduling stopped on `budget_usd` (architecture.md section 5.4.2). */
export interface BudgetStop {
  /** Planned cells that never ran, in plan order. */
  notExecuted: string[];
  total: number;
  /** The configured cap, or null when the stored contract does not carry one. */
  budgetUsd: number | null;
}

/** The budget stop of a run, or null when it did not stop on its budget. */
export function budgetStop(run: Run): BudgetStop | null {
  if (run.stop_reason !== "budget_exceeded") return null;
  const executed = new Set(run.results.map((result) => result.cell_id));
  const contract = run.evaluation_contract;
  const budget = contract ? BudgetSpecSchema.safeParse(contract.budget) : null;
  return {
    notExecuted: run.cells.filter((cell) => !executed.has(cell)),
    total: run.cells.length,
    budgetUsd: budget?.success ? budget.data.budget_usd : null,
  };
}
