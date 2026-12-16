// GRO-1294: the run schema carries stop_reason, and the budget-stop helper reads
// the not-executed cells from the persisted run only.

import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { RunSchema } from "../schema";
import { budgetStop } from "../budget";

const GOLDEN = path.resolve(__dirname, "../../../../tests/contract/golden/run-budget-stopped.json");
const raw = JSON.parse(fs.readFileSync(GOLDEN, "utf-8"));

describe("golden: run-budget-stopped.json", () => {
  it("parses and keeps every top-level field", () => {
    const run = RunSchema.parse(raw);
    expect(Object.keys(raw).filter((key) => !(key in run))).toEqual([]);
    expect(run.status).toBe("partial");
    expect(run.stop_reason).toBe("budget_exceeded");
  });

  it("lists the not-executed cells in plan order with the cap", () => {
    const stop = budgetStop(RunSchema.parse(raw));
    expect(stop).toEqual({ notExecuted: ["cell-4", "cell-5", "cell-6"], total: 6, budgetUsd: 1 });
  });

  it("carries the budget caveats on the decision", () => {
    const run = RunSchema.parse(raw);
    expect(run.decision?.verdict).toBe("inconclusive");
    expect(run.decision?.caveats).toContain("budget_exceeded: 3/6 cells not executed");
  });
});

describe("older runs", () => {
  it("parse without stop_reason and have no budget stop", () => {
    const older = { ...raw };
    delete older.stop_reason;
    const run = RunSchema.parse(older);
    expect(run.stop_reason).toBeNull();
    expect(budgetStop(run)).toBeNull();
  });

  it("tolerate a stored contract without a usable budget", () => {
    for (const contract of [null, {}, { budget: null }, { budget: { budget_usd: null } }, { budget: ["junk"] },
      // Review round 1: values the Python BudgetSpec rejects read as "no limit".
      { budget: { budget_usd: 0 } }, { budget: { budget_usd: -1 } }]) {
      const run = RunSchema.parse({ ...raw, evaluation_contract: contract });
      expect(budgetStop(run)?.budgetUsd).toBeNull();
    }
  });

  it("rejects an unknown stop reason value", () => {
    expect(() => RunSchema.parse({ ...raw, stop_reason: "something_else" })).toThrow();
  });
});
