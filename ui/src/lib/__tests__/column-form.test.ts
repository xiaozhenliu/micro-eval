/**
 * GRO-1297: unit tests for the pure column-form helpers. The helpers copy no
 * validation or derivation rule: these tests cover state handling, the
 * payload shape and the mapping of preview error paths onto form fields.
 */

import { describe, it, expect } from "vitest";
import {
  columnToInput,
  environmentFormFrom,
  environmentToInput,
  mountFormFrom,
  mountToInput,
  initialColumnState,
  mapPreviewErrors,
  pathUnder,
  suggestedTimeoutS,
  withParam,
} from "../column-form";
import { column, componentColumn } from "../../components/__tests__/column-form-fixtures";

describe("initialColumnState", () => {
  it("starts a copy with a new id, no role and a unique suffix", () => {
    const base = componentColumn({ id: "x", name: "X", role: "baseline" });
    const first = initialColumnState(base, { duplicate: { nameSuffix: " copy", takenIds: ["x"] } });
    expect(first).toMatchObject({ name: "X copy", id: "x-copy", role: "none", idTouched: false });
    const second = initialColumnState(base, { duplicate: { nameSuffix: " copy", takenIds: ["x", "x-copy"] } });
    expect(second.id).toBe("x-copy-2");
  });

  it("leaves out env entries holding a redaction placeholder when copying", () => {
    const base = componentColumn({
      id: "x",
      agent: { ...componentColumn().agent, env: { TOKEN: "[REDACTED:MICRO_EVAL_SECRET_A]", MIXED: "x[REDACTED:B]y", PLAIN: "1" } },
    });
    const copy = initialColumnState(base, { duplicate: { nameSuffix: " copy", takenIds: ["x"] } });
    expect(copy.droppedSecretEnvKeys).toEqual(["TOKEN", "MIXED"]);
    expect(copy.envText).toBe("PLAIN=1");
    // Editing keeps the stored entries and reports nothing dropped.
    const edit = initialColumnState(base);
    expect(edit.droppedSecretEnvKeys).toEqual([]);
    expect(edit.envText).toContain("TOKEN=");
  });

  it("keeps id and role when editing", () => {
    const state = initialColumnState(componentColumn({ id: "x", role: "candidate" }));
    expect(state).toMatchObject({ id: "x", role: "candidate", idTouched: true });
  });
});

describe("withParam", () => {
  const info = { name: "max_turns", type: "integer", default: 10 } as never;

  it("drops a value equal to the default and keeps a changed one", () => {
    expect(withParam({ max_turns: 5 }, info, 10)).toEqual({});
    expect(withParam({}, info, 7)).toEqual({ max_turns: 7 });
    expect(withParam({ max_turns: 5 }, info, undefined)).toEqual({});
  });
});

describe("columnToInput", () => {
  it("omits the invocation of a derived column and keeps it for a custom one", () => {
    const base = componentColumn();
    const derived = columnToInput(initialColumnState(base), base, "claude-code");
    expect((derived.agent as Record<string, unknown>).command).toBeUndefined();
    const legacy = column();
    const custom = columnToInput(initialColumnState(legacy), legacy, null);
    expect((custom.agent as Record<string, unknown>).command).toEqual(["cat"]);
  });

  it("sends an untouched model as stored and trims an edited one", () => {
    const base = componentColumn({ model: " sonnet " });
    const state = initialColumnState(base);
    expect(columnToInput(state, base, "claude-code").model).toBe(" sonnet ");
    expect(columnToInput({ ...state, model: " opus " }, base, "claude-code").model).toBe("opus");
    expect(columnToInput({ ...state, model: "  " }, base, "claude-code").model).toBeNull();
  });

  it("passes environment and mount through untouched", () => {
    const base = column({
      environment: { isolation_level: "os_policy", trust_level: null, network_policy: "none", resource_limits: null },
      mount: { skill: { target_dir: "x" }, instructions: null, prompt: null },
    });
    const input = columnToInput(initialColumnState(base), base, null);
    expect(input.environment).toEqual(base.environment);
    expect(input.mount).toEqual(base.mount);
  });
});

describe("timeouts", () => {
  it("suggests a longer timeout for the agent CLIs", () => {
    expect(suggestedTimeoutS("claude-code")).toBeGreaterThan(suggestedTimeoutS("echo"));
  });
});

