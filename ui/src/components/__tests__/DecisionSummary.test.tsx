/**
 * ISSUE-5: Decision Surface honesty assertions.
 *
 * Two acceptance tests per Unicorn §5.8 obligations:
 * 1. not_comparable run must NOT display a winner marker.
 * 2. low_sample caveat must be visible in the rendered output.
 *
 * No snapshot tests — only targeted behavioral assertions.
 */

import { afterEach, describe, it, expect } from "vitest";
import { cleanup, render } from "@testing-library/react";
import { DecisionSummary } from "../DecisionSummary";
import type { Comparability, Run } from "@/lib/schema";

// Minimal Run factory — only fields consumed by DecisionSummary.
function makeRun(
  verdict: string,
  caveats: string[],
  perConfig: Record<
    string,
    { pass_rate: number; n_cells: number; mean_latency_ms: number; caveats: string[]; pass_at_k: Record<string, number> | null }
  >
): Run {
  return {
    schema_version: "1.0",
    id: "run-test",
    project_name: "test",
    status: "completed",
    created_at: "2026-06-12T00:00:00Z",
    completed_at: null,
    failure_reason: null,
    stop_reason: null,
    output_dir: ".micro-eval/runs",
    config_hash: "",
    tasks: [],
    configurations: [],
    cells: [],
    results: [],
    migration_warnings: [],
    same_start_snapshot: null,
    replay_canonical: null,
    artifacts: [],
    evidence: [],
    traces: [],
    evaluations: [],
    denominator_policy: "include_failed",
    execution_order: [],
    execution_seed: null,
    owner: null,
    server_context: null,
    decision: {
      schema_version: "1.0",
      decision_report_id: "run-test::decision::20260612T000000Z",
      verdict: verdict as NonNullable<Run["decision"]>["verdict"],
      confidence: "low",
      evaluation_refs: [],
      evidence_refs: [],
      caveats,
      aggregation: {
        schema_version: "1.0",
        per_configuration: Object.fromEntries(
          Object.entries(perConfig).map(([id, s]) => [
            id,
            {
              schema_version: "1.0",
              n_cells: s.n_cells,
              n_successful: s.n_cells,
              pass_rate: s.pass_rate,
              pass_at_k: s.pass_at_k ?? { "1": s.pass_rate },
              pass_hat_k: null,
              mean_latency_ms: s.mean_latency_ms,
              median_latency_ms: null,
              total_cost: null,
              denominator_policy: "include_failed" as const,
              caveats: s.caveats,
            },
          ])
        ),
      },
      comparison: null,
      recommended_action: "review evidence",
      timestamp: "20260612T000000Z",
      created_at: "20260612T000000Z",
      comparability: null,
    },
    configuration_roles: {},
    evaluation_contract: null,
  };
}

// Unmount after every test so rendered notices never leak between tests.
afterEach(cleanup);

describe("ISSUE-5: DecisionSummary honesty obligations", () => {
  it("not_comparable run does not render a winner marker", () => {
    const run = makeRun(
      "not_comparable",
      ["workspace snapshot mismatch"],
      {
        baseline: { pass_rate: 1.0, n_cells: 3, mean_latency_ms: 100, caveats: [], pass_at_k: { "1": 1.0 } },
        candidate: { pass_rate: 0.8, n_cells: 3, mean_latency_ms: 150, caveats: [], pass_at_k: { "1": 0.8 } },
      }
    );
    const { container } = render(<DecisionSummary run={run} />);

    const text = container.textContent ?? "";

    // The verdict text itself should be "not_comparable"
    expect(text).toContain("not_comparable");

    // Must NOT display winner-indicating terms
    const winnerPatterns = ["winner", "🏆", "✅ better", "best", "wins"];
    for (const pattern of winnerPatterns) {
      expect(text.toLowerCase()).not.toContain(pattern.toLowerCase());
    }
  });

  it("low_sample caveat is visible when present in configuration stats", () => {
    const run = makeRun(
      "inconclusive",
      [],
      {
        baseline: {
          pass_rate: 1.0,
          n_cells: 1,
          mean_latency_ms: 100,
          caveats: ["low_sample"],
          pass_at_k: { "1": 1.0 },
        },
      }
    );
    const { container } = render(<DecisionSummary run={run} />);

    const text = container.textContent ?? "";

    // "low sample" warning must be rendered somewhere in the component
    expect(text.toLowerCase()).toContain("low sample");
  });
});

