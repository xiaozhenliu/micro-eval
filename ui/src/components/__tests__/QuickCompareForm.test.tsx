/**
 * GRO-1064 component tests for QuickCompareForm (plan §7.2): listing
 * loading/empty/error states, the disabled play button with its reason,
 * the inline member-name prompt that auto-submits after save, the exact
 * request shape (three keys + X-Micro-Eval-Member), navigation on 201,
 * error surfaces for 400/429, no double submit, skipped entries rendered
 * as collapsed non-selectable rows, the empty-subjects-with-skips notice,
 * and the two independent truncation flags.
 */

import { describe, it, expect, beforeEach, vi, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";
import { QuickCompareForm } from "../QuickCompareForm";
import { BOTH_NONE_MESSAGE, SAME_SUBJECT_MESSAGE } from "@/lib/quick-compare";
import { MEMBER_NAME_KEY } from "@/lib/member-identity";
import type { SubjectListing } from "@/lib/subject-schema";

const pushMock = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: pushMock,
    refresh: vi.fn(),
  }),
}));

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

const DIGEST = "a".repeat(64);

function listing(overrides: Partial<SubjectListing> = {}): SubjectListing {
  return {
    schema_version: "1.0",
    roots: [{ alias: "team", available: true, subject_count: 1, truncated: false }],
    subjects: [
      { id: "team:alpha", alias: "team", relative_path: "alpha", name: "Alpha", version: "1.0", digest: DIGEST },
      { id: "team:beta", alias: "team", relative_path: "beta", name: "Beta", version: null, digest: DIGEST },
    ],
    skipped: [],
    skipped_truncated: false,
    truncated: false,
    ...overrides,
  };
}

function subjectsResponse(listing: SubjectListing): Response {
  return {
    ok: true,
    json: async () => listing,
  } as unknown as Response;
}

function quickCompareResponse(status: number, body: Record<string, unknown>): Response {
  return {
    ok: status < 400,
    status,
    json: async () => body,
  } as unknown as Response;
}

async function selectSide(label: string, optionValue: string): Promise<void> {
  fireEvent.change(screen.getByLabelText(label), { target: { value: optionValue } });
}

