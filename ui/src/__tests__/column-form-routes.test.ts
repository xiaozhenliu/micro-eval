// @vitest-environment node
/**
 * GRO-1297 route contract tests for the component form: the real route
 * handlers (project read, configuration PUT, column preview POST) run against a real
 * Team Server data root and the real Python CLI. The pure form rules
 * (lib/column-form.ts) build every payload, exactly as the form does.
 *
 *  - "open then save with no change" leaves eval.yaml semantically unchanged,
 *    for the example projects and for an old quick-compare project (argv
 *    columns, no harness);
 *  - a column built from component fields saves as harness / model / params
 *    only (no argv) and previews its derived argv;
 *  - the preview maps an error onto the field it names and reports the
 *    dimension in which two columns differ;
 *  - declared secrets never come back through the preview.
 *
 * Acceptance coverage written after the implementation (no TDD).
 */

import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {
  columnToInput,
  initialColumnState,
  mapPreviewErrors,
  withHarness,
  withParam,
} from "@/lib/column-form";
import { ColumnPreviewSchema } from "@/lib/preview-schema";
import { ConfigurationInputSchema, ProjectDraftSchema, type ConfigurationDraft, type ProjectDraft } from "@/lib/project-schema";
import { GET as getProject } from "@/app/api/workspaces/[id]/project/route";
import { PUT as putConfiguration } from "@/app/api/workspaces/[id]/project/configurations/route";
import { POST as postPreview } from "@/app/api/workspaces/[id]/project/preview-column/route";
import { PUT as putDefaults } from "@/app/api/workspaces/[id]/project/defaults/route";

const REPO_ROOT = path.resolve(__dirname, "../../..");
const EXAMPLES = path.join(REPO_ROOT, "examples");
const SECRET = "s3cr3t-column-form-value-9d2f";

let dataRoot: string;
const saved = { ...process.env };
let counter = 0;

function ctx(id: string) {
  return { params: Promise.resolve({ id }) };
}

function jsonRequest(url: string, method: string, body: unknown): Request {
  return new Request(url, {
    method,
    headers: { "content-type": "application/json", "x-micro-eval-member": "tester" },
    body: JSON.stringify(body),
  });
}

/** Creates a workspace in the data root from files (or a copied example directory). */
function makeWorkspace(source: { files: Record<string, string> } | { copy: string }): { id: string; dir: string } {
  counter += 1;
  const n = String(counter).padStart(2, "0");
  const id = `ws-20261007T0000${n}Z-abcdef${n}`;
  const dir = path.join(dataRoot, "workspaces", id);
  fs.mkdirSync(dir, { recursive: true });
  if ("copy" in source) {
    fs.cpSync(source.copy, dir, {
      recursive: true,
      filter: (src) => !/node_modules|\.micro-eval|__pycache__/.test(src),
    });
  } else {
    for (const [rel, content] of Object.entries(source.files)) {
      fs.mkdirSync(path.dirname(path.join(dir, rel)), { recursive: true });
      fs.writeFileSync(path.join(dir, rel), content);
    }
  }
  fs.writeFileSync(
    path.join(dir, "workspace.json"),
    JSON.stringify({
      schema_version: "1.0",
      workspace_id: id,
      name: "contract",
      owner: "tester",
      created_at: "2026-10-07T00:00:00Z",
      status: "active",
    }),
  );
  return { id, dir };
}

/** eval.yaml as parsed data (through Python's YAML, so the comparison is semantic). */
function readYaml(file: string): unknown {
  const out = execFileSync(
    "uv",
    ["run", "python", "-c", "import sys, json, yaml; print(json.dumps(yaml.safe_load(open(sys.argv[1])), sort_keys=True))", file],
    { encoding: "utf-8" },
  );
  return JSON.parse(out);
}

async function readDraft(id: string): Promise<ProjectDraft> {
  const res = await getProject(new Request(`http://localhost/api/workspaces/${id}/project`), ctx(id));
  expect(res.status).toBe(200);
  return ProjectDraftSchema.parse(await res.json());
}