describe("GRO-1282: per-dimension comparability notice", () => {

  const stats = {
    baseline: { pass_rate: 1.0, n_cells: 3, mean_latency_ms: 100, caveats: [], pass_at_k: { "1": 1.0 } },
  };

  function withComparability(verdict: string, comparability: Comparability | null): Run {
    const run = makeRun(verdict, [], stats);
    (run.decision as NonNullable<Run["decision"]>).comparability = comparability;
    return run;
  }

  it("names the single differing dimension", () => {
    const run = withComparability("improved", {
      schema_version: "1.0",
      status: "comparable",
      differing_dimensions: ["subject"],
      tested_dimensions: null,
    });
    const { getByTestId } = render(<DecisionSummary run={run} />);
    expect(getByTestId("comparability-notice").getAttribute("data-status")).toBe("comparable");
    expect(getByTestId("differing-dimensions").textContent).toContain("subject");
    expect(getByTestId("comparability-notice").textContent).toContain("differ in one dimension");
  });

  it("explains a not_comparable verdict with every differing dimension", () => {
    const run = withComparability("not_comparable", {
      schema_version: "1.0",
      status: "not_comparable",
      differing_dimensions: ["subject", "environment"],
      tested_dimensions: null,
    });
    const { getByTestId } = render(<DecisionSummary run={run} />);
    const notice = getByTestId("comparability-notice");
    expect(notice.getAttribute("data-status")).toBe("not_comparable");
    expect(notice.textContent).toContain("subject (skill), environment");
    expect(notice.textContent).toContain("cannot be attributed to one of them");
    expect(notice.textContent).toContain("evaluation.tested_dimensions");
  });

  it("states that an A/A comparison only shows run-to-run variance", () => {
    const run = withComparability("inconclusive", {
      schema_version: "1.0",
      status: "comparable",
      differing_dimensions: [],
      tested_dimensions: null,
    });
    const { getByTestId, queryByTestId } = render(<DecisionSummary run={run} />);
    expect(getByTestId("comparability-notice").textContent).toContain("run-to-run variance");
    expect(queryByTestId("differing-dimensions")).toBeNull();
  });

  it("explains a legacy run and renders nothing when comparability is absent", () => {
    const legacy = withComparability("improved", {
      schema_version: "1.0",
      status: "legacy",
      differing_dimensions: [],
      tested_dimensions: null,
    });
    const first = render(<DecisionSummary run={legacy} />);
    expect(first.getByTestId("comparability-notice").textContent).toContain("planned before");
    first.unmount();

    // A decision stored before the feature has no comparability; with no
    // dimension digests in the snapshot it still reads as legacy.
    const stored = render(<DecisionSummary run={withComparability("improved", null)} />);
    expect(stored.getByTestId("comparability-notice").getAttribute("data-status")).toBe("legacy");
    expect(stored.getByTestId("comparability-notice").textContent).toContain("planned before");
    stored.unmount();

    // Digests exist but no judgement was possible (roles not one baseline plus
    // one candidate): nothing to show.
    const unjudged = withComparability("improved", null);
    unjudged.same_start_snapshot = {
      dimension_digests: { a: { subject: "s".repeat(64) } },
    } as unknown as NonNullable<Run["same_start_snapshot"]>;
    const second = render(<DecisionSummary run={unjudged} />);
    expect(second.queryByTestId("comparability-notice")).toBeNull();
  });
});
