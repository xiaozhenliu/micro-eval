/**
 * GRO-1297: component ConfigurationForm acceptance tests. The harness list
 * and parameter tables come from the catalog, the preview shows what the
 * preview route returned, a preview error appears at the field it names, and
 * a column opened and saved without a change is sent back unchanged. The
 * browser builds no argv anywhere in these flows.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup, within } from "@testing-library/react";
import { ConfigurationForm } from "../ConfigurationForm";
import { ConfigurationInputSchema, type ConfigurationDraft, type ProjectDraft } from "@/lib/project-schema";
import { MEMBER_NAME_KEY } from "@/lib/member-identity";
import { column, componentColumn, memoryStorage, previewResult, project, routeFetch } from "./column-form-fixtures";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), refresh: vi.fn() }),
}));

function useMember(name: string | null) {
  Object.defineProperty(window, "localStorage", {
    value: memoryStorage(name ? { [MEMBER_NAME_KEY]: name } : {}),
    configurable: true,
    writable: true,
  });
}

function renderForm(props: {
  existing?: ConfigurationDraft | null;
  duplicateOf?: ConfigurationDraft | null;
  project?: ProjectDraft;
  onSaved?: (draft: ProjectDraft) => void;
}) {
  return render(
    <ConfigurationForm
      workspaceId="ws-1"
      project={props.project ?? project([])}
      existing={props.existing ?? null}
      duplicateOf={props.duplicateOf ?? null}
      onCancel={vi.fn()}
      onSaved={props.onSaved ?? vi.fn()}
    />,
  );
}

/** Waits until the harness catalog has loaded (the select becomes usable). */
async function catalogLoaded(): Promise<HTMLSelectElement> {
  const select = (await screen.findByLabelText(/^harness$/i)) as HTMLSelectElement;
  await waitFor(() => expect(select.disabled).toBe(false));
  return select;
}

const SLOW = { timeout: 4000 };

