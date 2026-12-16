/**
 * GRO-550: zod schemas mirroring micro_eval.config.editor's `config show`
 * contract and the write-path input models (ConfigurationSpec/TaskSpec).
 *
 * The golden fixture is produced by the real `config show` logic
 * (build_project_draft) on a fixture project seeded from init.py's starter
 * content — see scripts/generate-golden.py::_write_project_draft_fixture.
 */

import { describe, it, expect } from "vitest";
import fs from "node:fs";
import path from "node:path";
import {
  DefaultsInputSchema,
  ProjectDraftSchema,
  ConfigurationInputSchema,
  MAX_REPETITIONS,
  TaskInputSchema,
  ExpectationInputSchema,
  AgentSpecInputSchema,
  SAFE_ID_RE,
  isSafeTaskPath,
  SubjectInputSchema,
  isSafeSubjectPath,
  EnvironmentInputSchema,
  MountInputSchema,
  MOUNT_PROTECTED_NAMES,
  mountPathProblem,
} from "../project-schema";

const GOLDEN_DIR = path.resolve(__dirname, "../../../../tests/contract/golden");
const projectDraftRaw: unknown = JSON.parse(
  fs.readFileSync(path.join(GOLDEN_DIR, "project-draft.json"), "utf-8"),
);

describe("ProjectDraftSchema parses the real config-show golden fixture", () => {
  it("parses without throwing", () => {
    expect(() => ProjectDraftSchema.parse(projectDraftRaw)).not.toThrow();
  });

  it("has 2 configurations and 1 task, matching the init.py starter project", () => {
    const draft = ProjectDraftSchema.parse(projectDraftRaw);
    expect(draft.project_name).toBe("demo-agent-eval");
    expect(draft.configurations).toHaveLength(2);
    expect(draft.configurations.map((c) => c.id).sort()).toEqual(["baseline", "candidate"]);
    expect(draft.configuration_errors).toEqual([]);
    expect(draft.tasks).toHaveLength(1);
    expect(draft.tasks[0].path).toBe("tasks/hello.yaml");
    expect(draft.tasks[0].error).toBeNull();
    expect(draft.tasks[0].task?.id).toBe("hello");
    expect(draft.warnings).toEqual([]);
  });

  it("configuration agent fields survive parsing", () => {
    const draft = ProjectDraftSchema.parse(projectDraftRaw);
    const baseline = draft.configurations.find((c) => c.id === "baseline");
    expect(baseline?.agent.command).toEqual(["cat"]);
    expect(baseline?.agent.input_mode).toBe("stdin");
    expect(baseline?.agent.output_mode).toBe("stdout");
  });
});

describe("component fields (GRO-1285)", () => {
  const componentDraft: unknown = JSON.parse(
    fs.readFileSync(path.join(GOLDEN_DIR, "project-draft-components.json"), "utf-8"),
  );

  it("parses the component-style golden draft and keeps harness/model/params", () => {
    const draft = ProjectDraftSchema.parse(componentDraft);
    expect(draft.configuration_errors).toEqual([]);
    const claude = draft.configurations.find((c) => c.id === "claude");
    expect(claude?.harness).toBe("claude-code");
    expect(claude?.model).toBe("claude-sonnet-5-5");
    expect(claude?.params).toEqual({ max_turns: 5, allowed_tools: ["WebSearch", "WebFetch"] });
    // The derived argv is part of the draft so the UI can show it as-is.
    expect(claude?.agent.command[0]).toBe("claude");
    expect(draft.configurations.find((c) => c.id === "wrapper")?.harness).toBe("custom");
  });

  it("an argv-style draft column has no harness, model or params", () => {
    const draft = ProjectDraftSchema.parse(projectDraftRaw);
    for (const configuration of draft.configurations) {
      expect(configuration.harness).toBeNull();
      expect(configuration.model).toBeNull();
      expect(configuration.params).toEqual({});
    }
  });

  it("ConfigurationInputSchema passes the component fields through to the CLI", () => {
    const parsed = ConfigurationInputSchema.parse({
      id: "c1",
      name: "c1",
      agent: { name: "claude-code", command: ["claude"] },
      harness: "claude-code",
      model: "sonnet",
      params: { max_turns: 3 },
    });
    expect(parsed.harness).toBe("claude-code");
    expect(parsed.model).toBe("sonnet");
    expect(parsed.params).toEqual({ max_turns: 3 });
  });

  it("ConfigurationInputSchema defaults the component fields for an argv column", () => {
    const parsed = ConfigurationInputSchema.parse({
      id: "c1",
      name: "c1",
      agent: { name: "a", command: ["cat"] },
    });
    expect(parsed.harness).toBeNull();
    expect(parsed.model).toBeNull();
    expect(parsed.params).toEqual({});
  });
});

