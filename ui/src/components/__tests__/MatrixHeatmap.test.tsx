/**
 * GRO-1292 review: a setup failure in ANY repetition of a (task, column)
 * coordinate must be visible, and it must not count in the agent pass rate.
 */

import { describe, it, expect, afterEach } from "vitest";
import { render, cleanup } from "@testing-library/react";
import { MatrixHeatmap } from "../MatrixHeatmap";
import type { CellResult } from "@/lib/schema";

function cell(repetition: number, over: Record<string, unknown>): CellResult {
  return {
    cell_id: `run::t::a::rep-${repetition}`,
    run_id: "run",
    task_id: "t",
    configuration_id: "a",
    configuration_name: "a",
    repetition,
    status: "pass",
    pass_fail: "pass",
    failure_mode: null,
    ...over,
  } as unknown as CellResult;
}

const PASS = cell(1, {});
const SETUP_FAILED = cell(2, { status: "error", pass_fail: null, failure_mode: "setup_failed" });

afterEach(cleanup);

describe("MatrixHeatmap setup failures", () => {
  it("shows a later repetition's setup failure and keeps it out of the rate", () => {
    const { container } = render(
      <MatrixHeatmap runId="run" tasks={["t"]} configurations={["a"]} results={[PASS, SETUP_FAILED]} />,
    );
    const text = container.textContent ?? "";
    expect(text).toContain("Setup failed ×1");
    expect(text).toContain("100% · 1 rep");
    expect(text).not.toContain("50%");
  });

  it("shows only the setup failure when every repetition failed setup", () => {
    const { container } = render(
      <MatrixHeatmap
        runId="run"
        tasks={["t"]}
        configurations={["a"]}
        results={[cell(1, { status: "error", pass_fail: null, failure_mode: "setup_failed" }), SETUP_FAILED]}
      />,
    );
    const text = container.textContent ?? "";
    expect(text).toContain("Setup failed (not an agent result)");
    expect(text).toContain("2/2 rep");
  });

  it("is unchanged when no repetition failed setup", () => {
    const { container } = render(
      <MatrixHeatmap runId="run" tasks={["t"]} configurations={["a"]} results={[PASS, cell(2, {})]} />,
    );
    expect(container.textContent).toContain("100% · 2 rep");
    expect(container.textContent).not.toContain("Setup failed");
  });
});