async function saveColumn(id: string, payload: unknown): Promise<Response> {
  return putConfiguration(jsonRequest(`http://localhost/api/workspaces/${id}/project/configurations`, "PUT", payload), ctx(id));
}

/** What the form sends: the edited column only; the server builds the document. */
async function preview(id: string, editingId: string | null, configuration: unknown) {
  const res = await postPreview(
    jsonRequest(`http://localhost/api/workspaces/${id}/project/preview-column`, "POST", {
      editing_id: editingId,
      configuration,
    }),
    ctx(id),
  );
  expect(res.status).toBe(200);
  return ColumnPreviewSchema.parse(await res.json());
}

/** The payload the form sends when a stored column is opened and saved untouched. */
function untouchedPayload(column: ConfigurationDraft) {
  return ConfigurationInputSchema.parse(columnToInput(initialColumnState(column), column, column.harness ?? null));
}

/** Old (I9.1) quick compare output: argv columns, no harness, subject roots by alias. */
const OLD_QUICK_COMPARE = `# Generated by micro-eval quick compare. This is a normal project; edit it freely.
project_name: quick-compare
description: old quick compare project
configurations:
  - id: a
    name: A · none
    role: baseline
    repetitions: 1
    agent:
      name: claude-code
      command: [claude, -p, --setting-sources, project, --output-format, json, --permission-mode, acceptEdits, --max-turns, '10']
      input_mode: stdin
      output_mode: stdout
      timeout_s: 900
      env: {}
      required_secrets: []
  - id: b
    name: B · release-notes
    role: candidate
    repetitions: 1
    agent:
      name: claude-code
      command: [claude, -p, --setting-sources, project, --output-format, json, --permission-mode, acceptEdits, --max-turns, '10']
      input_mode: stdin
      output_mode: stdout
      timeout_s: 900
      env: {}
      required_secrets: []
    subject:
      kind: skill
      root: project
      path: skills/release-notes
evaluation:
  decision_threshold: 0.6
tasks:
  - tasks/prompt.yaml
`;
const TASK = "id: prompt\nname: Prompt\ninput_payload: hello\ntags: [quick-compare]\n";

const COMPONENT_PROJECT = `project_name: component-demo
configurations:
  - id: base
    role: baseline
    harness: echo
    agent: {timeout_s: 30}
  - id: cand
    role: candidate
    harness: echo
    agent: {timeout_s: 30}
tasks:
  - tasks/prompt.yaml
`;

const PROJECT_WITH_DEFAULTS = `project_name: defaults-demo
defaults:
  environment:
    isolation_level: os_policy
    network_policy: none
configurations:
  - id: base
    role: baseline
    harness: echo
    agent: {timeout_s: 30}
  - id: cand
    role: candidate
    harness: echo
    agent: {timeout_s: 30}
tasks:
  - tasks/prompt.yaml
`;

const PROJECT_WITH_SPACED_MODEL = `project_name: spaced-model
configurations:
  - id: base
    role: baseline
    harness: claude-code
    model: " sonnet "
    agent: {timeout_s: 30}
tasks:
  - tasks/prompt.yaml
`;

const PROJECT_WITH_SECRET_ENV = `project_name: secret-env
configurations:
  - id: base
    role: baseline
    harness: echo
    agent:
      timeout_s: 30
      env: {TOKEN: "${SECRET}", PLAIN: "1"}
tasks:
  - tasks/prompt.yaml
`;

beforeAll(() => {
  dataRoot = fs.mkdtempSync(path.join(os.tmpdir(), "column-form-routes-"));
  process.env.MICRO_EVAL_SERVER_MODE = "true";
  process.env.MICRO_EVAL_DATA_ROOT = dataRoot;
  process.env.MICRO_EVAL_SECRET_COLUMN_FORM_TEST = SECRET;
});