describe("SAFE_ID_RE", () => {
  it.each(["baseline", "a.b-c_d:e", "v1"])("accepts %j", (id) => {
    expect(SAFE_ID_RE.test(id)).toBe(true);
  });

  it.each([".", "..", "...", "a/b", ""])("rejects %j", (id) => {
    expect(SAFE_ID_RE.test(id)).toBe(false);
  });
});

const validConfiguration = {
  id: "baseline",
  name: "baseline",
  agent: {
    name: "baseline",
    command: ["cat"],
    timeout_s: 10,
  },
};

describe("ConfigurationInputSchema", () => {
  it("accepts a minimal valid configuration and fills defaults", () => {
    const parsed = ConfigurationInputSchema.parse(validConfiguration);
    expect(parsed.repetitions).toBe(1);
    // Derived columns omit the invocation fields, so zod adds no defaults for them.
    expect(parsed.agent.input_mode).toBeUndefined();
    expect(parsed.agent.output_mode).toBeUndefined();
    expect(parsed.agent.env).toEqual({});
    expect(parsed.agent.required_secrets).toEqual([]);
  });

  it.each(["..", "a/b"])("rejects bad id %j", (id) => {
    const result = ConfigurationInputSchema.safeParse({ ...validConfiguration, id });
    expect(result.success).toBe(false);
  });

  it("rejects a required_secrets entry without the MICRO_EVAL_SECRET_ prefix", () => {
    const result = ConfigurationInputSchema.safeParse({
      ...validConfiguration,
      agent: { ...validConfiguration.agent, required_secrets: ["BAD_NAME"] },
    });
    expect(result.success).toBe(false);
  });

  it("accepts a required_secrets entry with the MICRO_EVAL_SECRET_ prefix", () => {
    const result = ConfigurationInputSchema.safeParse({
      ...validConfiguration,
      agent: { ...validConfiguration.agent, required_secrets: ["MICRO_EVAL_SECRET_API_KEY"] },
    });
    expect(result.success).toBe(true);
  });

  it("rejects an empty argv command", () => {
    const result = ConfigurationInputSchema.safeParse({
      ...validConfiguration,
      agent: { ...validConfiguration.agent, command: [] },
    });
    expect(result.success).toBe(false);
  });

  it("rejects repetitions: 0", () => {
    const result = ConfigurationInputSchema.safeParse({ ...validConfiguration, repetitions: 0 });
    expect(result.success).toBe(false);
  });

  it("caps repetitions at MAX_REPETITIONS (GRO-1309)", () => {
    expect(ConfigurationInputSchema.safeParse({ ...validConfiguration, repetitions: MAX_REPETITIONS }).success).toBe(true);
    expect(ConfigurationInputSchema.safeParse({ ...validConfiguration, repetitions: MAX_REPETITIONS + 1 }).success).toBe(false);
    expect(ConfigurationInputSchema.safeParse({ ...validConfiguration, repetitions: 1e9 }).success).toBe(false);
  });

  // N12: whitespace-only name.
  it("rejects a whitespace-only name", () => {
    const result = ConfigurationInputSchema.safeParse({ ...validConfiguration, name: "   " });
    expect(result.success).toBe(false);
  });
});

