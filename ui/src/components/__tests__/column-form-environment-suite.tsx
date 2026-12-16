/**
 * GRO-1298: shared suite for the environment section and custom mount editor.
 * The main form and the prototype form share the hook and the section
 * component, so both run this suite (the prototype run is dev-only). The
 * effective values and their layer come from the preview; the browser only
 * shows them and sends what the user set.
 */

// Not a test file: callers must mock next/navigation themselves.
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup, within } from "@testing-library/react";
import { MEMBER_NAME_KEY } from "@/lib/member-identity";
import type { ReactElement } from "react";
import type { ConfigurationDraft, ProjectDraft } from "@/lib/project-schema";
import {
  column,
  componentColumn,
  effectiveEnvironment,
  memoryStorage,
  previewResult,
  project,
  routeFetch,
} from "./column-form-fixtures";

export type FormFactory = (existing: ConfigurationDraft | null, draft: ProjectDraft, onProjectUpdated?: () => void) => ReactElement;

const SLOW = { timeout: 4000 };

function useMember() {
  Object.defineProperty(window, "localStorage", {
    value: memoryStorage({ [MEMBER_NAME_KEY]: "Alice" }),
    configurable: true,
    writable: true,
  });
}

function field(id: string): HTMLInputElement | HTMLSelectElement {
  const el = document.getElementById(id);
  if (!el) throw new Error(`no element #${id}`);
  return el as HTMLInputElement | HTMLSelectElement;
}

function submitButton(): HTMLButtonElement {
  const button = document.querySelector('button[type="submit"]');
  if (!button) throw new Error("no submit button");
  return button as HTMLButtonElement;
}

async function ready() {
  const select = (await screen.findByLabelText(/harness/i, { selector: "select" })) as HTMLSelectElement;
  await waitFor(() => expect(select.disabled).toBe(false));
  return select;
}

const twoColumns = () => [componentColumn({ id: "base", name: "Base" }), componentColumn({ id: "cand", name: "Cand", role: "candidate" })];