afterAll(() => {
  process.env = { ...saved };
  fs.rmSync(dataRoot, { recursive: true, force: true });
});

describe("open then save with no change", () => {
  const exampleDirs = fs
    .readdirSync(EXAMPLES, { withFileTypes: true })
    .filter((entry) => entry.isDirectory())
    .map((entry) => path.join(EXAMPLES, entry.name))
    .filter((dir) => fs.existsSync(path.join(dir, "eval.yaml")));

  it("covers at least the quick-compare example", () => {
    expect(exampleDirs.map((dir) => path.basename(dir))).toContain("skill-quick-compare");
  });

  it.each(exampleDirs.map((dir) => [path.basename(dir), dir]))(
    "example project %s keeps eval.yaml unchanged",
    async (_name, dir) => {
      const ws = makeWorkspace({ copy: dir });
      const before = readYaml(path.join(ws.dir, "eval.yaml"));
      const draft = await readDraft(ws.id);
      for (const column of draft.configurations) {
        const res = await saveColumn(ws.id, untouchedPayload(column));
        expect(res.status, JSON.stringify(await res.clone().json())).toBe(200);
      }
      expect(readYaml(path.join(ws.dir, "eval.yaml"))).toEqual(before);
      expect(await readDraft(ws.id)).toEqual(draft);
      expect(fs.readFileSync(path.join(ws.dir, "eval.yaml"), "utf-8").length).toBeGreaterThan(0);
    },
    120_000,
  );

  it("an old quick-compare project (argv columns, no harness) keeps eval.yaml unchanged", async () => {
    const ws = makeWorkspace({
      files: {
        "eval.yaml": OLD_QUICK_COMPARE,
        "tasks/prompt.yaml": TASK,
        "skills/release-notes/SKILL.md": "---\nname: release-notes\n---\nbody\n",
      },
    });
    const before = readYaml(path.join(ws.dir, "eval.yaml"));
    const draft = await readDraft(ws.id);
    expect(draft.configurations.map((c) => c.harness)).toEqual([null, null]);
    for (const column of draft.configurations) {
      const res = await saveColumn(ws.id, untouchedPayload(column));
      expect(res.status, JSON.stringify(await res.clone().json())).toBe(200);
    }
    expect(readYaml(path.join(ws.dir, "eval.yaml"))).toEqual(before);
  }, 120_000);

  it("a column whose model has surrounding spaces keeps eval.yaml unchanged", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": PROJECT_WITH_SPACED_MODEL, "tasks/prompt.yaml": TASK } });
    const before = readYaml(path.join(ws.dir, "eval.yaml"));
    const draft = await readDraft(ws.id);
    expect(draft.configurations[0].model).toBe(" sonnet ");
    const res = await saveColumn(ws.id, untouchedPayload(draft.configurations[0]));
    expect(res.status, JSON.stringify(await res.clone().json())).toBe(200);
    expect(readYaml(path.join(ws.dir, "eval.yaml"))).toEqual(before);
  }, 120_000);

  it("a component-form project keeps eval.yaml semantically unchanged", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": COMPONENT_PROJECT, "tasks/prompt.yaml": TASK } });
    const before = readYaml(path.join(ws.dir, "eval.yaml"));
    const draft = await readDraft(ws.id);
    expect(draft.configurations.map((c) => c.harness)).toEqual(["echo", "echo"]);
    for (const column of draft.configurations) {
      const res = await saveColumn(ws.id, untouchedPayload(column));
      expect(res.status, JSON.stringify(await res.clone().json())).toBe(200);
    }
    expect(readYaml(path.join(ws.dir, "eval.yaml"))).toEqual(before);
    expect(await readDraft(ws.id)).toEqual(draft);
  }, 120_000);
});

