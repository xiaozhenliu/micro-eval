/**
 * BlindCompare acceptance tests (GRO-1065): before every pair is voted the
 * DOM contains no column identity, no navigation to run/review pages, no
 * advanced slot content, and the run API is never called. The third vote
 * reveals identities, the decision summary and the advanced slot.
 */
import { describe, it, expect, beforeEach, vi, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";
import { BlindCompare } from "../BlindCompare";
import { MEMBER_NAME_KEY } from "@/lib/member-identity";

const WS = "ws-20260612T000000Z-12345678";
const RUN = "run-pairwise-fixture";

const CONFIG_A = "cfg-alpha-7f3";
const CONFIG_B = "cfg-beta-9c1";
const NAME_A = "Alpha Hidden Name";

function createMemoryStorage(): Storage {
  const store = new Map<string, string>();
  return {
    getItem: (key: string) => (store.has(key) ? store.get(key)! : null),
    setItem: (key: string, value: string) => {
      store.set(key, value);
    },
    removeItem: (key: string) => {
      store.delete(key);
    },
    clear: () => {
      store.clear();
    },
    key: (index: number) => Array.from(store.keys())[index] ?? null,
    get length() {
      return store.size;
    },
  };
}

function side(text: string) {
  return {
    status: "pass",
    text,
    text_source: "output",
    truncated: false,
    original_bytes: text.length,
    cost: null,
  };
}

function blindView(voted: number) {
  const texts = ["alpha output line", "beta output line", "third round output"];
  return {
    schema_version: "1.0",
    state: "blind",
    total_pairs: 3,
    voted_pairs: voted,
    skipped_pairs: 0,
    pairs: [0, 1, 2].map((index) => ({
      pair_id: `pair-000000000000000${index + 1}`,
      index: index + 1,
      task_id: "task-1",
      repetition: index + 1,
      voted: index < voted,
      blocked: false,
      my_vote: index < voted ? ("left" as const) : null,
      left: side(`left ${texts[index]}`),
      right: side(`right ${texts[index]}`),
    })),
    reveal: null,
  };
}

function revealedView() {
  const base = blindView(3);
  return {
    ...base,
    state: "revealed",
    reveal: {
      pairs: base.pairs.map((pair) => ({
        pair_id: pair.pair_id,
        left: { configuration_id: CONFIG_A, configuration_name: NAME_A, role: "baseline" },
        right: { configuration_id: CONFIG_B, configuration_name: "Beta Hidden Name", role: "candidate" },
      })),
    },
  };
}

function runSummary() {
  return {
    schema_version: "1.0",
    id: RUN,
    project_name: "pw",
    status: "completed",
    created_at: "2026-09-29T00:00:00+00:00",
    output_dir: ".micro-eval/runs",
    configurations: [CONFIG_A, CONFIG_B],
    decision: {
      schema_version: "1.0",
      decision_report_id: "",
      verdict: "improved",
      confidence: "low",
      evaluation_refs: [],
      evidence_refs: [],
      caveats: [],
      aggregation: { schema_version: "1.0", per_configuration: {} },
      comparison: null,
      recommended_action: "review",
      timestamp: "",
      created_at: "",
      comparability: null,
    },
  };
}

function installFetchSequence(responses: Array<() => unknown>) {
  let call = 0;
  const seenUrls: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input.toString();
    seenUrls.push(url);
    const responder = responses[Math.min(call, responses.length - 1)];
    call += 1;
    return (await responder()) as Response;
  });
  (globalThis as { fetch: unknown }).fetch = fetchMock;
  return { fetchMock, seenUrls };
}

/** jsdom has no fetch/Response globals; return a minimal Response stand-in. */
function json(obj: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => obj,
  } as unknown as Response;
}


/** Matches the progress <p> by prefix (its full text includes task/rep). */
function pairLine(prefix: string): HTMLElement {
  const el = Array.from(document.querySelectorAll("p")).find((node) =>
    node.textContent?.startsWith(prefix),
  );
  if (!el) throw new Error(`no progress line starting with ${prefix}`);
  return el;
}

