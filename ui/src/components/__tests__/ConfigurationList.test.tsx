/**
 * GRO-1297: the "Duplicate" action opens the component form prefilled from an
 * existing column; saving it adds a new column with a fresh id.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";
import { ConfigurationList } from "../ConfigurationList";
import { MEMBER_NAME_KEY } from "@/lib/member-identity";
import { componentColumn, memoryStorage, project, routeFetch } from "./column-form-fixtures";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), refresh: vi.fn() }),
}));

describe("ConfigurationList duplicate", () => {
  beforeEach(() => {
    Object.defineProperty(window, "localStorage", {
      value: memoryStorage({ [MEMBER_NAME_KEY]: "Alice" }),
      configurable: true,
      writable: true,
    });
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("prefills a copy with a new id, no role and the same harness, model and params", async () => {
    const source = componentColumn({ id: "x", name: "X", role: "baseline" });
    const router = routeFetch({});
    render(<ConfigurationList workspaceId="ws-1" initialDraft={project([source])} />);

    fireEvent.click(screen.getByRole("button", { name: "Duplicate" }));
    expect(await screen.findByText(/duplicate configuration/i)).toBeTruthy();
    expect((screen.getByLabelText(/^name/i) as HTMLInputElement).value).toBe("X copy");
    expect((screen.getByLabelText(/^id/i) as HTMLInputElement).value).toBe("x-copy");
    expect((screen.getByLabelText(/^id/i) as HTMLInputElement).readOnly).toBe(false);
    await waitFor(() => expect((screen.getByLabelText(/^harness$/i) as HTMLSelectElement).disabled).toBe(false));
    expect((screen.getByLabelText(/^harness$/i) as HTMLSelectElement).value).toBe("claude-code");
    expect((screen.getByLabelText(/^model$/i) as HTMLInputElement).value).toBe("sonnet");
    expect((screen.getByLabelText("max_turns") as HTMLInputElement).value).toBe("5");

    fireEvent.click(screen.getByRole("button", { name: /save configuration/i }));
    await waitFor(() => expect(router.saved).toHaveLength(1));
    const body = router.saved[0];
    expect(body.id).toBe("x-copy");
    expect(body.role).toBeNull();
    expect(body.harness).toBe("claude-code");
    expect(body.model).toBe("sonnet");
    expect(body.params).toEqual({ max_turns: 5 });
  });
});