describe("saving a component-form configuration", () => {
  it("writes harness, model and params without an argv, and the draft shows the derived argv", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": COMPONENT_PROJECT, "tasks/prompt.yaml": TASK } });
    const catalogHarness = { id: "claude-code", accepts_model: true } as never;
    let state = withHarness(initialColumnState(null), "claude-code", catalogHarness);
    state = {
      ...state,
      id: "claude-sonnet",
      name: "Claude Sonnet",
      model: "sonnet",
      params: withParam(
        withParam({}, { name: "max_turns", type: "integer", default: 10, choices: [], minimum: 1, maximum: 200, description: "" }, 5),
        { name: "permission_mode", type: "enum", default: "acceptEdits", choices: [], minimum: null, maximum: null, description: "" },
        "plan",
      ),
    };
    const payload = ConfigurationInputSchema.parse(columnToInput(state, null, "claude-code"));
    expect(payload.agent.command).toBeUndefined();

    const res = await saveColumn(ws.id, payload);
    expect(res.status, JSON.stringify(await res.clone().json())).toBe(200);

    const written = readYaml(path.join(ws.dir, "eval.yaml")) as { configurations: Record<string, unknown>[] };
    const entry = written.configurations.find((c) => c.id === "claude-sonnet") as Record<string, unknown>;
    expect(entry.harness).toBe("claude-code");
    expect(entry.model).toBe("sonnet");
    expect(entry.params).toEqual({ max_turns: 5, permission_mode: "plan" });
    expect(entry.agent).not.toHaveProperty("command");

    const draft = await readDraft(ws.id);
    const column = draft.configurations.find((c) => c.id === "claude-sonnet");
    expect(column?.agent.command).toContain("--model=sonnet");
    expect(column?.agent.command).toContain("5");
  }, 120_000);
});

describe("duplicating a column with a redacted secret env entry", () => {
  it("saves the copy without the secret entry and leaves the original alone", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": PROJECT_WITH_SECRET_ENV, "tasks/prompt.yaml": TASK } });
    const project = await readDraft(ws.id);
    const source = project.configurations[0];
    expect(source.agent.env.TOKEN).toMatch(/^\[REDACTED:/);

    const state = initialColumnState(source, { duplicate: { nameSuffix: " copy", takenIds: ["base"] } });
    expect(state.droppedSecretEnvKeys).toEqual(["TOKEN"]);
    const res = await saveColumn(ws.id, ConfigurationInputSchema.parse(columnToInput(state, source, "echo")));
    const body = JSON.stringify(await res.clone().json());
    expect(res.status, body).toBe(200);
    expect(body).not.toContain(SECRET);

    const written = readYaml(path.join(ws.dir, "eval.yaml")) as {
      configurations: { id: string; agent: { env?: Record<string, string> } }[];
    };
    const copy = written.configurations.find((c) => c.id === "base-copy")!;
    expect(copy.agent.env ?? {}).toEqual({ PLAIN: "1" });
    expect(written.configurations.find((c) => c.id === "base")!.agent.env).toEqual({ TOKEN: SECRET, PLAIN: "1" });
    expect(JSON.stringify(await readDraft(ws.id))).not.toContain(SECRET);
  }, 120_000);
});