describe("TaskInputSchema", () => {
  const validTask = { id: "hello", name: "Hello", input_payload: "hi" };

  it("accepts a minimal valid task and fills defaults", () => {
    const parsed = TaskInputSchema.parse(validTask);
    expect(parsed.description).toBe("");
    expect(parsed.expectations).toEqual([]);
    expect(parsed.workspace.type).toBe("blank");
    expect(parsed.business_impact_tier).toBe(3);
    expect(parsed.tags).toEqual([]);
  });

  it("rejects empty input_payload", () => {
    const result = TaskInputSchema.safeParse({ ...validTask, input_payload: "" });
    expect(result.success).toBe(false);
  });

  // N12: `.min(1)` alone still admits whitespace-only strings.
  it("rejects a whitespace-only input_payload", () => {
    const result = TaskInputSchema.safeParse({ ...validTask, input_payload: "   " });
    expect(result.success).toBe(false);
  });

  it("rejects a whitespace-only name", () => {
    const result = TaskInputSchema.safeParse({ ...validTask, name: "   " });
    expect(result.success).toBe(false);
  });

  it.each(["..", "a/b"])("rejects bad id %j", (id) => {
    const result = TaskInputSchema.safeParse({ ...validTask, id });
    expect(result.success).toBe(false);
  });

  it("accepts a structured rubric object", () => {
    const result = TaskInputSchema.safeParse({
      ...validTask,
      rubric: { text: "score for correctness", dimensions: ["correctness", { name: "style", weight: 0.2 }] },
    });
    expect(result.success).toBe(true);
  });

  // N12: RubricSpec.dimensions is `list[str | dict[str, Any]]`, not
  // arbitrary values.
  it("rejects a rubric.dimensions entry that is neither a string nor a record", () => {
    const result = TaskInputSchema.safeParse({
      ...validTask,
      rubric: { text: "x", dimensions: [42] },
    });
    expect(result.success).toBe(false);
  });

  it("accepts advanced workspace fields and conversational fields (F7 round trip)", () => {
    const result = TaskInputSchema.safeParse({
      ...validTask,
      scenario: "user reports a bug",
      expected_outcome: "agent reproduces and fixes it",
      user_description: "a terse, impatient user",
      workspace: {
        type: "git_repo",
        path: "/repo",
        ref: "main",
        files: [],
        setup: [["npm", "install"]],
        isolation_level: "os_policy",
        trust_level: "untrusted",
        network_policy: "none",
        fixtures: [{ path: "fixtures/a.json", digest: "sha256:abc" }],
        toolchain: { runtime: "node20", lockfile: "package-lock.json" },
      },
    });
    expect(result.success).toBe(true);
  });
});

// F8: zod <-> Pydantic drift fixes on the write-path schemas.
describe("ExpectationInputSchema (F8)", () => {
  it("rejects a command expectation with an empty argv", () => {
    const result = ExpectationInputSchema.safeParse({ type: "command", command: [] });
    expect(result.success).toBe(false);
  });

  it("rejects a command expectation with no command field at all", () => {
    const result = ExpectationInputSchema.safeParse({ type: "command" });
    expect(result.success).toBe(false);
  });

  it("accepts a command expectation with a non-empty argv", () => {
    const result = ExpectationInputSchema.safeParse({ type: "command", command: ["test", "-f", "out.txt"] });
    expect(result.success).toBe(true);
  });

  it("rejects a command expectation whose argv contains an empty string", () => {
    const result = ExpectationInputSchema.safeParse({ type: "command", command: ["test", ""] });
    expect(result.success).toBe(false);
  });

  // Round-13 review: the Python ExpectationSpec accepts any `type`; the form
  // passes unknown types through untouched instead of dropping them.
  it("passes an unknown expectation type through with its extra fields", () => {
    const result = ExpectationInputSchema.safeParse({ type: "regex_match", value: "x", pattern: "^x$" });
    expect(result.success).toBe(true);
    if (result.success) {
      expect(result.data.type).toBe("regex_match");
      expect((result.data as Record<string, unknown>).pattern).toBe("^x$");
    }
  });

  it("still rejects an empty expectation type", () => {
    expect(ExpectationInputSchema.safeParse({ type: "", value: "x" }).success).toBe(false);
  });

  // N12: ExpectationSpec.value is `str | int | None`; a bare z.number() would
  // also accept floats.
  it("rejects a non-integer numeric value", () => {
    const result = ExpectationInputSchema.safeParse({ type: "exit_code", value: 1.5 });
    expect(result.success).toBe(false);
  });

  it("accepts an integer numeric value", () => {
    const result = ExpectationInputSchema.safeParse({ type: "exit_code", value: 1 });
    expect(result.success).toBe(true);
  });
});

