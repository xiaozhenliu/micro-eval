/**
 * Shared fixtures for the component-form tests (GRO-1297): the harness
 * catalog (the Python golden file), a subject listing, project drafts and a
 * fetch router that records what the form sends.
 */
import fs from "node:fs";
import path from "node:path";
import { vi } from "vitest";
import type { ConfigurationDraft, ProjectDraft } from "@/lib/project-schema";
import type { ColumnPreview, EnvironmentPreview, EnvironmentSource } from "@/lib/preview-schema";

export const CATALOG = JSON.parse(
  fs.readFileSync(path.resolve(__dirname, "../../../../tests/contract/golden/harness-catalog.json"), "utf-8"),
);

export const SUBJECTS = {
  schema_version: "1.0",
  roots: [{ alias: "agents-user", available: true, subject_count: 2, truncated: false }],
  subjects: [
    {
      id: "agents-user:release-notes",
      alias: "agents-user",
      relative_path: "release-notes",
      name: "release-notes",
      version: "1.0",
      digest: "a".repeat(64),
    },
    {
      id: "agents-user:dbs-action",
      alias: "agents-user",
      relative_path: "dbs-action",
      name: "dbs-action",
      version: null,
      digest: "b".repeat(64),
    },
  ],
  skipped: [],
  skipped_truncated: false,
  truncated: false,
};

export function column(overrides: Record<string, unknown> = {}): ConfigurationDraft {
  return {
    id: "a",
    name: "A",
    agent: {
      name: "echo",
      command: ["cat"],
      input_mode: "stdin",
      output_mode: "stdout",
      timeout_s: 60,
      env: {},
      required_secrets: [],
    },
    repetitions: 1,
    role: null,
    skills_profile: {},
    parameters: {},
    subject: null,
    harness: null,
    model: null,
    params: {},
    environment: null,
    mount: null,
    ...overrides,
  } as unknown as ConfigurationDraft;
}

/** A column of a catalog harness, as `config show` dumps it (derived argv included). */
export function componentColumn(overrides: Record<string, unknown> = {}): ConfigurationDraft {
  return column({
    id: "claude-base",
    name: "Claude base",
    harness: "claude-code",
    model: "sonnet",
    params: { max_turns: 5 },
    role: "baseline",
    agent: {
      name: "claude-code",
      command: ["claude", "-p", "--model=sonnet", "--max-turns", "5"],
      input_mode: "stdin",
      output_mode: "stdout",
      timeout_s: 900,
      env: {},
      required_secrets: [],
    },
    ...overrides,
  });
}

export function project(configurations: ConfigurationDraft[], tasks: string[] = ["tasks/t1.yaml"]): ProjectDraft {
  return {
    schema_version: "1.0",
    project_name: "demo",
    description: "",
    defaults: { environment: null },
    configurations,
    configuration_errors: [],
    tasks: tasks.map((p) => ({ path: p, task: null, error: null })),
    warnings: [],
  } as unknown as ProjectDraft;
}

/** Effective environment of a preview column: each field from `source`, or as `fields` says. */
export function effectiveEnvironment(
  fields: Partial<Record<keyof EnvironmentPreview, { value: string | Record<string, number | string> | null; source: EnvironmentSource }>> = {},
): EnvironmentPreview {
  const builtin = {
    isolation_level: { value: "logical", source: "builtin" as const },
    trust_level: { value: "trusted", source: "builtin" as const },
    network_policy: { value: null, source: "builtin" as const },
    resource_limits: { value: {}, source: "builtin" as const },
  };
  const merged = { ...builtin, ...fields };
  return Object.fromEntries(
    Object.entries(merged).map(([name, entry]) => [name, { ...entry, varies_by_task: false }]),
  ) as EnvironmentPreview;
}

export function previewResult(overrides: Partial<ColumnPreview> = {}): ColumnPreview {
  return {
    schema_version: "1.0",
    valid: true,
    errors: [],
    warnings: [],
    baseline_id: null,
    columns: [],
    edited_index: -1,
    configuration_ids: [],
    ...overrides,
  };
}

interface Router {
  fetch: ReturnType<typeof vi.fn>;
  /** Parsed JSON bodies of the preview requests, in order. */
  previewBodies: Record<string, unknown>[];
  /** Parsed JSON bodies of the configuration PUTs, in order. */
  saved: Record<string, unknown>[];
  /** Parsed JSON bodies of the project defaults PUTs, in order. */
  defaultsSaved: Record<string, unknown>[];
}

/**
 * Stubs fetch with the catalog, the subject listing, a preview answered by
 * `preview(body)` and a PUT that answers with `afterSave`.
 */
export function routeFetch(options: {
  preview?: (body: Record<string, unknown>) => ColumnPreview;
  afterSave?: ProjectDraft;
  /** Answer of the project defaults PUT. */
  afterDefaultsSave?: ProjectDraft;
  catalogStatus?: number;
}): Router {
  const previewBodies: Record<string, unknown>[] = [];
  const saved: Record<string, unknown>[] = [];
  const defaultsSaved: Record<string, unknown>[] = [];
  const reply = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/harnesses") {
      return options.catalogStatus && options.catalogStatus >= 400
        ? reply({ error: "harness catalog unavailable" }, options.catalogStatus)
        : reply(CATALOG);
    }
    if (url === "/api/subjects") return reply(SUBJECTS);
    if (url.endsWith("/project/preview-column")) {
      const body = JSON.parse(String(init?.body));
      previewBodies.push(body);
      return reply((options.preview ?? (() => previewResult()))(body));
    }
    if (url.endsWith("/project/configurations") && init?.method === "PUT") {
      saved.push(JSON.parse(String(init.body)));
      return reply(options.afterSave ?? project([]));
    }
    if (url.endsWith("/project/defaults") && init?.method === "PUT") {
      defaultsSaved.push(JSON.parse(String(init.body)));
      return reply(options.afterDefaultsSave ?? project([]));
    }
    return reply({ error: `unexpected ${url}` }, 500);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetch: fetchMock, previewBodies, saved, defaultsSaved };
}

export function memoryStorage(initial: Record<string, string> = {}): Storage {
  const store = new Map<string, string>(Object.entries(initial));
  return {
    getItem: (key: string) => (store.has(key) ? store.get(key)! : null),
    setItem: (key: string, value: string) => void store.set(key, value),
    removeItem: (key: string) => void store.delete(key),
    clear: () => store.clear(),
    key: (index: number) => Array.from(store.keys())[index] ?? null,
    get length() {
      return store.size;
    },
  };
}
