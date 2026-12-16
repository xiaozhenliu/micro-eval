/** BlindCompare per-column failure tag inputs (GRO-1283). */
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";
import { BlindCompare } from "../BlindCompare";
import { MEMBER_NAME_KEY } from "@/lib/member-identity";

function memoryStorage(): Storage {
  const store = new Map<string, string>();
  return {
    getItem: (k: string) => (store.has(k) ? store.get(k)! : null),
    setItem: (k: string, v: string) => void store.set(k, v),
    removeItem: (k: string) => void store.delete(k),
    clear: () => store.clear(),
    key: (i: number) => Array.from(store.keys())[i] ?? null,
    get length() {
      return store.size;
    },
  };
}

const side = (text: string) => ({
  status: "pass", text, text_source: "output", truncated: false, original_bytes: text.length, cost: null,
});

const view = {
  schema_version: "1.0", state: "blind", total_pairs: 1, voted_pairs: 0, skipped_pairs: 0,
  pairs: [{
    pair_id: "pair-0000000000000001", index: 1, task_id: "task-1", repetition: 1,
    voted: false, blocked: false, my_vote: null, left: side("left out"), right: side("right out"),
  }],
  reveal: null,
};

const json = (obj: unknown, status = 200) =>
  ({ ok: status < 300, status, json: async () => obj }) as unknown as Response;

function install() {
  const posts: { body: Record<string, unknown> }[] = [];
  (globalThis as { fetch: unknown }).fetch = vi.fn(async (_url: string, init?: { method?: string; body?: string }) => {
    if (init?.method === "POST") {
      posts.push({ body: JSON.parse(init.body ?? "{}") });
      return json({ schema_version: "1.0", state: "blind", voted_pairs: 1, total_pairs: 1 });
    }
    return json(view);
  });
  return posts;
}

beforeEach(() => {
  Object.defineProperty(window, "localStorage", { value: memoryStorage(), configurable: true, writable: true });
  window.localStorage.setItem(MEMBER_NAME_KEY, "alice");
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("BlindCompare failure tags", () => {
  it("sends separate tag lists for the left and right column", async () => {
    const posts = install();
    render(<BlindCompare workspaceId="ws-1" runId="run-1" />);
    await waitFor(() => screen.getByText("Left is better"));
    fireEvent.change(screen.getByLabelText("Left failure tags"), { target: { value: "good-tone" } });
    fireEvent.change(screen.getByLabelText("Right failure tags"), { target: { value: "wrong-format, slow wrong-format" } });
    fireEvent.click(screen.getByText("Left is better"));
    fireEvent.click(screen.getByText("Submit vote"));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body.left_failure_tags).toEqual(["good-tone"]);
    expect(posts[0].body.right_failure_tags).toEqual(["wrong-format", "slow"]);
  });

  it("sends empty lists when no tags are entered (votes work unchanged)", async () => {
    const posts = install();
    render(<BlindCompare workspaceId="ws-1" runId="run-1" />);
    await waitFor(() => screen.getByText("Same"));
    fireEvent.click(screen.getByText("Same"));
    fireEvent.click(screen.getByText("Submit vote"));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body.left_failure_tags).toEqual([]);
    expect(posts[0].body.right_failure_tags).toEqual([]);
    expect(posts[0].body.winner).toBe("same");
  });

  it("blocks an invalid tag without a request and does not echo it", async () => {
    const posts = install();
    render(<BlindCompare workspaceId="ws-1" runId="run-1" />);
    await waitFor(() => screen.getByText("Same"));
    fireEvent.change(screen.getByLabelText("Right failure tags"), { target: { value: "<b>x</b>" } });
    fireEvent.click(screen.getByText("Same"));
    fireEvent.click(screen.getByText("Submit vote"));
    expect(posts.length).toBe(0);
    const message = screen.getByText(/Failure tag #1 is invalid/);
    expect(message.textContent).not.toContain("<b>");
  });
});
