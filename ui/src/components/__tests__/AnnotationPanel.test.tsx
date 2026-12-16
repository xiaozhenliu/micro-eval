/** AnnotationPanel failure tags (GRO-1283): autocomplete, request body, validation. */
import { describe, it, expect, afterEach, vi } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup, within } from "@testing-library/react";
import { AnnotationPanel } from "../AnnotationPanel";
import type { CellResult } from "@/lib/schema";

const cell = { cell_id: "cell-1", task_id: "t1", configuration_id: "base", repetition: 1, pass_fail: null, score: null } as unknown as CellResult;

function installFetch() {
  const fetchMock = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({}) }) as unknown as Response);
  (globalThis as { fetch: unknown }).fetch = fetchMock;
  return fetchMock;
}

function sentBody(fetchMock: ReturnType<typeof installFetch>) {
  const calls = fetchMock.mock.calls as unknown as [string, { body: string }][];
  return JSON.parse(calls[0][1].body);
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("AnnotationPanel failure tags", () => {
  it("suggests known project tags for the token being typed and completes on click", () => {
    render(<AnnotationPanel runId="r1" cells={[cell]} knownTags={["hallucination", "wrong-format", "wrong-tone"]} />);
    const input = screen.getByLabelText("Failure tags") as HTMLInputElement;
    expect(screen.queryByRole("listbox")).toBeNull();

    fireEvent.change(input, { target: { value: "wr" } });
    const options = within(screen.getByRole("listbox")).getAllByRole("option").map((el) => el.textContent);
    expect(options).toEqual(["wrong-format", "wrong-tone"]);

    fireEvent.click(screen.getByText("wrong-format"));
    expect(input.value).toBe("wrong-format, ");

    // Already-used tags are not offered again; the next token filters afresh.
    fireEvent.change(input, { target: { value: "wrong-format, wrong-" } });
    expect(within(screen.getByRole("listbox")).getAllByRole("option").map((el) => el.textContent)).toEqual(["wrong-tone"]);
  });

  it("sends the parsed, de-duplicated tags with the evaluation", async () => {
    const fetchMock = installFetch();
    render(<AnnotationPanel runId="r1" cells={[cell]} />);
    fireEvent.change(screen.getByLabelText("Failure tags"), { target: { value: "a, b  a,c" } });
    fireEvent.click(screen.getByText("Append evaluation"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(sentBody(fetchMock).failure_tags).toEqual(["a", "b", "c"]);
  });

  it("sends an empty list when no tags are typed", async () => {
    const fetchMock = installFetch();
    render(<AnnotationPanel runId="r1" cells={[cell]} />);
    fireEvent.click(screen.getByText("Append evaluation"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(sentBody(fetchMock).failure_tags).toEqual([]);
  });

  it("blocks an invalid tag locally without echoing it and without calling the API", () => {
    const fetchMock = installFetch();
    render(<AnnotationPanel runId="r1" cells={[cell]} />);
    fireEvent.change(screen.getByLabelText("Failure tags"), { target: { value: "ok, <b>Bad</b>" } });
    fireEvent.click(screen.getByText("Append evaluation"));
    expect(fetchMock).not.toHaveBeenCalled();
    const message = screen.getByText(/Failure tag #2 is invalid/);
    expect(message.textContent).not.toContain("Bad");
  });

  it("renders suggestions containing HTML characters as plain text", () => {
    // Defensive: known tags come from run files, so even a malformed entry must not become markup.
    render(<AnnotationPanel runId="r1" cells={[cell]} knownTags={["<img src=x onerror=alert(1)>"]} />);
    fireEvent.change(screen.getByLabelText("Failure tags"), { target: { value: "<" } });
    expect(document.querySelector("img")).toBeNull();
    expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeTruthy();
  });
});