// GRO-1248: file-scope expectations (task-file-scope.md section 5). v1 has no
// form for them; the read -> edit -> write path must carry every field through.
describe("file-scope expectations round-trip (GRO-1248)", () => {
  const fileScopeExpectations = [
    {
      type: "file_scope",
      allowed_files: ["pkg/mod.py", "docs/**"],
      readonly_files: ["pkg/tests/**"],
    },
    { type: "file_changed", path: "pkg/mod.py", value: "pkg/mod.py", change: "modified" },
    { type: "change_limit", max_files: 3 },
  ];

  const draftWith = (expectations: unknown[]) => ({
    schema_version: "1.0",
    project_name: "demo",
    description: "",
    configurations: [],
    configuration_errors: [],
    tasks: [
      {
        path: "tasks/scope.yaml",
        error: null,
        task: {
          id: "scope",
          name: "Scope",
          description: "",
          input_payload: "fix it",
          expected_output: null,
          rubric: null,
          expectations,
          workspace: { type: "blank", path: null, ref: null, files: [], setup: [] },
          business_impact_tier: 3,
          tags: [],
        },
      },
    ],
    warnings: [],
  });

  it("ProjectDraftSchema keeps the three expectation types and their fields", () => {
    const draft = ProjectDraftSchema.parse(draftWith(fileScopeExpectations));
    expect(draft.tasks[0].task?.expectations).toEqual(fileScopeExpectations);
  });

  it("TaskInputSchema (write path) keeps the extra fields and their types", () => {
    const draft = ProjectDraftSchema.parse(draftWith(fileScopeExpectations));
    const task = draft.tasks[0].task!;
    const written = TaskInputSchema.parse(task);
    expect(written.expectations).toHaveLength(3);
    const [scope, changed, limit] = written.expectations as Record<string, unknown>[];
    expect(scope).toMatchObject({
      type: "file_scope",
      allowed_files: ["pkg/mod.py", "docs/**"],
      readonly_files: ["pkg/tests/**"],
    });
    expect(changed).toMatchObject({ type: "file_changed", path: "pkg/mod.py", change: "modified" });
    expect(limit).toMatchObject({ type: "change_limit", max_files: 3 });
  });

  it("survives a JSON round trip after editing an unrelated task field", () => {
    const draft = ProjectDraftSchema.parse(draftWith(fileScopeExpectations));
    const edited = { ...draft.tasks[0].task!, description: "edited" };
    const sent = JSON.parse(JSON.stringify(TaskInputSchema.parse(edited)));
    const again = TaskInputSchema.parse(sent);
    expect(again.description).toBe("edited");
    expect(again.expectations).toEqual(sent.expectations);
    for (const [i, original] of fileScopeExpectations.entries()) {
      expect(sent.expectations[i]).toMatchObject(original);
    }
  });
});

describe("AgentSpecInputSchema (F8)", () => {
  const base = { name: "baseline", command: ["cat"] };

  it("parses without timeout_s, defaulting to 300 (Pydantic default)", () => {
    const parsed = AgentSpecInputSchema.parse(base);
    expect(parsed.timeout_s).toBe(300);
  });

  it("still accepts an explicit timeout_s", () => {
    const parsed = AgentSpecInputSchema.parse({ ...base, timeout_s: 10 });
    expect(parsed.timeout_s).toBe(10);
  });

  // N12: whitespace-only name.
  it("rejects a whitespace-only name", () => {
    const result = AgentSpecInputSchema.safeParse({ ...base, name: "   " });
    expect(result.success).toBe(false);
  });
});

describe("isSafeTaskPath (F6/N13, mirrors Python validate_relative_path)", () => {
  it.each([
    "tasks/hello.yaml",
    "hello.yaml",
    "a/b/c.yaml",
    "a.b-c_d.yaml",
    "tasks/my task.yaml",
    "任务/x.yaml",
  ])("accepts %j", (path) => {
    expect(isSafeTaskPath(path)).toBe(true);
  });

  it.each([
    "../secret.yaml",
    "tasks/../secret.yaml",
    "tasks/..",
    "..",
    "/etc/passwd.yaml",
    "../x",
    "/abs",
    "a//b",
    "a\\b",
    "C:x",
    "",
  ])("rejects %j", (path) => {
    expect(isSafeTaskPath(path)).toBe(false);
  });
});


// ---------------------------------------------------------------------------
// Subject input schemas (GRO-1062): isSafeSubjectPath mirrors Python's
// micro_eval.models.configuration.validate_subject_path rule for rule.
// ---------------------------------------------------------------------------

