// @vitest-environment node
/**
 * GRO-1063 route tests for GET /api/subjects: 404 outside server mode, 200
 * with no-store, 502 on CLI/schema failures without leaking stderr content,
 * and declared-secret redaction over the response fields.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

const execFileSyncMock = vi.fn();

vi.mock("node:child_process", () => ({
  execFileSync: (...args: unknown[]) => execFileSyncMock(...args),
}));

import { GET } from "@/app/api/subjects/route";

function listingPayload(overrides: Record<string, unknown> = {}) {
  return {
    schema_version: "1.0",
    roots: [
      { alias: "claude-user", available: true, subject_count: 1, truncated: false },
      { alias: "codex-user", available: false, subject_count: 0, truncated: false },
    ],
    subjects: [
      {
        id: "claude-user:demo",
        alias: "claude-user",
        relative_path: "demo",
        name: "demo",
        version: "1.2",
        digest: "a".repeat(64),
      },
    ],
    skipped: [
      { alias: "claude-user", relative_path: "linked", reason: "symlink" },
    ],
    skipped_truncated: false,
    truncated: false,
    ...overrides,
  };
}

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

describe("GET /api/subjects", () => {
  beforeEach(() => {
    process.env.MICRO_EVAL_SERVER_MODE = "true";
    process.env.MICRO_EVAL_DATA_ROOT = "/tmp/me-subjects-root";
    delete process.env.MICRO_EVAL_SECRET_LEAK;
    execFileSyncMock.mockReset();
  });
  afterEach(() => {
    process.env = { ...savedEnv };
  });

  it("returns 404 outside server mode", async () => {
    process.env.MICRO_EVAL_SERVER_MODE = "";
    const res = await GET();
    expect(res.status).toBe(404);
    await expect(res.json()).resolves.toEqual({ error: "not found" });
  });

  it("returns the listing with Cache-Control: no-store", async () => {
    execFileSyncMockReturnValue(JSON.stringify(listingPayload()));
    const res = await GET();
    expect(res.status).toBe(200);
    expect(res.headers.get("cache-control")).toBe("no-store");
    const body = await res.json();
    expect(body.subjects[0].id).toBe("claude-user:demo");
    expect(body.skipped[0]).toEqual({
      alias: "claude-user",
      relative_path: "linked",
      reason: "symlink",
    });
  });

  it("passes a fixed argv with the server data root and an allowlisted env", async () => {
    process.env.MICRO_EVAL_SECRET_LEAK = "sk-keep";
    process.env.SOME_UNRELATED_HOST_VAR = "must-not-leak";
    execFileSyncMockReturnValue(JSON.stringify(listingPayload()));
    await GET();
    const [bin, argv, options] = execFileSyncMock.mock.calls[0] as unknown as [
      string,
      string[],
      Record<string, Record<string, string>>,
    ];
    expect(bin).toBe("uv");
    expect(argv).toEqual([
      "run", "micro-eval", "subjects", "list", "--data-root", "/tmp/me-subjects-root",
    ]);
    expect(options.timeout).toBe(30_000);
    // Review round 3, finding 5: the child env is allowlisted — PATH/HOME,
    // MICRO_EVAL_* (including the secrets the CLI redactor needs) and UV_*,
    // never the full host environment.
    expect(options.env.PATH).toBe(process.env.PATH);
    expect(options.env.MICRO_EVAL_SECRET_LEAK).toBe("sk-keep");
    expect(options.env.MICRO_EVAL_DATA_ROOT).toBe("/tmp/me-subjects-root");
    expect("SOME_UNRELATED_HOST_VAR" in options.env).toBe(false);
  });

  it("returns 502 with a fixed message when the stdout fails the schema", async () => {
    // Extra field (e.g. a smuggled symlink target) must fail strict parsing.
    execFileSyncMockReturnValue(
      JSON.stringify(
        listingPayload({
          skipped: [{ alias: "a", relative_path: "x", reason: "symlink", target: "/etc" }],
        }),
      ),
    );
    const res = await GET();
    expect(res.status).toBe(502);
    await expect(res.json()).resolves.toEqual({ error: "subject list unavailable" });
  });

  it("returns 502 with a fixed message when stdout is not JSON", async () => {
    execFileSyncMockReturnValue("not json at all\n");
    const res = await GET();
    expect(res.status).toBe(502);
    await expect(res.json()).resolves.toEqual({ error: "subject list unavailable" });
  });

  it("maps a structured CLI refusal to 502 without traceback content", async () => {
    execFileSyncMockThrows(
      new CliFailure(
        'Traceback (most recent call last):\n  File "/Users/alice/src/cli.py", line 1\n{"error": "server subject roots are invalid", "kind": "internal"}\n',
        1,
      ),
    );
    const res = await GET();
    expect(res.status).toBe(502);
    const body = await res.json();
    expect(body.error).toContain("server subject roots are invalid");
    expect(JSON.stringify(body)).not.toContain("/Users/alice");
    expect(JSON.stringify(body)).not.toContain("Traceback");
  });

  it("never surfaces an unstructured stderr", async () => {
    execFileSyncMockThrows(new CliFailure("raw traceback /Users/x/secret", 2));
    const res = await GET();
    expect(res.status).toBe(502);
    await expect(res.json()).resolves.toEqual({
      error: "config command failed (exit 2)",
    });
  });

  it("redacts declared secrets from every response string field", async () => {
    process.env.MICRO_EVAL_SECRET_LEAK = "sk-test-123";
    execFileSyncMockReturnValue(
      JSON.stringify(
        listingPayload({
          subjects: [
            {
              id: "claude-user:sk-test-123",
              alias: "claude-user",
              relative_path: "sk-test-123",
              name: "sk-test-123",
              version: "sk-test-123",
              digest: "a".repeat(64),
            },
          ],
          skipped: [
            { alias: "claude-user", relative_path: "sk-test-123-link", reason: "symlink" },
          ],
        }),
      ),
    );
    const res = await GET();
    expect(res.status).toBe(200);
    const text = JSON.stringify(await res.json());
    expect(text).not.toContain("sk-test-123");
    expect(text).toContain("[REDACTED:MICRO_EVAL_SECRET_LEAK]");
    // The id stays consistent with the redacted alias/relative_path pair.
    const body = JSON.parse(text);
    expect(body.subjects[0].id).toBe(
      `${body.subjects[0].alias}:${body.subjects[0].relative_path}`,
    );
    expect(body.skipped[0].relative_path).toBe("[REDACTED:MICRO_EVAL_SECRET_LEAK]-link");
  });

  it("returns 200 with an empty list for an unavailable root", async () => {
    execFileSyncMockReturnValue(
      JSON.stringify(
        listingPayload({
          roots: [
            { alias: "codex-user", available: false, subject_count: 0, truncated: false },
          ],
          subjects: [],
        }),
      ),
    );
    const res = await GET();
    expect(res.status).toBe(200);
    const body = await res.json();
    expect(body.subjects).toEqual([]);
    expect(body.roots[0].available).toBe(false);
  });
});

function execFileSyncMockReturnValue(stdout: string): void {
  execFileSyncMock.mockImplementation(() => stdout);
}

function execFileSyncMockThrows(error: Error): void {
  execFileSyncMock.mockImplementation(() => {
    throw error;
  });
}