describe("ConfigurationForm (component form)", () => {
  beforeEach(() => useMember("Alice"));
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("offers the catalog's harnesses and changes the params form with the harness", async () => {
    routeFetch({});
    renderForm({});
    const select = await catalogLoaded();

    expect(Array.from(select.options).map((o) => o.value)).toEqual(["claude-code", "codex-cli", "echo", "custom"]);
    // First catalog entry is selected for a new column: claude-code's table.
    expect(select.value).toBe("claude-code");
    expect(screen.getByLabelText("max_turns")).toBeTruthy();
    expect(screen.getByLabelText("permission_mode")).toBeTruthy();
    expect(screen.getByLabelText("allowed_tools")).toBeTruthy();

    fireEvent.change(select, { target: { value: "codex-cli" } });
    expect(screen.queryByLabelText("max_turns")).toBeNull();
    expect(screen.getByLabelText("sandbox")).toBeTruthy();

    fireEvent.change(select, { target: { value: "echo" } });
    expect(screen.queryByTestId("params-editor")).toBeNull();
    expect(screen.queryByLabelText(/^argv/i)).toBeNull();

    fireEvent.change(select, { target: { value: "custom" } });
    expect(screen.getByLabelText(/^argv/i)).toBeTruthy();
    expect(screen.queryByTestId("params-editor")).toBeNull();
  });

  it("suggests models from the catalog and disables model for a harness without one", async () => {
    routeFetch({});
    renderForm({});
    const select = await catalogLoaded();

    const suggestions = () => Array.from(document.querySelectorAll("#config-model-suggestions option")).map((o) => (o as HTMLOptionElement).value);
    expect(suggestions()).toContain("sonnet");
    fireEvent.change(select, { target: { value: "codex-cli" } });
    expect(suggestions()).toEqual(["gpt-5.5", "gpt-5.4", "gpt-5.4-mini"]);
    fireEvent.change(select, { target: { value: "echo" } });
    expect((screen.getByLabelText(/^model$/i) as HTMLInputElement).disabled).toBe(true);
  });

  it("saves a component column: harness, model, params and subject, with no argv", async () => {
    const router = routeFetch({});
    const onSaved = vi.fn();
    renderForm({ onSaved });
    const select = await catalogLoaded();

    fireEvent.change(screen.getByLabelText(/^name/i), { target: { value: "Codex read only" } });
    fireEvent.change(select, { target: { value: "codex-cli" } });
    fireEvent.change(screen.getByLabelText(/^model$/i), { target: { value: "gpt-5.5" } });
    fireEvent.change(screen.getByLabelText("sandbox"), { target: { value: "read-only" } });
    await waitFor(() => expect((screen.getByLabelText(/^subject$/i) as HTMLSelectElement).disabled).toBe(false));
    fireEvent.change(screen.getByLabelText(/^subject$/i), { target: { value: "agents-user:release-notes" } });
    fireEvent.click(screen.getByRole("button", { name: /save configuration/i }));

    await waitFor(() => expect(router.saved).toHaveLength(1));
    const body = router.saved[0] as { agent: Record<string, unknown> } & Record<string, unknown>;
    expect(body.id).toBe("codex-read-only");
    expect(body.harness).toBe("codex-cli");
    expect(body.model).toBe("gpt-5.5");
    expect(body.params).toEqual({ sandbox: "read-only" });
    expect(body.subject).toEqual({ kind: "skill", root: "agents-user", path: "release-notes", version: "1.0" });
    expect(body.agent.command).toBeUndefined();
    expect(body.agent.input_mode).toBeUndefined();
    expect(body.agent.output_mode).toBeUndefined();
    expect(() => ConfigurationInputSchema.parse(body)).not.toThrow();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
  });

  it("drops a param set back to the harness default instead of saving it", async () => {
    const router = routeFetch({});
    renderForm({});
    await catalogLoaded();

    fireEvent.change(screen.getByLabelText(/^name/i), { target: { value: "Plain" } });
    fireEvent.change(screen.getByLabelText("max_turns"), { target: { value: "20" } });
    fireEvent.change(screen.getByLabelText("max_turns"), { target: { value: "10" } });
    fireEvent.click(within(screen.getByRole("group", { name: "allowed_tools" })).getByLabelText("WebSearch"));
    fireEvent.click(screen.getByRole("button", { name: /save configuration/i }));

    await waitFor(() => expect(router.saved).toHaveLength(1));
    expect(router.saved[0].params).toEqual({ allowed_tools: ["WebSearch"] });
  });

  it("clears the params of the previous harness when the harness changes", async () => {
    const router = routeFetch({});
    renderForm({});
    const select = await catalogLoaded();

    fireEvent.change(screen.getByLabelText(/^name/i), { target: { value: "Switch" } });
    fireEvent.change(screen.getByLabelText("max_turns"), { target: { value: "20" } });
    fireEvent.change(select, { target: { value: "codex-cli" } });
    fireEvent.click(screen.getByRole("button", { name: /save configuration/i }));

    await waitFor(() => expect(router.saved).toHaveLength(1));
    expect(router.saved[0].params).toEqual({});
  });

  it("keeps the custom argv editor: one argument per line, sent verbatim", async () => {
    const router = routeFetch({});
    renderForm({});
    const select = await catalogLoaded();

    fireEvent.change(screen.getByLabelText(/^name/i), { target: { value: "My agent" } });
    fireEvent.change(select, { target: { value: "custom" } });
    fireEvent.change(screen.getByLabelText(/^argv/i), { target: { value: "python\nagent.py\n--flag value" } });
    fireEvent.click(screen.getByRole("button", { name: /save configuration/i }));

    await waitFor(() => expect(router.saved).toHaveLength(1));
    const body = router.saved[0] as { agent: Record<string, unknown> } & Record<string, unknown>;
    expect(body.harness).toBe("custom");
    expect(body.agent.command).toEqual(["python", "agent.py", "--flag value"]);
    expect(body.params).toEqual({});
  });

  it("shows the harness catalog error and keeps the form usable for retry", async () => {
    routeFetch({ catalogStatus: 502 });
    renderForm({});
    expect(await screen.findByText(/harness catalog unavailable/i)).toBeTruthy();
    expect((screen.getByLabelText(/^harness$/i) as HTMLSelectElement).disabled).toBe(true);
    expect(screen.getByRole("button", { name: /retry/i })).toBeTruthy();
  });

  describe("preview", () => {
    it("shows the derived argv and the differing dimensions the route returned", async () => {
      const base = componentColumn();
      const router = routeFetch({
        preview: () =>
          previewResult({
            baseline_id: "claude-base",
            edited_index: 1,
            configuration_ids: ["claude-base", "cand"],
            columns: [
              {
                id: "claude-base",
                harness: "claude-code",
                model: "sonnet",
                params: { max_turns: 5 },
                argv: ["claude", "-p", "--model=sonnet", "--max-turns", "5"],
                differing_dimensions: null,
                environment: null,
              },
              {
                id: "cand",
                harness: "claude-code",
                model: "opus",
                params: { max_turns: 5 },
                argv: ["claude", "-p", "--model=opus", "--max-turns", "5"],
                differing_dimensions: ["model", "subject"],
                environment: null,
              },
            ],
          }),
      });
      renderForm({ project: project([base]) });
      await catalogLoaded();
      fireEvent.change(screen.getByLabelText(/^name/i), { target: { value: "Cand" } });

      expect((await screen.findByTestId("preview-argv-cand", {}, SLOW)).textContent).toBe(
        "claude -p --model=opus --max-turns 5",
      );
      expect(screen.getByTestId("preview-argv-claude-base").textContent).toContain("--model=sonnet");
      const diff = screen.getByTestId("preview-diff-cand");
      expect(diff.textContent).toContain("model");
      expect(diff.textContent).toContain("subject");
      expect(screen.queryByTestId("preview-diff-claude-base")).toBeNull();

      // Only the edited column is sent; the server builds the document from the stored file.
      const body = router.previewBodies.at(-1) as {
        editing_id: string | null;
        configuration: { id: string; name: string; agent: Record<string, unknown> };
      };
      expect(Object.keys(body).sort()).toEqual(["configuration", "editing_id"]);
      expect(body.editing_id).toBeNull();
      expect(body.configuration.id).toBe("cand");
      expect(body.configuration.agent.command).toBeUndefined();
    });

    it("points a preview error at the field it names and lists the rest", async () => {
      routeFetch({
        preview: () =>
          previewResult({
            valid: false,
            edited_index: 1,
            configuration_ids: ["claude-base", "cand"],
            errors: [
              { path: "configurations[1].params", message: "params entry 1 is not a parameter of harness: claude-code" },
              { path: "configurations[1].agent.timeout_s", message: "timeout_s must be positive" },
              { path: "configurations[1].mount", message: "mount is only allowed for harness: custom" },
              { path: "configurations[0].model", message: "model is invalid" },
              { path: "tasks", message: "Tasks directory not found" },
            ],
            columns: [],
          }),
      });
      renderForm({ project: project([componentColumn()]) });
      await catalogLoaded();
      fireEvent.change(screen.getByLabelText(/^name/i), { target: { value: "Cand" } });

      const params = await screen.findByTestId("params-editor", {}, SLOW);
      await waitFor(() => expect(within(params).getByText(/is not a parameter of harness/)).toBeTruthy(), SLOW);
      // The timeout message sits directly under the timeout input.
      const timeoutMessage = await screen.findByText("timeout_s must be positive");
      expect(timeoutMessage.previousElementSibling).toBe(screen.getByLabelText(/timeout/i));
      // A column-level message with no field of its own goes to the general list.
      expect(within(screen.getByTestId("config-unplaced-errors")).getByText(/mount is only allowed/)).toBeTruthy();
      // Another column's and the project's problems are listed in the preview.
      expect(within(screen.getByTestId("preview-other-errors")).getByText(/claude-base/)).toBeTruthy();
      expect(within(screen.getByTestId("preview-project-errors")).getByText(/Tasks directory not found/)).toBeTruthy();
    });

    it("does not call the preview route until a member name is stored", async () => {
      useMember(null);
      const router = routeFetch({});
      renderForm({ project: project([componentColumn()]) });
      await catalogLoaded();
      fireEvent.change(screen.getByLabelText(/^name/i), { target: { value: "Cand" } });

      expect(await screen.findByTestId("preview-needs-member")).toBeTruthy();
      await new Promise((resolve) => setTimeout(resolve, 900));
      expect(router.previewBodies).toEqual([]);
    });

    it("shows a failed preview as an error without blocking the form", async () => {
      const router = routeFetch({});
      router.fetch.mockImplementation(async (url: string) => {
        if (url === "/api/harnesses") return { ok: true, status: 200, json: async () => (await import("./column-form-fixtures")).CATALOG };
        if (url === "/api/subjects") return { ok: true, status: 200, json: async () => (await import("./column-form-fixtures")).SUBJECTS };
        return { ok: false, status: 504, json: async () => ({ error: "preview timed out" }) };
      });
      renderForm({});
      await catalogLoaded();
      fireEvent.change(screen.getByLabelText(/^name/i), { target: { value: "Cand" } });

      expect((await screen.findByTestId("preview-failed", {}, SLOW)).textContent).toContain("preview timed out");
      expect((screen.getByRole("button", { name: /save configuration/i }) as HTMLButtonElement).disabled).toBe(false);
    });
  });

  describe("old and preset projects", () => {
    it("shows an argv-only column as custom with its argv, and saves it back unchanged", async () => {
      const router = routeFetch({});
      const argv = ["claude", "-p", "--permission-mode", "acceptEdits", "--max-turns", "10"];
      const existing = column({
        id: "old",
        name: "Old preset",
        role: "candidate",
        agent: {
          name: "claude-code",
          command: argv,
          input_mode: "stdin",
          output_mode: "stdout",
          timeout_s: 900,
          env: { KEEP: "me" },
          required_secrets: ["MICRO_EVAL_SECRET_TOKEN"],
        },
        subject: { kind: "skill", root: "agents-user", path: "dbs-action", version: null },
      });
      renderForm({ existing });
      const select = await catalogLoaded();

      expect(select.value).toBe("custom");
      expect((screen.getByLabelText(/^argv/i) as HTMLTextAreaElement).value).toBe(argv.join("\n"));
      expect(screen.queryByTestId("params-editor")).toBeNull();

      fireEvent.click(screen.getByRole("button", { name: /save configuration/i }));
      await waitFor(() => expect(router.saved).toHaveLength(1));
      const body = router.saved[0] as { agent: Record<string, unknown> } & Record<string, unknown>;
      expect(body.harness).toBeNull();
      expect(body.model).toBeNull();
      expect(body.agent).toEqual({
        name: "claude-code",
        command: argv,
        input_mode: "stdin",
        output_mode: "stdout",
        timeout_s: 900,
        env: { KEEP: "me" },
        required_secrets: ["MICRO_EVAL_SECRET_TOKEN"],
      });
      expect(body.subject).toEqual({ kind: "skill", root: "agents-user", path: "dbs-action", version: null });
      expect(body.role).toBe("candidate");
    });

    it("shows a component column with its harness, model and params, and sends no argv back", async () => {
      const router = routeFetch({});
      renderForm({ existing: componentColumn() });
      const select = await catalogLoaded();

      expect(select.value).toBe("claude-code");
      expect((screen.getByLabelText(/^model$/i) as HTMLInputElement).value).toBe("sonnet");
      expect((screen.getByLabelText("max_turns") as HTMLInputElement).value).toBe("5");
      expect(screen.queryByLabelText(/^argv/i)).toBeNull();

      fireEvent.click(screen.getByRole("button", { name: /save configuration/i }));
      await waitFor(() => expect(router.saved).toHaveLength(1));
      const body = router.saved[0] as { agent: Record<string, unknown> } & Record<string, unknown>;
      expect(body.harness).toBe("claude-code");
      expect(body.model).toBe("sonnet");
      expect(body.params).toEqual({ max_turns: 5 });
      expect(body.agent.command).toBeUndefined();
      expect(body.agent.name).toBe("claude-code");
      expect(() => ConfigurationInputSchema.parse(body)).not.toThrow();
    });

    it("sends environment, mount and untouched env text back unchanged on a no-change save", async () => {
      const router = routeFetch({});
      const existing = column({
        id: "m",
        name: "Mounted",
        harness: "custom",
        agent: {
          name: "wrapper",
          command: ["python", "run.py", "{subject_file}"],
          input_mode: "stdin",
          output_mode: "stdout",
          timeout_s: 60,
          env: { TOKEN: "[REDACTED:MICRO_EVAL_SECRET_TOKEN]" },
          required_secrets: [],
        },
        environment: { isolation_level: "os_policy", trust_level: null, network_policy: "none", resource_limits: null },
        mount: { skill: { target_dir: ".agent/skills" }, instructions: null, prompt: null },
      });
      renderForm({ existing });
      await catalogLoaded();

      // The redacted value is shown as the placeholder, never as a value.
      expect((screen.getByLabelText(/environment variables/i) as HTMLTextAreaElement).value).toBe(
        "TOKEN=[REDACTED:MICRO_EVAL_SECRET_TOKEN]",
      );
      fireEvent.click(screen.getByRole("button", { name: /save configuration/i }));
      await waitFor(() => expect(router.saved).toHaveLength(1));
      const body = router.saved[0] as { agent: Record<string, unknown> } & Record<string, unknown>;
      expect(body.harness).toBe("custom");
      expect(body.agent.env).toEqual({ TOKEN: "[REDACTED:MICRO_EVAL_SECRET_TOKEN]" });
      expect(body.environment).toMatchObject({ isolation_level: "os_policy", network_policy: "none" });
      expect(body.mount).toMatchObject({ skill: { target_dir: ".agent/skills" } });
    });
  });

  describe("id and name", () => {
    it("blocks submit and shows a message when the id is invalid", async () => {
      const router = routeFetch({});
      renderForm({});
      await catalogLoaded();

      fireEvent.change(screen.getByLabelText(/^name/i), { target: { value: "Bad id" } });
      fireEvent.change(screen.getByLabelText(/^id/i), { target: { value: "a b/c" } });
      fireEvent.click(screen.getByRole("button", { name: /save configuration/i }));

      expect(await screen.findByText(/invalid configuration id/i)).toBeTruthy();
      expect(router.saved).toEqual([]);
    });

    it("locks the id while editing and not while adding", async () => {
      routeFetch({});
      const { unmount } = renderForm({ existing: componentColumn() });
      await catalogLoaded();
      expect((screen.getByLabelText(/^id/i) as HTMLInputElement).readOnly).toBe(true);
      unmount();
      renderForm({});
      await catalogLoaded();
      expect((screen.getByLabelText(/^id/i) as HTMLInputElement).readOnly).toBe(false);
    });
  });

  it("tells which secret env entries a duplicate did not copy", async () => {
    routeFetch({});
    const source = componentColumn({
      agent: { ...componentColumn().agent, env: { TOKEN: "[REDACTED:MICRO_EVAL_SECRET_A]", KEEP: "1" } },
    });
    renderForm({ duplicateOf: source, project: project([source]) });
    await catalogLoaded();
    expect(screen.getByTestId("config-env-dropped").textContent).toContain("TOKEN");
    expect((screen.getByLabelText(/environment variables/i) as HTMLTextAreaElement).value).toBe("KEEP=1");
  });

  it("asks for a member name on save and then saves with it", async () => {
    useMember(null);
    const router = routeFetch({});
    renderForm({});
    await catalogLoaded();
    fireEvent.change(screen.getByLabelText(/^name/i), { target: { value: "Plain" } });
    fireEvent.click(screen.getByRole("button", { name: /save configuration/i }));

    fireEvent.change(await screen.findByPlaceholderText(/your name/i), { target: { value: "Bob" } });
    fireEvent.click(screen.getByRole("button", { name: /save & submit/i }));

    await waitFor(() => expect(router.saved).toHaveLength(1));
    const putCall = router.fetch.mock.calls.find(([, init]) => (init as RequestInit | undefined)?.method === "PUT");
    expect((putCall?.[1] as RequestInit).headers).toMatchObject({ "X-Micro-Eval-Member": "Bob" });
  });
});
