// GRO-1294: the legacy run page notice and the legacy matrix show the stop
// reason and the not-executed cells.
import { describe, it, expect, afterEach } from "vitest";
import { render, screen, cleanup } from "@testing-library/react";
import fs from "node:fs";
import path from "node:path";
import { BudgetStopNotice } from "../BudgetStopNotice";
import { ComparisonTable } from "../ComparisonTable";
import { RunSchema } from "@/lib/schema";

const GOLDEN = path.resolve(__dirname, "../../../../tests/contract/golden/run-budget-stopped.json");
const run = RunSchema.parse(JSON.parse(fs.readFileSync(GOLDEN, "utf-8")));

afterEach(cleanup);

describe("BudgetStopNotice", () => {
  it("shows the reason, the cap, the count and every not-executed cell", () => {
    render(<BudgetStopNotice run={run} />);
    expect(screen.getByText(/Stopped: budget reached \(\$1\.00\)/)).toBeTruthy();
    expect(screen.getByText("3/6 cells not executed")).toBeTruthy();
    for (const cell of ["cell-4", "cell-5", "cell-6"]) expect(screen.getByText(cell)).toBeTruthy();
  });

  it("renders nothing for a run that did not stop on its budget", () => {
    const { container } = render(<BudgetStopNotice run={{ ...run, stop_reason: null }} />);
    expect(container.innerHTML).toBe("");
  });
});

describe("ComparisonTable", () => {
  it("marks a coordinate without results as stopped by budget only when the run was", () => {
    const props = { tasks: ["t"], configurations: ["base"], results: [] };
    const stopped = render(<ComparisonTable {...props} stoppedByBudget />);
    expect(stopped.container.textContent).toContain("stopped: budget");
    cleanup();
    const normal = render(<ComparisonTable {...props} />);
    expect(normal.container.textContent).not.toContain("stopped: budget");
  });
});