describe("QuickCompareForm", () => {
  beforeEach(() => {
    Object.defineProperty(window, "localStorage", {
      value: createMemoryStorage(),
      configurable: true,
      writable: true,
    });
    window.localStorage.setItem(MEMBER_NAME_KEY, "alice");
    pushMock.mockReset();
    global.fetch = vi.fn(async (url: string) => {
      if (url === "/api/subjects") return subjectsResponse(listing());
      throw new Error("unexpected fetch");
    }) as unknown as typeof fetch;
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  function fetchMock(): ReturnType<typeof vi.fn> {
    return global.fetch as unknown as ReturnType<typeof vi.fn>;
  }

  it("renders options grouped by alias once the listing loads", async () => {
    render(<QuickCompareForm />);
    const select = await screen.findByLabelText("Subject for side A");
    const options = Array.from(select.querySelectorAll("option")).map((o) => o.value);
    expect(options).toContain("__none__");
    expect(options).toContain("team:alpha");
    const group = select.querySelector("optgroup");
    expect(group?.getAttribute("label")).toBe("team");
  });

  it("shows the empty-listing notice while still exposing skipped rows", async () => {
    global.fetch = vi.fn(async () =>
      subjectsResponse(
        listing({
          subjects: [],
          roots: [{ alias: "team", available: true, subject_count: 0, truncated: false }],
          skipped: [{ alias: "team", relative_path: "linked", reason: "symlink" }],
        }),
      ),
    ) as unknown as typeof fetch;

    render(<QuickCompareForm />);
    expect(await screen.findByText(/No selectable subjects/i)).toBeTruthy();
    fireEvent.click(screen.getByText("Skipped subjects"));
    expect(screen.getByText(/team:linked — symlink/)).toBeTruthy();
  });

  it("shows a listing error with a retry control", async () => {
    global.fetch = vi.fn(async () => ({
      ok: false,
      status: 502,
      json: async () => ({ error: "subject list unavailable" }),
    })) as unknown as typeof fetch;

    render(<QuickCompareForm />);
    // The message shows both in the error row and as the play button reason.
    expect((await screen.findAllByText("subject list unavailable")).length).toBeGreaterThan(0);
    expect(screen.getByText("Retry")).toBeTruthy();
  });

  it("disables the play button with the shared both-none reason", async () => {
    render(<QuickCompareForm />);
    const play = await screen.findByRole("button", { name: "Run quick compare" });
    expect((play as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(BOTH_NONE_MESSAGE)).toBeTruthy();
  });

  it("enables the play button once one side and a prompt are set, and warns on same subject", async () => {
    render(<QuickCompareForm />);
    await screen.findByLabelText("Subject for side A");
    await selectSide("Subject for side A", "team:alpha");
    const play = screen.getByRole("button", { name: "Run quick compare" });
    expect((play as HTMLButtonElement).disabled).toBe(true); // prompt still blank

    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "hi" } });
    expect((play as HTMLButtonElement).disabled).toBe(false);

    await selectSide("Subject for side B", "team:alpha");
    expect(screen.getByText(SAME_SUBJECT_MESSAGE)).toBeTruthy();
    expect((play as HTMLButtonElement).disabled).toBe(false); // R14: allowed
  });

  it("prompts for the member name inline and submits right after saving", async () => {
    window.localStorage.removeItem(MEMBER_NAME_KEY);
    render(<QuickCompareForm />);
    await screen.findByLabelText("Subject for side A");
    await selectSide("Subject for side B", "team:beta");
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "hello" } });
    fetchMock().mockImplementation(async (url: string) => {
      if (url === "/api/subjects") return subjectsResponse(listing());
      return quickCompareResponse(201, {
        workspace_id: "ws-20260929T000000Z-abcdef01",
        job_id: "job-20260929T000000Z-5e6f7a8b",
      });
    });

    fireEvent.click(screen.getByRole("button", { name: "Run quick compare" }));
    const input = await screen.findByPlaceholderText("Your name");
    fireEvent.change(input, { target: { value: "bob" } });
    fireEvent.submit(input.closest("form")!);

    await waitFor(() => {
      expect(pushMock).toHaveBeenCalled();
    });
    const quickCall = fetchMock().mock.calls.find(([url]) => url === "/api/quick-compare");
    expect(quickCall).toBeDefined();
    const [, init] = quickCall as [string, RequestInit];
    expect((init.headers as Record<string, string>)["X-Micro-Eval-Member"]).toBe("bob");
  });

  it("sends exactly the browser inputs and navigates to the job page with ?then=compare on 201", async () => {
    render(<QuickCompareForm />);
    await screen.findByLabelText("Subject for side A");
    await selectSide("Subject for side B", "team:beta");
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "compare this" } });

    fetchMock().mockImplementation(async (url: string) => {
      if (url === "/api/subjects") return subjectsResponse(listing());
      return quickCompareResponse(201, {
        workspace_id: "ws-20260929T000000Z-abcdef01",
        job_id: "job-20260929T000000Z-5e6f7a8b",
        status: "queued",
        position: 1,
      });
    });

    fireEvent.click(screen.getByRole("button", { name: "Run quick compare" }));

    await waitFor(() => {
      expect(pushMock).toHaveBeenCalledWith(
        "/workspace/ws-20260929T000000Z-abcdef01/jobs/job-20260929T000000Z-5e6f7a8b?then=compare",
      );
    });
    const quickCall = fetchMock().mock.calls.find(([url]) => url === "/api/quick-compare");
    const [, init] = quickCall as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({
      a: null,
      b: "team:beta",
      prompt: "compare this",
    });
    expect((init.headers as Record<string, string>)["X-Micro-Eval-Member"]).toBe("alice");
  });

  it("omits repetitions while the Run 3 times switch is unchecked (GRO-1066, R13)", async () => {
    render(<QuickCompareForm />);
    await screen.findByLabelText("Subject for side A");
    await selectSide("Subject for side B", "team:beta");
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "x" } });
    fetchMock().mockImplementation(async (url: string) => {
      if (url === "/api/subjects") return subjectsResponse(listing());
      return quickCompareResponse(201, {
        workspace_id: "ws-20260929T000000Z-abcdef01",
        job_id: "job-20260929T000000Z-5e6f7a8b",
      });
    });

    fireEvent.click(screen.getByRole("button", { name: "Run quick compare" }));
    await waitFor(() => {
      expect(pushMock).toHaveBeenCalled();
    });
    const [, init] = fetchMock().mock.calls.find(
      ([url]) => url === "/api/quick-compare",
    ) as [string, RequestInit];
    expect("repetitions" in JSON.parse(String(init.body))).toBe(false);
  });

  it("sends repetitions: 3 when the Run 3 times switch is checked (GRO-1066, R13)", async () => {
    render(<QuickCompareForm />);
    await screen.findByLabelText("Subject for side A");
    await selectSide("Subject for side B", "team:beta");
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "x" } });
    fetchMock().mockImplementation(async (url: string) => {
      if (url === "/api/subjects") return subjectsResponse(listing());
      return quickCompareResponse(201, {
        workspace_id: "ws-20260929T000000Z-abcdef01",
        job_id: "job-20260929T000000Z-5e6f7a8b",
      });
    });

    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: "Run quick compare" }));
    await waitFor(() => {
      expect(pushMock).toHaveBeenCalled();
    });
    const [, init] = fetchMock().mock.calls.find(
      ([url]) => url === "/api/quick-compare",
    ) as [string, RequestInit];
    expect(JSON.parse(String(init.body)).repetitions).toBe(3);
  });

  it("shows the server message on a 400 refusal", async () => {
    render(<QuickCompareForm />);
    await screen.findByLabelText("Subject for side A");
    await selectSide("Subject for side B", "team:beta");
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "x" } });
    fetchMock().mockImplementation(async (url: string) => {
      if (url === "/api/subjects") return subjectsResponse(listing());
      return quickCompareResponse(400, { error: "subject not in list; pick again" });
    });

    fireEvent.click(screen.getByRole("button", { name: "Run quick compare" }));

    expect(await screen.findByText(/pick again/)).toBeTruthy();
  });

  it("shows the kept workspace link on a 429 queue-full refusal", async () => {
    render(<QuickCompareForm />);
    await screen.findByLabelText("Subject for side A");
    await selectSide("Subject for side B", "team:beta");
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "x" } });
    fetchMock().mockImplementation(async (url: string) => {
      if (url === "/api/subjects") return subjectsResponse(listing());
      return quickCompareResponse(429, { error: "Queue is full", workspace_id: "ws-20260929T000000Z-abcdef01" });
    });

    fireEvent.click(screen.getByRole("button", { name: "Run quick compare" }));

    const link = await screen.findByRole("link", { name: /open it/i });
    expect(link.getAttribute("href")).toBe("/workspace/ws-20260929T000000Z-abcdef01");
  });

  it("does not fire a second request while submitting", async () => {
    const gate: { resolve: (() => void) | null } = { resolve: null };
    render(<QuickCompareForm />);
    await screen.findByLabelText("Subject for side A");
    await selectSide("Subject for side B", "team:beta");
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "x" } });
    fetchMock().mockImplementation(async (url: string) => {
      if (url === "/api/subjects") return subjectsResponse(listing());
      await new Promise<void>((resolve) => {
        gate.resolve = resolve;
      });
      return quickCompareResponse(201, {
        workspace_id: "ws-20260929T000000Z-abcdef01",
        job_id: "job-20260929T000000Z-5e6f7a8b",
      });
    });

    const play = screen.getByRole("button", { name: "Run quick compare" });
    fireEvent.click(play);
    fireEvent.click(play); // double click while in flight
    gate.resolve?.();
    await waitFor(() => {
      expect(pushMock).toHaveBeenCalled();
    });
    const calls = fetchMock().mock.calls.filter(([url]) => url === "/api/quick-compare");
    expect(calls).toHaveLength(1);
  });

  it("renders skipped rows collapsed, not selectable, with an alternate-root hint", async () => {
    global.fetch = vi.fn(async () =>
      subjectsResponse(
        listing({
          skipped: [
            { alias: "claude-user", relative_path: "alpha", reason: "symlink" },
            { alias: "claude-user", relative_path: "nowhere", reason: "too_large" },
          ],
        }),
      ),
    ) as unknown as typeof fetch;

    render(<QuickCompareForm />);
    await screen.findByLabelText("Subject for side A");
    const select = screen.getByLabelText("Subject for side A");
    const optionValues = Array.from(select.querySelectorAll("option")).map((o) => o.value);
    expect(optionValues).not.toContain("claude-user:alpha");

    fireEvent.click(screen.getByText("Skipped subjects"));
    expect(screen.getByText(/claude-user:alpha — symlink/)).toBeTruthy();
    expect(screen.getByText(/claude-user:nowhere — too_large/)).toBeTruthy();
    // alpha exists under another alias => hint; nowhere does not.
    expect(screen.getByText(/pick it from team/)).toBeTruthy();
    const hints = screen.getAllByText(/pick it from/);
    expect(hints).toHaveLength(1);
  });

  it("shows both truncation flags independently", async () => {
    global.fetch = vi.fn(async () =>
      subjectsResponse(listing({ skipped_truncated: true, truncated: true })),
    ) as unknown as typeof fetch;

    render(<QuickCompareForm />);
    await screen.findByLabelText("Subject for side A");
    fireEvent.click(screen.getByText("Skipped subjects"));
    expect(screen.getByText("Some skipped subjects are not shown.")).toBeTruthy();
    expect(screen.getByText("Subject list is incomplete.")).toBeTruthy();
  });

  it("disables the play button while a refresh is in flight (review 5)", async () => {
    const gate: { resolve: (() => void) | null } = { resolve: null };
    render(<QuickCompareForm />);
    await screen.findByLabelText("Subject for side A");
    await selectSide("Subject for side B", "team:beta");
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "x" } });
    const play = screen.getByRole("button", { name: "Run quick compare" });
    expect((play as HTMLButtonElement).disabled).toBe(false);

    fetchMock().mockImplementation(async (url: string) => {
      if (url === "/api/subjects") {
        await new Promise<void>((resolve) => {
          gate.resolve = resolve;
        });
        return subjectsResponse(listing());
      }
      throw new Error("unexpected fetch");
    });
    fireEvent.click(screen.getByText("Refresh"));

    // The old listing is still rendered, but submitting against it is
    // blocked until the refresh settles. The loading note shows twice
    // (status row + play-button reason).
    await waitFor(() => {
      expect((play as HTMLButtonElement).disabled).toBe(true);
    });
    expect(screen.getAllByText("loading subjects…").length).toBeGreaterThan(0);

    gate.resolve?.();
    await waitFor(() => {
      expect((play as HTMLButtonElement).disabled).toBe(false);
    });
  });

  it("submits with the member name current at click time, not the mounted one (review 3-2)", async () => {
    // The nav's MemberIdentity widget changes only localStorage and its own
    // state; this form must read the stored name live at submit time.
    window.localStorage.setItem(MEMBER_NAME_KEY, "Alice");
    render(<QuickCompareForm />);
    await screen.findByLabelText("Subject for side A");
    await selectSide("Subject for side B", "team:beta");
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "hi" } });
    fetchMock().mockImplementation(async (url: string) => {
      if (url === "/api/subjects") return subjectsResponse(listing());
      return quickCompareResponse(201, {
        workspace_id: "ws-20260929T000000Z-abcdef01",
        job_id: "job-20260929T000000Z-5e6f7a8b",
      });
    });

    // Rename via the shared storage exactly like MemberIdentity.handleSave.
    window.localStorage.setItem(MEMBER_NAME_KEY, "Bob");
    fireEvent.click(screen.getByRole("button", { name: "Run quick compare" }));

    await waitFor(() => {
      expect(pushMock).toHaveBeenCalled();
    });
    const quickCall = fetchMock().mock.calls.find(([url]) => url === "/api/quick-compare");
    const [, init] = quickCall as [string, RequestInit];
    expect((init.headers as Record<string, string>)["X-Micro-Eval-Member"]).toBe("Bob");
  });

  it("Save & Run respects the submit gate during a refresh (review 3-3)", async () => {
    window.localStorage.removeItem(MEMBER_NAME_KEY);
    const gate: { hold: boolean; resolve: (() => void) | null } = { hold: false, resolve: null };
    render(<QuickCompareForm />);
    await screen.findByLabelText("Subject for side A");
    await selectSide("Subject for side B", "team:beta");
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "x" } });
    const quickCalls: unknown[][] = [];
    fetchMock().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === "/api/subjects") {
        if (gate.hold) {
          await new Promise<void>((resolve) => {
            gate.resolve = resolve;
          });
        }
        return subjectsResponse(listing());
      }
      quickCalls.push([url, init]);
      return quickCompareResponse(201, {
        workspace_id: "ws-20260929T000000Z-abcdef01",
        job_id: "job-20260929T000000Z-5e6f7a8b",
      });
    });

    // No name yet -> inline prompt; while it is open, a refresh is started
    // and held pending.
    fireEvent.click(screen.getByRole("button", { name: "Run quick compare" }));
    const input = await screen.findByPlaceholderText("Your name");
    gate.hold = true;
    fireEvent.click(screen.getByText("Refresh"));
    await waitFor(() => {
      expect(
        (screen.getByRole("button", { name: "Run quick compare" }) as HTMLButtonElement).disabled,
      ).toBe(true);
    });

    // Saving the name mid-refresh must NOT submit against the stale listing.
    fireEvent.change(input, { target: { value: "bob" } });
    fireEvent.submit(input.closest("form")!);
    await waitFor(() => {
      expect(screen.queryByPlaceholderText("Your name")).toBeNull();
    });
    expect(quickCalls).toHaveLength(0);

    // Once the refresh settles, the play button submits with the saved name.
    gate.resolve?.();
    await waitFor(() => {
      expect(
        (screen.getByRole("button", { name: "Run quick compare" }) as HTMLButtonElement).disabled,
      ).toBe(false);
    });
    fireEvent.click(screen.getByRole("button", { name: "Run quick compare" }));
    await waitFor(() => {
      expect(quickCalls).toHaveLength(1);
    });
    const [, init] = quickCalls[0] as [string, RequestInit];
    expect((init.headers as Record<string, string>)["X-Micro-Eval-Member"]).toBe("bob");
  });

  it("resets a selection that disappears after a refresh", async () => {
    render(<QuickCompareForm />);
    await screen.findByLabelText("Subject for side A");
    await selectSide("Subject for side A", "team:alpha");
    expect((screen.getByLabelText("Subject for side A") as HTMLSelectElement).value).toBe("team:alpha");

    // The refreshed listing no longer offers alpha.
    fetchMock().mockImplementation(async () =>
      subjectsResponse(
        listing({ subjects: [listing().subjects[1]] }), // alpha vanished
      ),
    );
    fireEvent.click(screen.getByText("Refresh"));

    await waitFor(
      () => {
        expect((screen.getByLabelText("Subject for side A") as HTMLSelectElement).value).toBe("__none__");
        expect(screen.getByText("subject list changed")).toBeTruthy();
      },
      { timeout: 5000 },
    );
  });

  it("keeps a selection made while a refresh is in flight (round-5 finding 5)", async () => {
    // The reconcile at fetch completion must see the NEWEST choice, not a
    // stale one: if the selection refs lag the state by an effect flush, a
    // refresh resolving in that window would wrongly clear a freshly picked
    // (still valid) id. Select a new id mid-refresh and assert it survives.
    const gate: { resolve: (() => void) | null } = { resolve: null };
    render(<QuickCompareForm />);
    await screen.findByLabelText("Subject for side A");
    await selectSide("Subject for side A", "team:alpha");

    fetchMock().mockImplementation(async (url: string) => {
      if (url === "/api/subjects") {
        await new Promise<void>((resolve) => {
          gate.resolve = resolve;
        });
      }
      return subjectsResponse(listing()); // alpha and beta both present
    });
    fireEvent.click(screen.getByText("Refresh"));

    // While the refresh is held, pick a different id that the incoming
    // listing still offers.
    await selectSide("Subject for side A", "team:beta");
    gate.resolve?.();

    await waitFor(() => {
      expect((screen.getByLabelText("Subject for side A") as HTMLSelectElement).value).toBe("team:beta");
    });
    expect(screen.queryByText("subject list changed")).toBeNull();
  });

  describe("tool tiers (GRO-1239)", () => {
    function limitsResponse(maxTools: string, sandboxAvailable = true): Response {
      return {
        ok: true,
        json: async () => ({ schema_version: "1.0", max_tools: maxTools, sandbox_available: sandboxAvailable }),
      } as unknown as Response;
    }

    function installFetch(maxTools: string, sandboxAvailable = true) {
      global.fetch = vi.fn(async (url: string) => {
        if (url === "/api/subjects") return subjectsResponse(listing());
        if (url === "/api/quick-compare/limits") return limitsResponse(maxTools, sandboxAvailable);
        return quickCompareResponse(201, {
          workspace_id: "ws-20260929T000000Z-abcdef01",
          job_id: "job-20260929T000000Z-5e6f7a8b",
        });
      }) as unknown as typeof fetch;
    }

    function tierOption(side: "A" | "B", value: string): HTMLOptionElement {
      const select = screen.getByLabelText(`Tool tier for side ${side}`);
      return Array.from(select.querySelectorAll("option")).find((o) => o.value === value) as HTMLOptionElement;
    }

    async function ready(maxTools: string, sandboxAvailable = true) {
      installFetch(maxTools, sandboxAvailable);
      render(<QuickCompareForm />);
      await screen.findByLabelText("Subject for side A");
      // The limits answer arrives after the listing.
      await waitFor(() => expect(screen.queryByTestId("limits-unavailable")).toBeNull());
      fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "hi" } });
    }

    function play(): HTMLButtonElement {
      return screen.getByRole("button", { name: "Run quick compare" }) as HTMLButtonElement;
    }

    it("defaults to edit on both sides and sends the unchanged three-key body", async () => {
      await ready("shell");
      await selectSide("Subject for side B", "team:beta");
      expect((screen.getByLabelText("Tool tier for side A") as HTMLSelectElement).value).toBe("edit");
      expect(screen.queryByTestId("tool-warning")).toBeNull();
      fireEvent.click(play());
      await waitFor(() => expect(pushMock).toHaveBeenCalled());
      const call = (global.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.find(
        ([url]) => url === "/api/quick-compare",
      ) as [string, RequestInit];
      expect(JSON.parse(call[1].body as string)).toEqual({
        a: null,
        b: "team:beta",
        prompt: "hi",
      });
    });

    it("disables tiers above the server cap and explains why", async () => {
      await ready("web");
      await waitFor(() => expect(tierOption("A", "web").disabled).toBe(false));
      expect(tierOption("A", "shell").disabled).toBe(true);
      expect(tierOption("A", "shell").textContent).toContain("above the server limit (web)");
      expect(tierOption("B", "shell").disabled).toBe(true);
    });

    it("keeps web and shell disabled when the limits cannot be read", async () => {
      global.fetch = vi.fn(async (url: string) => {
        if (url === "/api/subjects") return subjectsResponse(listing());
        throw new Error("down");
      }) as unknown as typeof fetch;
      render(<QuickCompareForm />);
      await screen.findByTestId("limits-unavailable");
      expect(tierOption("A", "web").disabled).toBe(true);
      expect(tierOption("A", "shell").disabled).toBe(true);
    });

    it("requires the confirmation for web, then sends tiers and confirm_tools", async () => {
      await ready("web");
      await waitFor(() => expect(tierOption("A", "web").disabled).toBe(false));
      await selectSide("Subject for side A", "team:alpha");
      await selectSide("Subject for side B", "team:alpha");
      fireEvent.change(screen.getByLabelText("Tool tier for side B"), { target: { value: "web" } });
      expect(screen.getByTestId("tool-warning").textContent).toMatch(/internal network addresses/);
      expect(screen.getByTestId("tier-only-notice")).toBeTruthy();
      expect(screen.queryByText(SAME_SUBJECT_MESSAGE)).toBeNull();
      expect(play().disabled).toBe(true);
      fireEvent.click(screen.getByLabelText(/I understand and allow these tools/));
      expect(play().disabled).toBe(false);
      fireEvent.click(play());
      await waitFor(() => expect(pushMock).toHaveBeenCalled());
      const call = (global.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.find(
        ([url]) => url === "/api/quick-compare",
      ) as [string, RequestInit];
      expect(JSON.parse(call[1].body as string)).toEqual({
        a: "team:alpha",
        b: "team:alpha",
        prompt: "hi",
        a_tools: "edit",
        b_tools: "web",
        confirm_tools: true,
      });
    });

    it("drops the confirmation when the tiers change afterwards", async () => {
      await ready("shell");
      await waitFor(() => expect(tierOption("A", "shell").disabled).toBe(false));
      await selectSide("Subject for side A", "team:alpha");
      await selectSide("Subject for side B", "team:alpha");
      fireEvent.change(screen.getByLabelText("Tool tier for side B"), { target: { value: "web" } });
      fireEvent.click(screen.getByLabelText(/I understand and allow these tools/));
      expect(play().disabled).toBe(false);
      fireEvent.change(screen.getByLabelText("Tool tier for side B"), { target: { value: "shell" } });
      expect(play().disabled).toBe(true);
      expect((screen.getByLabelText(/I understand and allow these tools/) as HTMLInputElement).checked).toBe(false);
    });

    it("does not restore a confirmation when the tiers are switched away and back", async () => {
      await ready("shell", false);
      await waitFor(() => expect(tierOption("A", "shell").disabled).toBe(false));
      await selectSide("Subject for side A", "team:alpha");
      await selectSide("Subject for side B", "team:alpha");
      fireEvent.change(screen.getByLabelText("Tool tier for side A"), { target: { value: "shell" } });
      fireEvent.click(screen.getByLabelText(/I understand and allow these tools/));
      fireEvent.click(screen.getByLabelText(/Run without a sandbox anyway/));
      expect(play().disabled).toBe(false);
      fireEvent.change(screen.getByLabelText("Tool tier for side A"), { target: { value: "edit" } });
      fireEvent.change(screen.getByLabelText("Tool tier for side A"), { target: { value: "shell" } });
      expect(play().disabled).toBe(true);
      expect((screen.getByLabelText(/I understand and allow these tools/) as HTMLInputElement).checked).toBe(false);
      expect((screen.getByLabelText(/Run without a sandbox anyway/) as HTMLInputElement).checked).toBe(false);
    });

    it("describes shell and, when the machine has no sandbox, needs a second confirmation", async () => {
      await ready("shell", false);
      await waitFor(() => expect(tierOption("A", "shell").disabled).toBe(false));
      await selectSide("Subject for side A", "team:alpha");
      await selectSide("Subject for side B", "team:alpha");
      fireEvent.change(screen.getByLabelText("Tool tier for side A"), { target: { value: "shell" } });
      expect(screen.getByTestId("tool-warning").textContent).toMatch(/does NOT stop the agent from reading files/);
      expect(screen.getByTestId("no-sandbox-warning")).toBeTruthy();
      fireEvent.click(screen.getByLabelText(/I understand and allow these tools/));
      expect(play().disabled).toBe(true);
      fireEvent.click(screen.getByLabelText(/Run without a sandbox anyway/));
      expect(play().disabled).toBe(false);
      fireEvent.click(play());
      await waitFor(() => expect(pushMock).toHaveBeenCalled());
      const call = (global.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.find(
        ([url]) => url === "/api/quick-compare",
      ) as [string, RequestInit];
      expect(JSON.parse(call[1].body as string)).toMatchObject({
        a_tools: "shell",
        b_tools: "edit",
        confirm_tools: true,
        confirm_unsandboxed: true,
      });
    });

    it("shows no second warning and sends no unsandboxed flag when a sandbox exists", async () => {
      await ready("shell", true);
      await waitFor(() => expect(tierOption("A", "shell").disabled).toBe(false));
      await selectSide("Subject for side A", "team:alpha");
      await selectSide("Subject for side B", "team:alpha");
      fireEvent.change(screen.getByLabelText("Tool tier for side A"), { target: { value: "shell" } });
      expect(screen.queryByTestId("no-sandbox-warning")).toBeNull();
      fireEvent.click(screen.getByLabelText(/I understand and allow these tools/));
      fireEvent.click(play());
      await waitFor(() => expect(pushMock).toHaveBeenCalled());
      const call = (global.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.find(
        ([url]) => url === "/api/quick-compare",
      ) as [string, RequestInit];
      expect("confirm_unsandboxed" in JSON.parse(call[1].body as string)).toBe(false);
    });

    it("blocks submit and says why when subject and tier both differ", async () => {
      await ready("web");
      await waitFor(() => expect(tierOption("A", "web").disabled).toBe(false));
      await selectSide("Subject for side A", "team:alpha");
      await selectSide("Subject for side B", "team:beta");
      fireEvent.change(screen.getByLabelText("Tool tier for side B"), { target: { value: "web" } });
      fireEvent.click(screen.getByLabelText(/I understand and allow these tools/));
      expect(play().disabled).toBe(true);
      expect(screen.getByTestId("two-dimensions-notice").textContent).toMatch(/change only one of them/);
    });

    it("allows none vs none when only the tier differs", async () => {
      await ready("web");
      await waitFor(() => expect(tierOption("A", "web").disabled).toBe(false));
      fireEvent.change(screen.getByLabelText("Tool tier for side B"), { target: { value: "web" } });
      fireEvent.click(screen.getByLabelText(/I understand and allow these tools/));
      expect(play().disabled).toBe(false);
    });
  });
});