describe("isSafeSubjectPath", () => {
  it.each([
    "skills/foo",
    "skills/foo-v2/skill",
    "a/b/c",
    "skills/Cap.Skill-1",
  ])("accepts %j", (path) => {
    expect(isSafeSubjectPath(path)).toBe(true);
  });

  it.each([
    "",
    "/abs/skills",
    "~/.claude/skills/foo",
    "skills\\foo",
    "C:skills",
    "skills//foo",
    "skills/./foo",
    "skills/../foo",
    "..",
    ".",
    "skills/.git",
    "skills/.micro-eval/x",
    "skills/foo\u0001bad",
  ])("rejects %j", (path) => {
    expect(isSafeSubjectPath(path)).toBe(false);
  });

  it("rejects paths longer than 1024 code points", () => {
    expect(isSafeSubjectPath(`${"a".repeat(500)}/${"b".repeat(524)}`)).toBe(false);
    expect(isSafeSubjectPath(`${"a".repeat(500)}/${"b".repeat(523)}`)).toBe(true);
  });

  it("counts path length in Unicode code points, matching Python len()", () => {
    // Review finding 6: UTF-16 unit counting would reject these while the
    // Python side (len() over code points) accepts them.
    const emoji = "\uD83D\uDE00";
    expect(isSafeSubjectPath(`skills/${emoji.repeat(513)}`)).toBe(true);
    expect(isSafeSubjectPath(`skills/${emoji.repeat(1025)}`)).toBe(false);
    expect(
      SubjectInputSchema.safeParse({ kind: "skill", path: `skills/${emoji.repeat(513)}` }).success,
    ).toBe(true);
  });

});

describe("SubjectInputSchema", () => {
  it("accepts a minimal skill declaration and fills root/version defaults", () => {
    const parsed = SubjectInputSchema.parse({ kind: "skill", path: "skills/foo" });
    expect(parsed.root).toBe("project");
    expect(parsed.version).toBeNull();
  });

  it("accepts all three kinds at the schema layer (plan-time rejects non-skill)", () => {
    for (const kind of ["skill", "prompt", "instructions"] as const) {
      expect(SubjectInputSchema.safeParse({ kind, path: "skills/foo" }).success).toBe(true);
    }
  });

  it("rejects an invalid root alias", () => {
    expect(SubjectInputSchema.safeParse({ kind: "skill", root: "Project", path: "skills/foo" }).success).toBe(false);
    expect(SubjectInputSchema.safeParse({ kind: "skill", root: "1x", path: "skills/foo" }).success).toBe(false);
  });

  it("rejects an unsafe path with the fixed message", () => {
    const result = SubjectInputSchema.safeParse({ kind: "skill", path: "../outside" });
    expect(result.success).toBe(false);
    expect(!result.success && result.error.issues[0].message).toBe(
      "subject.path must be a relative POSIX path inside the root",
    );
  });

  it("rejects a non-string version", () => {
    expect(SubjectInputSchema.safeParse({ kind: "skill", path: "skills/foo", version: 1.2 }).success).toBe(false);
  });

  it("accepts subject: null on ConfigurationInputSchema and defaults it", () => {
    const parsed = ConfigurationInputSchema.safeParse({
      id: "a",
      name: "A",
      agent: { name: "agent", command: ["claude"] },
      subject: null,
    });
    expect(parsed.success).toBe(true);
    expect(parsed.success && parsed.data.subject).toBeNull();
  });
});

// GRO-1292 review: Python's EnvironmentSpec forbids unknown keys, so the zod
// input schema must reject them too instead of silently dropping them.
describe("EnvironmentInputSchema rejects unknown keys like Python", () => {
  it("rejects a misspelled top-level key without echoing it", () => {
    const result = EnvironmentInputSchema.safeParse({ network_polciy: "none" });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues.map((i) => i.message).join(" ")).not.toContain("network_polciy");
    }
  });

  it("rejects an unknown resource_limits key", () => {
    expect(EnvironmentInputSchema.safeParse({ resource_limits: { disk_gb: 4 } }).success).toBe(false);
  });

  it("rejects an unknown environment key inside a configuration payload", () => {
    const result = ConfigurationInputSchema.safeParse({
      id: "a",
      name: "A",
      agent: { name: "echo", command: ["echo"], input_mode: "stdin", output_mode: "stdout", timeout_s: 10 },
      environment: { network_polciy: "none" },
    });
    expect(result.success).toBe(false);
  });

  it("still accepts the known keys", () => {
    expect(
      EnvironmentInputSchema.safeParse({
        isolation_level: "os_policy",
        resource_limits: { memory_mb: 512, cpu_cores: 1 },
      }).success,
    ).toBe(true);
  });
});

