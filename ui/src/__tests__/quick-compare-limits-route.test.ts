// @vitest-environment node
/**
 * GRO-1237 route tests for GET /api/quick-compare/limits: 404 outside server
 * mode, 200 with no-store and only the cap, fixed 502 on any CLI or schema
 * failure.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

const execFileSyncMock = vi.fn();

vi.mock("node:child_process", () => ({
  execFileSync: (...args: unknown[]) => execFileSyncMock(...args),
}));

import { GET } from "@/app/api/quick-compare/limits/route";

const savedEnv = { ...process.env };

describe("GET /api/quick-compare/limits", () => {
  beforeEach(() => {
    process.env.MICRO_EVAL_SERVER_MODE = "true";
    process.env.MICRO_EVAL_DATA_ROOT = "/tmp/me-limits-root";
    execFileSyncMock.mockReset();
  });
  afterEach(() => {
    process.env = { ...savedEnv };
  });

  it("returns 404 outside server mode", async () => {
    process.env.MICRO_EVAL_SERVER_MODE = "";
    const res = await GET();
    expect(res.status).toBe(404);
    expect(execFileSyncMock).not.toHaveBeenCalled();
  });

  it("returns the cap with no-store and a fixed argv", async () => {
    execFileSyncMock.mockReturnValue(JSON.stringify({ schema_version: "1.0", max_tools: "web", sandbox_available: true }));
    const res = await GET();
    expect(res.status).toBe(200);
    expect(res.headers.get("cache-control")).toBe("no-store");
    await expect(res.json()).resolves.toEqual({ schema_version: "1.0", max_tools: "web", sandbox_available: true });
    const [, argv] = execFileSyncMock.mock.calls[0] as unknown as [string, string[]];
    expect(argv).toEqual([
      "run", "micro-eval", "workspace", "quick-compare-limits", "--data-root", "/tmp/me-limits-root",
    ]);
  });

  it("drops extra CLI fields instead of forwarding them", async () => {
    execFileSyncMock.mockReturnValue(
      JSON.stringify({ schema_version: "1.0", max_tools: "edit", sandbox_available: false, data_root: "/secret" }),
    );
    const res = await GET();
    await expect(res.json()).resolves.toEqual({ schema_version: "1.0", max_tools: "edit", sandbox_available: false });
  });

  it("maps CLI failure and invalid output to a fixed 502", async () => {
    execFileSyncMock.mockImplementation(() => {
      throw Object.assign(new Error("boom /Users/x/secret"), { stderr: "trace /Users/x" });
    });
    let res = await GET();
    expect(res.status).toBe(502);
    await expect(res.json()).resolves.toEqual({ error: "quick compare limits unavailable" });

    execFileSyncMock.mockReset();
    execFileSyncMock.mockReturnValue(JSON.stringify({ schema_version: "1.0", max_tools: "root" }));
    res = await GET();
    expect(res.status).toBe(502);
  });
});