describe("preview", () => {
  it("shows the derived argv and the dimension two columns differ in", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": COMPONENT_PROJECT, "tasks/prompt.yaml": TASK } });
    const project = await readDraft(ws.id);
    const candidate = project.configurations.find((c) => c.id === "cand")!;
    const state = { ...initialColumnState(candidate), timeoutS: 99 };
    const mine = columnToInput(state, candidate, "echo");

    const result = await preview(ws.id, "cand", mine);
    expect(result.valid).toBe(true);
    expect(result.baseline_id).toBe("base");
    const [base, cand] = result.columns;
    expect(base.argv).not.toBeNull();
    expect(cand.argv).toEqual(base.argv);
    expect(base.differing_dimensions).toBeNull();
    // Only the timeout differs, and it belongs to the agent dimension.
    expect(cand.differing_dimensions).toEqual(["agent"]);
  }, 120_000);

  it("keeps the project-level defaults, so an environment override is a differing dimension", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": PROJECT_WITH_DEFAULTS, "tasks/prompt.yaml": TASK } });
    const project = await readDraft(ws.id);
    const candidate = project.configurations.find((c) => c.id === "cand")!;
    const mine = {
      ...columnToInput(initialColumnState(candidate), candidate, "echo"),
      environment: { isolation_level: "logical", trust_level: null, network_policy: null, resource_limits: null },
    };

    const result = await preview(ws.id, "cand", mine);
    expect(result.errors).toEqual([]);
    expect(result.columns[1].differing_dimensions).toEqual(["environment"]);
  }, 120_000);

  it("previews a project whose network policy equals a declared secret value", async () => {
    // The project value "none" is also the value of a declared secret; the
    // stored settings stay on the server, so nothing is rewritten on the way.
    process.env.MICRO_EVAL_SECRET_POLICY_TEST = "none";
    try {
      const ws = makeWorkspace({ files: { "eval.yaml": PROJECT_WITH_DEFAULTS, "tasks/prompt.yaml": TASK } });
      const project = await readDraft(ws.id);
      const candidate = project.configurations.find((c) => c.id === "cand")!;
      const mine = columnToInput(initialColumnState(candidate), candidate, "echo");
      const result = await preview(ws.id, "cand", mine);
      expect(result.errors).toEqual([]);
      expect(result.valid).toBe(true);
      expect(JSON.stringify(project)).not.toContain("REDACTED");
    } finally {
      delete process.env.MICRO_EVAL_SECRET_POLICY_TEST;
    }
  }, 120_000);

  it("reports the subject as the differing dimension when only the subject differs", async () => {
    const ws = makeWorkspace({
      files: {
        "eval.yaml": COMPONENT_PROJECT,
        "tasks/prompt.yaml": TASK,
        "skills/release-notes/SKILL.md": "---\nname: release-notes\n---\nbody\n",
      },
    });
    const project = await readDraft(ws.id);
    const candidate = project.configurations.find((c) => c.id === "cand")!;
    const state = {
      ...initialColumnState(candidate),
      subject: { kind: "skill" as const, root: "project", path: "skills/release-notes", version: null },
    };
    const result = await preview(ws.id, "cand", columnToInput(state, candidate, "echo"));
    expect(result.errors).toEqual([]);
    expect(result.columns[1].differing_dimensions).toEqual(["subject"]);
  }, 120_000);

  it("maps an error onto the field it names", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": COMPONENT_PROJECT, "tasks/prompt.yaml": TASK } });
    const project = await readDraft(ws.id);
    const candidate = project.configurations.find((c) => c.id === "cand")!;
    // A param the echo harness does not have.
    const state = { ...initialColumnState(candidate), params: { not_a_param: 1 } };
    const mine = columnToInput(state, candidate, "echo");

    const result = await preview(ws.id, "cand", mine);
    expect(result.valid).toBe(false);
    expect(result.edited_index).toBe(1);
    expect(result.configuration_ids).toEqual(["base", "cand"]);
    const mapped = mapPreviewErrors(result.errors, result.edited_index, result.configuration_ids);
    expect(mapped.others).toEqual([]);
    expect(mapped.mine.some((issue) => issue.path === "params")).toBe(true);
    // The unknown param name is not echoed back.
    expect(JSON.stringify(result)).not.toContain("not_a_param");
  }, 120_000);

  it("never returns a declared secret value", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": COMPONENT_PROJECT, "tasks/prompt.yaml": TASK } });
    const project = await readDraft(ws.id);
    const candidate = project.configurations.find((c) => c.id === "cand")!;
    // A model that carries the declared secret (a plan error that names the secret, not its value).
    const state = { ...initialColumnState(candidate), model: `x-${SECRET}` };
    const mine = columnToInput(state, candidate, "claude-code");
    const result = await preview(ws.id, "cand", { ...mine, harness: "claude-code" });
    const text = JSON.stringify(result);
    expect(text).not.toContain(SECRET);
    // The value was in the draft and was masked, not dropped.
    expect(text).toContain("MICRO_EVAL_SECRET_COLUMN_FORM_TEST");
  }, 120_000);

  it("merges a placeholder env value with the stored one and never returns the secret", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": PROJECT_WITH_SECRET_ENV, "tasks/prompt.yaml": TASK } });
    const project = await readDraft(ws.id);
    const source = project.configurations.find((c) => c.id === "base")!;
    // The form sends the redacted entry back untouched.
    expect(source.agent.env.TOKEN).toMatch(/^\[REDACTED:/);
    const mine = columnToInput(initialColumnState(source), source, "echo");
    const res = await postPreview(
      jsonRequest(`http://localhost/api/workspaces/${ws.id}/project/preview-column`, "POST", {
        editing_id: "base",
        configuration: mine,
      }),
      ctx(ws.id),
    );
    const body = await res.text();
    expect(res.status).toBe(200);
    expect(body).not.toContain(SECRET);
    expect(ColumnPreviewSchema.parse(JSON.parse(body)).errors).toEqual([]);
  }, 120_000);

  it("rejects a body that is not the edited column shape", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": COMPONENT_PROJECT, "tasks/prompt.yaml": TASK } });
    const res = await postPreview(
      jsonRequest(`http://localhost/api/workspaces/${ws.id}/project/preview-column`, "POST", { configuration: [] }),
      ctx(ws.id),
    );
    expect(res.status).toBe(400);
  }, 120_000);
});