// GRO-1296: mount rules of a custom column. Python's MountSpec forbids unknown
// keys and applies one literal path rule; the zod mirror must agree.
describe("mount rules of a custom column (GRO-1296)", () => {
  const configuration = {
    id: "wrapper",
    name: "wrapper",
    agent: { name: "wrapper", command: ["python", "run.py", "{subject_file}"], input_mode: "stdin", output_mode: "stdout", timeout_s: 10 },
    harness: "custom",
  };

  it("the component golden draft carries every mount kind through the draft schema", () => {
    const draft = ProjectDraftSchema.parse(
      JSON.parse(fs.readFileSync(path.join(GOLDEN_DIR, "project-draft-components.json"), "utf-8")),
    );
    const wrapper = draft.configurations.find((c) => c.id === "wrapper");
    expect(wrapper?.mount?.skill?.target_dir).toBe(".agent/skills");
    expect(wrapper?.mount?.instructions?.target_file).toBe("AGENT.md");
    expect(wrapper?.mount?.prompt).toEqual({});
    expect(draft.configurations.find((c) => c.id === "claude")?.mount).toBeNull();
  });

  it("accepts the three rule kinds and defaults an absent mount to null", () => {
    const parsed = ConfigurationInputSchema.parse({
      ...configuration,
      mount: { skill: { target_dir: ".agent/skills" }, instructions: { target_file: "AGENT.md" }, prompt: {} },
    });
    expect(parsed.mount).toEqual({
      skill: { target_dir: ".agent/skills" },
      instructions: { target_file: "AGENT.md" },
      prompt: {},
    });
    expect(ConfigurationInputSchema.parse(configuration).mount).toBeNull();
  });

  it("rejects an unknown key at every level without echoing it", () => {
    for (const mount of [
      { sklil: {} },
      { skill: { target_dir: "a", extra: 1 } },
      { instructions: { target_file: "a", extra: 1 } },
      { prompt: { extra: 1 } },
    ]) {
      const result = ConfigurationInputSchema.safeParse({ ...configuration, mount });
      expect(result.success).toBe(false);
      if (!result.success) {
        const text = result.error.issues.map((issue) => issue.message).join(" ");
        expect(text).not.toMatch(/sklil|extra/);
      }
    }
  });

  // One table for both sides: tests/contract/mount-path-cases.json is also run by tests/unit/test_custom_mount.py.
  const PATH_CASES: Array<[string, boolean]> = JSON.parse(
    fs.readFileSync(path.resolve(__dirname, "../../../../tests/contract/mount-path-cases.json"), "utf-8"),
  ).cases;
  it.each(PATH_CASES)("mount path %j -> accepted=%s", (value, ok) => {
    expect(mountPathProblem(value, "mount.skill.target_dir") === null).toBe(ok);
    expect(MountInputSchema.safeParse({ skill: { target_dir: value } }).success).toBe(ok);
  });

  it("keeps the protected names in step with the Python constant", () => {
    const python = fs.readFileSync(path.resolve(__dirname, "../../../../src/micro_eval/models/column_mount.py"), "utf-8");
    const match = /MOUNT_PROTECTED_NAMES = frozenset\(\{([^}]*)\}\)/.exec(python);
    expect(match).not.toBeNull();
    const names = [...(match as RegExpExecArray)[1].matchAll(/"([^"]+)"/g)].map((m) => m[1]).sort();
    expect(names).toEqual([...MOUNT_PROTECTED_NAMES].sort());
  });
});

describe("DefaultsInputSchema (GRO-1298)", () => {
  it("accepts an environment, null, and a redaction placeholder as a limit", () => {
    expect(DefaultsInputSchema.safeParse({ environment: null }).success).toBe(true);
    expect(DefaultsInputSchema.safeParse({ environment: { network_policy: "none" } }).success).toBe(true);
    expect(
      DefaultsInputSchema.safeParse({
        environment: { resource_limits: { memory_mb: "[REDACTED:MICRO_EVAL_SECRET_PIN]" } },
      }).success,
    ).toBe(true);
  });

  it("rejects other text as a limit, unknown keys and a missing environment", () => {
    expect(DefaultsInputSchema.safeParse({ environment: { resource_limits: { memory_mb: "lots" } } }).success).toBe(false);
    expect(DefaultsInputSchema.safeParse({ environment: { nope: 1 } }).success).toBe(false);
    expect(DefaultsInputSchema.safeParse({ environment: null, extra: 1 }).success).toBe(false);
    expect(DefaultsInputSchema.safeParse({}).success).toBe(false);
  });
});
