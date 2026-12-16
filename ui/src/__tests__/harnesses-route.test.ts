// @vitest-environment node
/**
 * GRO-1285 route contract tests for GET /api/harnesses: the response is the
 * CLI payload byte for byte (the golden `harness-catalog.json` is written from
 * the same `harness list --format json` document), the CLI argv is fixed, the
 * route works in local mode and server mode, and failures never leak stderr.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import fs from "node:fs";
import path from "node:path";

const execFileSyncMock = vi.fn();

vi.mock("node:child_process", () => ({
  execFileSync: (...args: unknown[]) => execFileSyncMock(...args),
}));

import { GET } from "@/app/api/harnesses/route";

const GOLDEN_TEXT = fs.readFileSync(
  path.resolve(__dirname, "../../../tests/contract/golden/harness-catalog.json"),
  "utf-8",
);
const GOLDEN = JSON.parse(GOLDEN_TEXT);

class CliFailure extends Error {
  stderr: string;
  status: number | null;
  constructor(stderr: string, status: number | null) {
    super("command failed");
    this.stderr = stderr;
    this.status = status;
  }
}

const savedEnv = { ...process.env };

describe("GET /api/harnesses", () => {
  beforeEach(() => {
    delete process.env.MICRO_EVAL_SERVER_MODE;
    execFileSyncMock.mockReset();
  });
  afterEach(() => {
    process.env = { ...savedEnv };
  });

  it("returns the CLI catalog unchanged with Cache-Control: no-store", async () => {
    execFileSyncMock.mockImplementation(() => GOLDEN_TEXT);
    const res = await GET();
    expect(res.status).toBe(200);
    expect(res.headers.get("cache-control")).toBe("no-store");
    await expect(res.json()).resolves.toEqual(GOLDEN);
  });

  it.each(["", "true"])("works with MICRO_EVAL_SERVER_MODE=%j", async (mode) => {
    process.env.MICRO_EVAL_SERVER_MODE = mode;
    execFileSyncMock.mockImplementation(() => GOLDEN_TEXT);
    const res = await GET();
    expect(res.status).toBe(200);
  });

  it("passes a fixed argv and an allowlisted env", async () => {
    process.env.SOME_UNRELATED_HOST_VAR = "must-not-leak";
    execFileSyncMock.mockImplementation(() => GOLDEN_TEXT);
    await GET();
    const [bin, argv, options] = execFileSyncMock.mock.calls[0] as unknown as [
      string,
      string[],
      Record<string, Record<string, string>>,
    ];
    expect(bin).toBe("uv");
    expect(argv).toEqual(["run", "micro-eval", "harness", "list", "--format", "json"]);
    expect("SOME_UNRELATED_HOST_VAR" in options.env).toBe(false);
  });

  it("returns 502 with a fixed message when the payload has an extra field", async () => {
    const tampered = structuredClone(GOLDEN);
    tampered.harnesses[0].executable = "/usr/local/bin/claude";
    execFileSyncMock.mockImplementation(() => JSON.stringify(tampered));
    const res = await GET();
    expect(res.status).toBe(502);
    await expect(res.json()).resolves.toEqual({ error: "harness catalog unavailable" });
  });

  it("returns 502 with a fixed message when stdout is not JSON", async () => {
    execFileSyncMock.mockImplementation(() => "not json\n");
    const res = await GET();
    expect(res.status).toBe(502);
    await expect(res.json()).resolves.toEqual({ error: "harness catalog unavailable" });
  });

  it("never surfaces an unstructured stderr", async () => {
    execFileSyncMock.mockImplementation(() => {
      throw new CliFailure("raw traceback /Users/x/secret", 2);
    });
    const res = await GET();
    expect(res.status).toBe(502);
    const body = await res.json();
    expect(JSON.stringify(body)).not.toContain("/Users/x");
    expect(body.error).toBe("config command failed (exit 2)");
  });
});