export function environmentSuite(name: string, make: FormFactory) {
  describe(`environment section and mount editor (${name} form)`, () => {
    beforeEach(useMember);
    afterEach(() => {
      cleanup();
      vi.restoreAllMocks();
    });

    it("shows the effective value and the layer it comes from, from the preview", async () => {
      routeFetch({
        preview: () =>
          previewResult({
            edited_index: 1,
            configuration_ids: ["base", "cand"],
            columns: [
              { id: "base", harness: "claude-code", model: "sonnet", params: {}, argv: ["claude"], differing_dimensions: null, environment: null },
              {
                id: "cand",
                harness: "claude-code",
                model: "sonnet",
                params: {},
                argv: ["claude"],
                differing_dimensions: ["environment"],
                environment: effectiveEnvironment({
                  network_policy: { value: "none", source: "column" },
                  isolation_level: { value: "os_policy", source: "defaults" },
                }),
              },
            ],
          }),
      });
      render(make(componentColumn({ id: "cand", name: "Cand" }), project(twoColumns())));
      await ready();

      const section = await screen.findByTestId("environment-section", {}, SLOW);
      await waitFor(() => expect(within(section).getByTestId("env-source-network_policy").dataset.source).toBe("column"), SLOW);
      expect(within(section).getByTestId("env-effective-network_policy").textContent).toContain("none");
      expect(within(section).getByTestId("env-source-isolation_level").dataset.source).toBe("defaults");
      expect(within(section).getByTestId("env-source-trust_level").dataset.source).toBe("builtin");
      // The preview names the environment as a differing dimension.
      expect(screen.getByTestId("preview-diff-cand").textContent).toContain("environment");
    });

    it("sends a column override on save and drops back to inherit when cleared", async () => {
      const router = routeFetch({});
      render(make(null, project(twoColumns())));
      await ready();
      fireEvent.change(screen.getByLabelText(/^name/i), { target: { value: "Offline" } });

      fireEvent.change(field("config-env-network_policy"), { target: { value: "none" } });
      fireEvent.change(field("config-env-memory_mb"), { target: { value: "512" } });
      await waitFor(() => {
        const body = router.previewBodies.at(-1) as { configuration: { environment: unknown } };
        expect(body.configuration.environment).toEqual({
          isolation_level: null,
          trust_level: null,
          network_policy: "none",
          resource_limits: { memory_mb: 512, cpu_cores: null },
        });
      }, SLOW);

      fireEvent.change(field("config-env-network_policy"), { target: { value: "" } });
      fireEvent.change(field("config-env-memory_mb"), { target: { value: "" } });
      fireEvent.click(submitButton());
      await waitFor(() => expect(router.saved).toHaveLength(1));
      expect(router.saved[0].environment).toBeNull();
    });

    it("previews unsaved project defaults and saves them with the separate button", async () => {
      const afterDefaults = project(twoColumns());
      const router = routeFetch({ afterDefaultsSave: afterDefaults });
      const onProjectUpdated = vi.fn();
      render(make(componentColumn({ id: "cand" }), project(twoColumns()), onProjectUpdated));
      await ready();

      const save = screen.getByTestId("defaults-save") as HTMLButtonElement;
      expect(save.disabled).toBe(true);
      fireEvent.change(field("defaults-env-network_policy"), { target: { value: "none" } });
      expect(save.disabled).toBe(false);
      await waitFor(() => {
        const body = router.previewBodies.at(-1) as Record<string, unknown>;
        expect(body.defaults_environment).toMatchObject({ network_policy: "none" });
      }, SLOW);

      fireEvent.click(save);
      await waitFor(() => expect(router.defaultsSaved).toHaveLength(1));
      expect(router.defaultsSaved[0]).toMatchObject({
        environment: { isolation_level: null, trust_level: null, network_policy: "none", resource_limits: null },
      });
      await waitFor(() => expect(onProjectUpdated).toHaveBeenCalledWith(afterDefaults));
      // Saving the column never touches the project defaults.
      expect(router.saved).toHaveLength(0);
    });

    it("sends nothing for the environment on an open-then-save of a column without one", async () => {
      const router = routeFetch({});
      const existing = componentColumn({ id: "cand" });
      render(make(existing, project([existing])));
      await ready();
      fireEvent.click(submitButton());
      await waitFor(() => expect(router.saved).toHaveLength(1));
      expect(router.saved[0].environment).toBeNull();
      expect(router.saved[0].mount).toBeNull();
      expect(router.defaultsSaved).toHaveLength(0);
      expect(router.previewBodies.every((b) => !("defaults_environment" in b))).toBe(true);
    });

    it("edits the three mount forms of a custom column and shows an illegal path at its field", async () => {
      const router = routeFetch({
        preview: (body) => {
          const mount = (body.configuration as { mount?: { skill?: { target_dir?: string } } } | undefined)?.mount;
          return mount?.skill?.target_dir === "/etc"
            ? previewResult({
                valid: false,
                edited_index: 0,
                configuration_ids: ["mine"],
                errors: [{ path: "configurations[0].mount.skill.target_dir", message: "mount.skill.target_dir must be a relative path" }],
              })
            : previewResult({ edited_index: 0, configuration_ids: ["mine"] });
        },
      });
      const existing = column({ id: "mine", name: "Mine", harness: "custom" });
      render(make(existing, project([existing])));
      await ready();

      const editor = screen.getByTestId("mount-editor");
      fireEvent.change(field("config-mount-skill"), { target: { value: "/etc" } });
      await waitFor(() => expect(within(editor).getByText(/must be a relative path/)).toBeTruthy(), SLOW);

      fireEvent.change(field("config-mount-skill"), { target: { value: ".my-agent/skills" } });
      fireEvent.change(field("config-mount-instructions"), { target: { value: "AGENT.md" } });
      fireEvent.click(field("config-mount-prompt"));
      await waitFor(() => expect(within(editor).queryByText(/must be a relative path/)).toBeNull(), SLOW);

      fireEvent.click(submitButton());
      await waitFor(() => expect(router.saved).toHaveLength(1));
      expect(router.saved[0].mount).toEqual({
        skill: { target_dir: ".my-agent/skills" },
        instructions: { target_file: "AGENT.md" },
        prompt: {},
      });
    });

    it("offers no mount editor for a catalog harness", async () => {
      routeFetch({});
      const existing = componentColumn({ id: "cand" });
      render(make(existing, project([existing])));
      await ready();
      expect(screen.queryByTestId("mount-editor")).toBeNull();
    });
  });
}