describe("mapPreviewErrors", () => {
  it("splits errors into the edited column, other columns and the project", () => {
    const mapped = mapPreviewErrors(
      [
        { path: "configurations[1].params", message: "p" },
        { path: "configurations[1]", message: "whole" },
        { path: "configurations[0].model", message: "m" },
        { path: "tasks", message: "t" },
      ],
      1,
      ["a", "b"],
    );
    expect(mapped.mine).toEqual([
      { path: "params", message: "p" },
      { path: "", message: "whole" },
    ]);
    expect(mapped.others).toEqual([{ path: "model", message: "m", columnId: "a" }]);
    expect(mapped.project).toEqual([{ path: "tasks", message: "t" }]);
  });

  it("matches a field and the paths below it", () => {
    expect(pathUnder("params[0]", "params")).toBe(true);
    expect(pathUnder("agent.env.X", "agent.env")).toBe(true);
    expect(pathUnder("paramsx", "params")).toBe(false);
  });
});

describe("environment form helpers (GRO-1298)", () => {
  const stored = { isolation_level: "os_policy", trust_level: null, network_policy: "none", resource_limits: null } as never;

  it("sends the stored environment as stored when the form is untouched", () => {
    expect(environmentToInput(environmentFormFrom(stored), stored)).toBe(stored);
    expect(environmentToInput(environmentFormFrom(null), null)).toBeNull();
  });

  it("sends only what is set and null when nothing is", () => {
    const state = { ...environmentFormFrom(null), network_policy: "none" };
    expect(environmentToInput(state, null)).toEqual({
      isolation_level: null,
      trust_level: null,
      network_policy: "none",
      resource_limits: null,
    });
    expect(environmentToInput(environmentFormFrom(null), stored)).toBeNull();
  });

  it("sends a plain limit as a number and anything else as text for Python to judge", () => {
    const base = environmentFormFrom(null);
    const numbers = environmentToInput({ ...base, memory_mb: " 512 ", cpu_cores: "1.5" }, null) as {
      resource_limits: Record<string, unknown>;
    };
    expect(numbers.resource_limits).toEqual({ memory_mb: 512, cpu_cores: 1.5 });
    const text = environmentToInput({ ...base, memory_mb: "lots", cpu_cores: "" }, null) as {
      resource_limits: Record<string, unknown>;
    };
    expect(text.resource_limits).toEqual({ memory_mb: "lots", cpu_cores: null });
  });

  it("keeps a redaction placeholder as text so the stored number can be restored", () => {
    const state = environmentFormFrom({
      isolation_level: "container",
      trust_level: null,
      network_policy: null,
      resource_limits: { memory_mb: "[REDACTED:MICRO_EVAL_SECRET_PIN]", cpu_cores: null },
    } as never);
    expect(state.memory_mb).toBe("[REDACTED:MICRO_EVAL_SECRET_PIN]");
    const edited = environmentToInput({ ...state, isolation_level: "os_policy" }, null) as {
      resource_limits: Record<string, unknown>;
    };
    expect(edited.resource_limits.memory_mb).toBe("[REDACTED:MICRO_EVAL_SECRET_PIN]");
  });
});

describe("mount form helpers (GRO-1298)", () => {
  const stored = { skill: { target_dir: ".agent/skills" }, instructions: null, prompt: null } as never;

  it("has no mount for a catalog harness and keeps the stored one when untouched", () => {
    expect(mountToInput(mountFormFrom(stored), stored, true)).toBeNull();
    expect(mountToInput(mountFormFrom(stored), stored, false)).toBe(stored);
    expect(mountToInput(mountFormFrom(null), null, false)).toBeNull();
  });

  it("builds the three forms from the fields and trims the paths only", () => {
    expect(
      mountToInput({ skillTargetDir: " .a/skills ", instructionsTargetFile: "AGENT.md", prompt: true }, null, false),
    ).toEqual({ skill: { target_dir: ".a/skills" }, instructions: { target_file: "AGENT.md" }, prompt: {} });
    // An illegal path is passed through for Python to report.
    expect(mountToInput({ skillTargetDir: "/etc", instructionsTargetFile: "", prompt: false }, null, false)).toEqual({
      skill: { target_dir: "/etc" },
    });
  });
});