describe("BlindCompare", () => {
  beforeEach(() => {
    Object.defineProperty(window, "localStorage", {
      value: createMemoryStorage(),
      configurable: true,
      writable: true,
    });
    window.localStorage.setItem(MEMBER_NAME_KEY, "alice");
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("renders no identity before all pairs are voted and never calls the run API", async () => {
    let current = blindView(0);
    const { seenUrls } = installFetchSequence([() => json(current)]);

    render(
      <BlindCompare
        workspaceId={WS}
        runId={RUN}
        advancedSlot={<div data-testid="advanced-slot">Advanced link placeholder</div>}
      />,
    );

    await waitFor(() => screen.getByText("Left is better"));
    const html = document.body.innerHTML;
    expect(html).not.toContain(CONFIG_A);
    expect(html).not.toContain(CONFIG_B);
    expect(html).not.toContain(NAME_A);
    expect(html).not.toContain("Advanced link placeholder");
    expect(document.body.innerHTML).toContain("Cost unavailable");
    expect(seenUrls.every((url) => url.includes("/pairwise"))).toBe(true);

    // Vote pair 1 of 3: still blind.
    fireEvent.click(screen.getByText("Left is better"));
    current = blindView(1);
    fireEvent.click(screen.getByText("Submit vote"));
    await waitFor(() => pairLine("Pair 2 of"));
    expect(document.body.innerHTML).not.toContain(CONFIG_A);
    expect(document.body.innerHTML).not.toContain("Advanced link placeholder");

    // Vote pair 2 of 3: still blind.
    fireEvent.click(screen.getByText("Right is better"));
    current = blindView(2);
    fireEvent.click(screen.getByText("Submit vote"));
    await waitFor(() => pairLine("Pair 3 of"));
    const stillBlind = document.body.innerHTML;
    expect(stillBlind).not.toContain(CONFIG_A);
    expect(stillBlind).not.toContain("run/" + RUN + "\"");
    expect(stillBlind).not.toContain("Open review");
  });

  it("reveals identities, decision summary and the advanced slot after the last vote", async () => {
    const { seenUrls } = installFetchSequence([
      () => json(blindView(2)), // initial GET: one pair left
      () => json({ schema_version: "1.0", state: "revealed", voted_pairs: 3, total_pairs: 3 }), // POST ok
      () => json(revealedView()), // GET after the last vote
      () => json(runSummary()), // run summary after reveal
    ]);

    render(
      <BlindCompare
        workspaceId={WS}
        runId={RUN}
        advancedSlot={<div data-testid="advanced-slot">Advanced link placeholder</div>}
      />,
    );

    await waitFor(() => pairLine("Pair 3 of"));
    fireEvent.click(screen.getByText("Same"));
    fireEvent.click(screen.getByText("Submit vote"));

    await waitFor(() => screen.getByTestId("blind-revealed"));
    await waitFor(() => screen.getByText("Decision"));
    const html = document.body.innerHTML;
    expect(html).toContain(CONFIG_A);
    expect(html).toContain(NAME_A);
    expect(html).toContain("Advanced link placeholder");
    expect(screen.getByText("Open run details")).toBeTruthy();
    expect(screen.getByText("Open review")).toBeTruthy();
    // The run API is only fetched after the reveal.
    expect(seenUrls.some((url) => url.endsWith(`/runs/${RUN}`))).toBe(true);
    expect(seenUrls.indexOf(`/api/workspaces/${WS}/runs/${RUN}`)).toBeGreaterThan(
      seenUrls.findIndex((url) => url.includes("/pairwise")),
    );
  });

  it("shows the differing dimensions on the reveal page and why a run is not comparable (GRO-1282)", async () => {
    const run = runSummary();
    Object.assign(run.decision, {
      verdict: "not_comparable",
      comparability: {
        schema_version: "1.0",
        status: "not_comparable",
        differing_dimensions: ["subject", "environment"],
        tested_dimensions: null,
      },
    });
    const { seenUrls } = installFetchSequence([
      () => json(blindView(2)),
      () => json({ schema_version: "1.0", state: "revealed", voted_pairs: 3, total_pairs: 3 }),
      () => json(revealedView()),
      () => json(run),
    ]);
    render(<BlindCompare workspaceId={WS} runId={RUN} />);
    await waitFor(() => pairLine("Pair 3 of"));
    // Dimensions are shown only after the reveal (the run is fetched then).
    expect(document.body.textContent).not.toContain("Differing dimensions");
    fireEvent.click(screen.getByText("Same"));
    fireEvent.click(screen.getByText("Submit vote"));
    await waitFor(() => screen.getByTestId("comparability-notice"));
    const notice = screen.getByTestId("comparability-notice");
    expect(notice.textContent).toContain("subject (skill), environment");
    expect(notice.textContent).toContain("cannot be attributed to one of them");
    expect(seenUrls.length).toBeGreaterThan(0);
  });

  it("shows each column's tool tier and the tier caveats only after the reveal (GRO-1239)", async () => {
    const run = {
      ...runSummary(),
      results: [
        { cell_id: "c1", run_id: RUN, task_id: "task-1", configuration_id: CONFIG_A, configuration_name: NAME_A, repetition: 1, status: "pass" },
        { cell_id: "c2", run_id: RUN, task_id: "task-1", configuration_id: CONFIG_B, configuration_name: "Beta Hidden Name", repetition: 1, status: "pass" },
      ],
      evidence: [
        { evidence_id: "e1", kind: "tool_permissions", summary: "tier edit", cell_id: "c1", metadata: { tier: "edit" } },
        { evidence_id: "e2", kind: "tool_permissions", summary: "tier web", cell_id: "c2", metadata: { tier: "web" } },
      ],
    };
    (run.decision as { caveats: string[] }).caveats = [
      "tool_permissions:web: WebSearch and WebFetch were allowed; WebFetch runs from the server host",
      "tool_permissions:comparison: This comparison tests tool permissions, not a skill.",
    ];
    installFetchSequence([
      () => json(blindView(2)),
      () => json({ schema_version: "1.0", state: "revealed", voted_pairs: 3, total_pairs: 3 }),
      () => json(revealedView()),
      () => json(run),
    ]);
    render(<BlindCompare workspaceId={WS} runId={RUN} />);
    await waitFor(() => pairLine("Pair 3 of"));
    expect(document.body.innerHTML).not.toContain("Tool permissions");
    fireEvent.click(screen.getByText("Same"));
    fireEvent.click(screen.getByText("Submit vote"));

    await waitFor(() => screen.getByTestId("tool-permissions"));
    const tiers = screen.getAllByTestId("column-tier").map((node) => node.textContent ?? "");
    expect(tiers[0]).toContain(CONFIG_A);
    expect(tiers[0]).toContain("edit");
    expect(tiers[1]).toContain(CONFIG_B);
    expect(tiers[1]).toContain("web");
    const caveats = screen.getByTestId("tool-caveats").textContent ?? "";
    expect(caveats).toContain("This comparison tests tool permissions, not a skill.");
    expect(caveats).not.toContain("tool_permissions:");
  });

  it("shows a default-tier note instead of the panel for a run without tier evidence", async () => {
    installFetchSequence([
      () => json(blindView(2)),
      () => json({ schema_version: "1.0", state: "revealed", voted_pairs: 3, total_pairs: 3 }),
      () => json(revealedView()),
      () => json(runSummary()),
    ]);
    render(<BlindCompare workspaceId={WS} runId={RUN} />);
    await waitFor(() => pairLine("Pair 3 of"));
    fireEvent.click(screen.getByText("Same"));
    fireEvent.click(screen.getByText("Submit vote"));
    await waitFor(() => screen.getByText("Decision"));
    expect(screen.queryByTestId("tool-permissions")).toBeNull();
    expect(screen.getByTestId("tool-permissions-default").textContent).toMatch(/No tool tier above edit was recorded/);
  });

  it("shows the read-and-vote prompt and no standalone pass label when both columns pass", async () => {
    installFetchSequence([() => json(blindView(0))]);
    render(<BlindCompare workspaceId={WS} runId={RUN} />);
    await waitFor(() => screen.getByTestId("blind-instructions"));
    expect(screen.getByTestId("blind-instructions").textContent).toBe(
      "Both columns have finished. Read the two outputs below, then vote.",
    );
    expect(screen.queryAllByTestId("side-status")).toHaveLength(0);
    expect(screen.queryByText(/^pass$/i)).toBeNull();
    expect(document.body.textContent).not.toMatch(/\bpass\b ·/);
  });

  it("labels a failed and a timed-out column and keeps the pair blind", async () => {
    const view = blindView(0);
    view.pairs[0].left = { ...view.pairs[0].left, status: "fail" };
    view.pairs[0].right = { ...view.pairs[0].right, status: "timeout" };
    installFetchSequence([() => json(view)]);
    render(<BlindCompare workspaceId={WS} runId={RUN} />);
    await waitFor(() => screen.getByTestId("blind-instructions"));
    const labels = screen.getAllByTestId("side-status").map((node) => node.textContent);
    expect(labels).toEqual(["Did not pass checks", "Timed out"]);
    expect(screen.getByTestId("blind-instructions").textContent).toMatch(/did not finish normally/);
    const html = document.body.innerHTML;
    expect(html).not.toContain(CONFIG_A);
    expect(html).not.toContain(CONFIG_B);
    expect(html).not.toContain(NAME_A);
  });

  it("labels an errored column", async () => {
    const view = blindView(0);
    view.pairs[0].right = { ...view.pairs[0].right, status: "error" };
    installFetchSequence([() => json(view)]);
    render(<BlindCompare workspaceId={WS} runId={RUN} />);
    await waitFor(() => screen.getByTestId("blind-instructions"));
    expect(screen.getAllByTestId("side-status").map((node) => node.textContent)).toEqual(["Run error"]);
  });

  it("renders a blocked pair without vote buttons (round 5, #7)", async () => {
    const blockedView = blindView(0);
    (blockedView.pairs[0] as unknown as Record<string, unknown>).blocked = true;
    installFetchSequence([() => json(blockedView)]);

    render(<BlindCompare workspaceId={WS} runId={RUN} />);
    await waitFor(() => screen.getByTestId("blocked-pair"));
    expect(screen.getByText(/damaged/i)).toBeTruthy();
    expect(screen.queryByText("Left is better")).toBeNull();
    expect(screen.queryByText("Right is better")).toBeNull();
    expect(screen.queryByText("Same")).toBeNull();
    expect(screen.queryByText("Submit vote")).toBeNull();
  });

  it("rejects an invalid member name locally without saving or requesting (round 3, #7)", async () => {
    window.localStorage.removeItem(MEMBER_NAME_KEY);
    const { fetchMock } = installFetchSequence([() => json(blindView(0))]);

    render(<BlindCompare workspaceId={WS} runId={RUN} />);
    const input = await screen.findByLabelText(/Member name/);
    fireEvent.change(input, { target: { value: "a b" } });
    fireEvent.click(screen.getByText("Save"));

    expect(await screen.findByText(/1-64 characters/)).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(window.localStorage.getItem(MEMBER_NAME_KEY)).toBe(null);
  });

  it("prompts for a member name and makes no request without one", async () => {
    window.localStorage.removeItem(MEMBER_NAME_KEY);
    const { fetchMock } = installFetchSequence([() => json(blindView(0))]);

    render(<BlindCompare workspaceId={WS} runId={RUN} />);
    await waitFor(() => screen.getByText(/Set your member name before voting/));
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("shows the unavailable reason for a non-pairwise run", async () => {
    installFetchSequence([
      () =>
        json(
          { error: "blind comparison requires a run with exactly two configurations", kind: "validation", reason: "not_pairwise" },
          422,
        ),
    ]);
    render(<BlindCompare workspaceId={WS} runId={RUN} />);
    await waitFor(() =>
      screen.getByText("Only runs with exactly two configurations support blind comparison."),
    );
  });
});
