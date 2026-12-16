/**
 * GRO-1297: unit tests for the pure text helpers shared by the configuration
 * and task forms (id slugification, env parsing, argv display).
 */

import { describe, it, expect } from "vitest";
import { slugifyId, parseEnvLines, envToText, argvFromLines, commandToText, formatArgv, formatArgvSummary } from "../form-helpers";

describe("slugifyId", () => {
  it.each([
    ["Hello World!", "hello-world"],
    ["Claude Code Baseline", "claude-code-baseline"],
    ["already-fine", "already-fine"],
  ])("slugifies %j to %j", (input, expected) => {
    expect(slugifyId(input)).toBe(expected);
  });

  it.each([".", "..", "...", "", "!!!"])("returns empty string for %j", (input) => {
    expect(slugifyId(input)).toBe("");
  });
});

describe("parseEnvLines", () => {
  it("splits at the first =", () => {
    expect(parseEnvLines("A=b=c")).toEqual({ env: { A: "b=c" }, errors: [] });
  });

  it("rejects a key starting with a digit", () => {
    const { env, errors } = parseEnvLines("1bad=x");
    expect(env).toEqual({});
    expect(errors).toHaveLength(1);
  });

  it("skips blank lines and parses several", () => {
    expect(parseEnvLines("FOO=bar\n\nBAZ=qux\n")).toEqual({ env: { FOO: "bar", BAZ: "qux" }, errors: [] });
  });

  it("reports a line missing '='", () => {
    expect(parseEnvLines("NOEQUALS").errors).toHaveLength(1);
  });

  it("round-trips through envToText", () => {
    const env = { A: "1", B: "x=y" };
    expect(parseEnvLines(envToText(env)).env).toEqual(env);
  });
});

describe("argv text", () => {
  it("keeps one argument per line without shell splitting", () => {
    expect(argvFromLines("python\nagent.py\n--flag value\n\n")).toEqual(["python", "agent.py", "--flag value"]);
    expect(argvFromLines(commandToText(["a b", "c"]))).toEqual(["a b", "c"]);
  });

  it("quotes only whitespace-bearing arguments for display", () => {
    expect(formatArgv(["codex", "exec", "a b"])).toBe('codex exec "a b"');
  });

  it("truncates long summaries", () => {
    const summary = formatArgvSummary(["x".repeat(100)], 20);
    expect(summary).toHaveLength(20);
    expect(summary.endsWith("…")).toBe(true);
  });
});