// ---------------------------------------------------------------------------
// GRO-1298: environment section and project defaults
// ---------------------------------------------------------------------------

const NUMERIC_SECRET_PROJECT = `project_name: numeric-secret
defaults:
  environment:
    isolation_level: container
    resource_limits: {memory_mb: 512}
configurations:
  - id: base
    role: baseline
    harness: echo
    agent: {timeout_s: 30}
  - id: cand
    role: candidate
    harness: echo
    agent: {timeout_s: 30}
tasks:
  - tasks/prompt.yaml
`;

async function saveDefaults(id: string, body: unknown, headers: Record<string, string> = { "x-micro-eval-member": "tester" }) {
  return putDefaults(
    new Request(`http://localhost/api/workspaces/${id}/project/defaults`, {
      method: "PUT",
      headers: { "content-type": "application/json", ...headers },
      body: JSON.stringify(body),
    }),
    ctx(id),
  );
}

describe("project defaults environment", () => {
  it("shows the effective value and its source layer, per column", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": PROJECT_WITH_DEFAULTS, "tasks/prompt.yaml": TASK } });
    const project = await readDraft(ws.id);
    const candidate = project.configurations.find((c) => c.id === "cand")!;
    const mine = {
      ...columnToInput(initialColumnState(candidate), candidate, "echo"),
      environment: { isolation_level: null, trust_level: "untrusted", network_policy: null, resource_limits: null },
    };
    const result = await preview(ws.id, "cand", mine);
    const [base, cand] = result.columns;
    expect(base.environment?.isolation_level).toMatchObject({ value: "os_policy", source: "defaults" });
    expect(cand.environment?.trust_level).toMatchObject({ value: "untrusted", source: "column" });
    expect(cand.environment?.network_policy).toMatchObject({ value: "none", source: "defaults" });
    expect(base.environment?.trust_level).toMatchObject({ value: "trusted", source: "builtin" });
  }, 120_000);

  it("previews unsaved defaults for every column without writing them", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": COMPONENT_PROJECT, "tasks/prompt.yaml": TASK } });
    const before = fs.readFileSync(path.join(ws.dir, "eval.yaml"), "utf-8");
    const res = await postPreview(
      jsonRequest(`http://localhost/api/workspaces/${ws.id}/project/preview-column`, "POST", {
        editing_id: null,
        defaults_environment: { network_policy: "none" },
      }),
      ctx(ws.id),
    );
    expect(res.status).toBe(200);
    const result = ColumnPreviewSchema.parse(await res.json());
    expect(result.columns.map((c) => c.environment?.network_policy.source)).toEqual(["defaults", "defaults"]);
    expect(fs.readFileSync(path.join(ws.dir, "eval.yaml"), "utf-8")).toBe(before);
  }, 120_000);

  it("saves, edits and removes defaults.environment and keeps the rest of the file", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": COMPONENT_PROJECT, "tasks/prompt.yaml": TASK } });
    const file = path.join(ws.dir, "eval.yaml");
    const set = await saveDefaults(ws.id, { environment: { network_policy: "none", resource_limits: { memory_mb: 256 } } });
    expect(set.status).toBe(200);
    const draft = ProjectDraftSchema.parse(await set.json());
    expect(draft.defaults.environment?.network_policy).toBe("none");
    expect(readYaml(file)).toMatchObject({
      project_name: "component-demo",
      defaults: { environment: { network_policy: "none", resource_limits: { memory_mb: 256 } } },
    });
    expect(draft.configurations.map((c) => c.id)).toEqual(["base", "cand"]);

    const removed = await saveDefaults(ws.id, { environment: null });
    expect(removed.status).toBe(200);
    const after = readYaml(file) as Record<string, unknown>;
    expect(after).not.toHaveProperty("defaults");
    expect(after.project_name).toBe("component-demo");
  }, 120_000);

  it("keeps the stored number behind a placeholder and never returns or writes the secret", async () => {
    process.env.MICRO_EVAL_SECRET_PIN_TEST = "512";
    try {
      const ws = makeWorkspace({ files: { "eval.yaml": NUMERIC_SECRET_PROJECT, "tasks/prompt.yaml": TASK } });
      const file = path.join(ws.dir, "eval.yaml");
      const project = await readDraft(ws.id);
      const limits = project.defaults.environment?.resource_limits;
      expect(limits?.memory_mb).toBe("[REDACTED:MICRO_EVAL_SECRET_PIN_TEST]");
      expect(JSON.stringify(project)).not.toContain("512");

      // The form sends the placeholder back with a changed enum: the stored number stays.
      const res = await saveDefaults(ws.id, {
        environment: { isolation_level: "container", resource_limits: { memory_mb: limits?.memory_mb } },
      });
      expect(res.status).toBe(200);
      expect(await res.text()).not.toContain("512");
      expect(readYaml(file)).toMatchObject({ defaults: { environment: { resource_limits: { memory_mb: 512 } } } });

      // A newly typed number equal to a declared secret is refused.
      const typed = await saveDefaults(ws.id, { environment: { isolation_level: "container", resource_limits: { memory_mb: 512 } } });
      expect(typed.status).toBeGreaterThanOrEqual(400);
      expect(await typed.text()).not.toContain("512,");
    } finally {
      delete process.env.MICRO_EVAL_SECRET_PIN_TEST;
    }
  }, 120_000);

  it("refuses a placeholder that has no stored value and an invalid environment", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": COMPONENT_PROJECT, "tasks/prompt.yaml": TASK } });
    const file = path.join(ws.dir, "eval.yaml");
    const before = fs.readFileSync(file, "utf-8");
    const placeholder = await saveDefaults(ws.id, {
      environment: { isolation_level: "container", resource_limits: { memory_mb: "[REDACTED:MICRO_EVAL_SECRET_NOPE]" } },
    });
    expect(placeholder.status).toBeGreaterThanOrEqual(400);
    const unknownKey = await saveDefaults(ws.id, { environment: { nope: 1 } });
    expect(unknownKey.status).toBe(400);
    const badEnum = await saveDefaults(ws.id, { environment: { network_policy: "everything" } });
    expect(badEnum.status).toBeGreaterThanOrEqual(400);
    expect(fs.readFileSync(file, "utf-8")).toBe(before);
  }, 120_000);

  it("takes the same write-route header gate as the other write routes", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": COMPONENT_PROJECT, "tasks/prompt.yaml": TASK } });
    const before = fs.readFileSync(path.join(ws.dir, "eval.yaml"), "utf-8");
    const res = await saveDefaults(ws.id, { environment: { network_policy: "none" } }, {});
    expect(res.status).toBeGreaterThanOrEqual(400);
    expect(res.status).toBeLessThan(500);
    expect(fs.readFileSync(path.join(ws.dir, "eval.yaml"), "utf-8")).toBe(before);
  }, 120_000);

  it("never echoes an unknown top-level key, which may be a secret value", async () => {
    const value = "gro1298-private-value-74ad";
    process.env.MICRO_EVAL_SECRET_ROOT_KEY_TEST = value;
    try {
      const ws = makeWorkspace({ files: { "eval.yaml": COMPONENT_PROJECT, "tasks/prompt.yaml": TASK } });
      const before = fs.readFileSync(path.join(ws.dir, "eval.yaml"), "utf-8");
      const res = await saveDefaults(ws.id, { environment: null, [value]: "x" });
      expect(res.status).toBe(400);
      const text = await res.text();
      expect(text).not.toContain(value);
      expect(text).toContain("unknown key");
      expect(fs.readFileSync(path.join(ws.dir, "eval.yaml"), "utf-8")).toBe(before);
    } finally {
      delete process.env.MICRO_EVAL_SECRET_ROOT_KEY_TEST;
    }
  }, 120_000);

  it("refuses a body over 1 MiB before parsing it", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": COMPONENT_PROJECT, "tasks/prompt.yaml": TASK } });
    const before = fs.readFileSync(path.join(ws.dir, "eval.yaml"), "utf-8");
    const res = await saveDefaults(ws.id, { environment: { network_policy: "full", padding: "x".repeat(1024 * 1024 + 1) } });
    expect(res.status).toBe(413);
    expect(fs.readFileSync(path.join(ws.dir, "eval.yaml"), "utf-8")).toBe(before);
  }, 120_000);

  it("keeps the source layer names when a declared secret equals one", async () => {
    process.env.MICRO_EVAL_SECRET_LAYER_TEST = "builtin";
    try {
      const ws = makeWorkspace({ files: { "eval.yaml": PROJECT_WITH_DEFAULTS, "tasks/prompt.yaml": TASK } });
      const result = await preview(ws.id, null, undefined);
      expect(result.valid).toBe(true);
      const sources = result.columns.flatMap((c) => Object.values(c.environment ?? {}).map((f) => f.source));
      expect(sources).toContain("builtin");
    } finally {
      delete process.env.MICRO_EVAL_SECRET_LAYER_TEST;
    }
  }, 120_000);

  it("reports an illegal mount path at its field and saves a legal mount", async () => {
    const ws = makeWorkspace({ files: { "eval.yaml": COMPONENT_PROJECT, "tasks/prompt.yaml": TASK } });
    const custom = {
      id: "mine",
      name: "Mine",
      harness: "custom",
      agent: { name: "x", command: ["python", "agent.py"] },
      mount: { skill: { target_dir: "/etc" }, instructions: { target_file: "docs/AGENT.md" } },
    };
    const bad = await preview(ws.id, null, custom);
    expect(bad.valid).toBe(false);
    expect(bad.errors.map((e) => e.path)).toEqual(["configurations[2].mount.skill.target_dir"]);

    const good = { ...custom, mount: { skill: { target_dir: ".my-agent/skills" }, instructions: { target_file: "docs/AGENT.md" } } };
    expect((await preview(ws.id, null, good)).valid).toBe(true);
    const res = await saveColumn(ws.id, ConfigurationInputSchema.parse(good));
    expect(res.status).toBe(200);
    const stored = (readYaml(path.join(ws.dir, "eval.yaml")) as { configurations: { id: string; mount?: unknown }[] }).configurations;
    expect(stored.find((c) => c.id === "mine")?.mount).toEqual(good.mount);
  }, 120_000);
});
