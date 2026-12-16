// @vitest-environment node
/**
 * GRO-1064 route contract for POST /api/quick-compare (plan §7.2): server
 * mode gate, write-request validation, strict body schema, the exact CLI
 * argv (prompt travels through stdin only), stderr kind mapping
 * (validation/queue_full/plan_build_failed/non-JSON), and the fact that
 * extra stdout fields never reach the browser.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

const execFileSyncMock = vi.fn();

vi.mock("node:child_process", () => ({
  execFileSync: (...args: unknown[]) => execFileSyncMock(...args),
}));

import { POST } from "@/app/api/quick-compare/route";

const DATA_ROOT = "/tmp/me-gro1064-test-root";

const WS_ID = "ws-20260929T000000Z-abcdef01";
const JOB_ID = "job-20260929T000000Z-5e6f7a8b";

function okStdout(extra: Record<string, unknown> = {}): string {
  return JSON.stringify({
    workspace_id: WS_ID,
    workspace_name: "quick-20260929T000000Z",
    job_id: JOB_ID,
    status: "queued",
    position: 1,
    plan_digest: "a".repeat(64),
    configurations: [
      { id: "a", role: "baseline", subject_id: null },
      { id: "b", role: "candidate", subject_id: "fixture:demo" },
    ],
    ...extra,
  });
}

function call(body: unknown, headers: Record<string, string> = {}): Promise<Response> {
  const request = new Request("http://localhost/api/quick-compare", {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-micro-eval-member": "alice",
      ...headers,
    },
    body: typeof body === "string" ? body : JSON.stringify(body),
  });
  return POST(request);
}

function cliFailure(stderr: string): { stderr: string; status: number } {
  return { stderr, status: 1 };
}

describe("POST /api/quick-compare", () => {
  const savedEnv = { ...process.env };

  beforeEach(() => {
    process.env.MICRO_EVAL_SERVER_MODE = "true";
    process.env.MICRO_EVAL_DATA_ROOT = DATA_ROOT;
    execFileSyncMock.mockReset();
  });

  afterEach(() => {
    process.env = { ...savedEnv };
  });

  it("answers 404 outside server mode", async () => {
    process.env.MICRO_EVAL_SERVER_MODE = "false";
    const res = await call({ a: null, b: "fixture:demo", prompt: "hi" });
    expect(res.status).toBe(404);
    expect(execFileSyncMock).not.toHaveBeenCalled();
  });

  it("requires the JSON content type and a valid member header", async () => {
    const noType = await call(
      { a: null, b: "fixture:demo", prompt: "hi" },
      { "content-type": "text/plain" },
    );
    expect(noType.status).toBe(400);
    const noMember = await call(
      { a: null, b: "fixture:demo", prompt: "hi" },
      { "x-micro-eval-member": "" },
    );
    expect(noMember.status).toBe(400);
    expect(execFileSyncMock).not.toHaveBeenCalled();
  });

  it("rejects extra keys, repetitions outside 1|3, project: ids, and both-none with 400", async () => {
    for (const body of [
      { a: null, b: "fixture:demo", prompt: "hi", path: "/etc" },
      { a: null, b: "fixture:demo", prompt: "hi", command: ["x"] },
      // GRO-1066 (R13) widened the whitelist to 1 | 3; 2 stays refused.
      { a: null, b: "fixture:demo", prompt: "hi", repetitions: 2 },
      { a: null, b: "fixture:demo", prompt: "hi", repetitions: 100 },
      { a: "project:skills/demo", b: null, prompt: "hi" },
      { a: null, b: null, prompt: "hi" },
      // GRO-1239: tier fields are validated, not passed through blindly.
      { a: null, b: "fixture:demo", prompt: "hi", a_tools: "root", confirm_tools: true },
      { a: null, b: "fixture:demo", prompt: "hi", a_tools: "web" }, // no confirmation
      { a: null, b: "fixture:demo", prompt: "hi", confirm_tools: "true" },
      { a: "fixture:one", b: "fixture:two", prompt: "hi", b_tools: "web", confirm_tools: true },
    ]) {
      const res = await call(body);
      expect(res.status).toBe(400);
      expect(execFileSyncMock).not.toHaveBeenCalled();
    }
  });

  it("forwards tiers and confirmations to the CLI stdin and keeps edit/edit bodies free of them (GRO-1239)", async () => {
    execFileSyncMock.mockReturnValue(okStdout());
    const res = await call({
      a: "fixture:demo", b: "fixture:demo", prompt: "hi",
      a_tools: "edit", b_tools: "shell", confirm_tools: true, confirm_unsandboxed: true,
    });
    expect(res.status).toBe(201);
    const [, , options] = execFileSyncMock.mock.calls[0] as [string, string[], { input?: string }];
    expect(JSON.parse(options.input as string)).toEqual({
      a: "fixture:demo", b: "fixture:demo", prompt: "hi",
      a_tools: "edit", b_tools: "shell", confirm_tools: true, confirm_unsandboxed: true,
    });
  });

  it("forwards repetitions: 3 (the run-3-times switch) to the CLI stdin (R13)", async () => {
    execFileSyncMock.mockReturnValue(okStdout());
    const res = await call({ a: null, b: "fixture:demo", prompt: "hi", repetitions: 3 });

    expect(res.status).toBe(201);
    const [, , options] = execFileSyncMock.mock.calls[0] as [
      string,
      string[],
      { input?: string },
    ];
    expect(options.input).toBe(
      JSON.stringify({ a: null, b: "fixture:demo", prompt: "hi", repetitions: 3 }),
    );
  });

  it("rejects float spellings of repetitions in the raw JSON body (review finding 1)", async () => {
    // JSON.parse turns 3.0 into the plain value 3, so the float spelling is
    // checked lexically before parsing; Python's isinstance(int) check
    // refuses the same payload on the CLI stdin path.
    for (const raw of [
      '{"a": null, "b": "fixture:demo", "prompt": "hi", "repetitions": 3.0}',
      '{"a": null, "b": "fixture:demo", "prompt": "hi", "repetitions": 3.00}',
      '{"a": null, "b": "fixture:demo", "prompt": "hi", "repetitions": 3e0}',
      '{"a": null, "b": "fixture:demo", "prompt": "hi", "repetitions": 1.0}',
      '{"a": null, "b": "fixture:demo", "prompt": "hi", "repetitions": 1E2}',
      '{ "repetitions" : 3.5, "a": null, "b": "fixture:demo", "prompt": "hi" }',
      // Round 3: escaped key spellings parse to `repetitions` but never
      // match a literal pattern — the tokenizer must unescape keys.
      '{"a": null, "b": "fixture:demo", "prompt": "hi", "repetitio\\u006es": 3.0}',
      '{"a": null, "b": "fixture:demo", "prompt": "hi", "\\u0072epetitions": 1.5}',
      '{"a": null, "b": "fixture:demo", "prompt": "hi", "re\\u0070etitions": 3e0}',
    ]) {
      const res = await call(raw);
      expect(res.status).toBe(400);
      expect(execFileSyncMock).not.toHaveBeenCalled();
    }
    // Integer spellings still pass the lexical guard (the schema decides).
    execFileSyncMock.mockReturnValue(okStdout());
    const ok = await call('{"a": null, "b": "fixture:demo", "prompt": "hi", "repetitions": 3}');
    expect(ok.status).toBe(201);
    // Escaped keys with an integer value fall through to the schema too.
    const okEscaped = await call(
      '{"a": null, "b": "fixture:demo", "prompt": "hi", "repetitio\\u006es": 3}',
    );
    expect(okEscaped.status).toBe(201);
  });

  it("spawns the CLI with the fixed argv and the request only on stdin", async () => {
    execFileSyncMock.mockReturnValue(okStdout());
    const res = await call({ a: null, b: "fixture:demo", prompt: "hello prompt" });

    expect(res.status).toBe(201);
    expect(execFileSyncMock).toHaveBeenCalledTimes(1);
    const [bin, argv, options] = execFileSyncMock.mock.calls[0] as [
      string,
      string[],
      { input?: string; env?: NodeJS.ProcessEnv },
    ];
    expect(bin).toBe("uv");
    expect(argv).toEqual([
      "run",
      "micro-eval",
      "workspace",
      "quick-compare",
      "--data-root",
      DATA_ROOT,
      "--owner",
      "alice",
    ]);
    expect(options.input).toBe(JSON.stringify({ a: null, b: "fixture:demo", prompt: "hello prompt" }));
    expect(JSON.stringify(argv)).not.toContain("hello prompt");
  });

  it("passes only the allowlisted environment to the CLI child (review 2)", async () => {
    const saved = process.env.SOME_UNRELATED_GRO1064_VAR;
    process.env.SOME_UNRELATED_GRO1064_VAR = "leak-me";
    execFileSyncMock.mockReturnValue(okStdout());
    try {
      const res = await call({ a: null, b: "fixture:demo", prompt: "hi" });
      expect(res.status).toBe(201);
      const [, , options] = execFileSyncMock.mock.calls[0] as [
        string,
        string[],
        { env?: NodeJS.ProcessEnv },
      ];
      expect(options.env).toBeDefined();
      expect(options.env!.SOME_UNRELATED_GRO1064_VAR).toBeUndefined();
      expect(options.env!.PATH).toBe(process.env.PATH);
      expect(options.env!.HOME).toBe(process.env.HOME);
      expect(options.env!.MICRO_EVAL_SERVER_MODE).toBe("true");
    } finally {
      if (saved === undefined) delete process.env.SOME_UNRELATED_GRO1064_VAR;
      else process.env.SOME_UNRELATED_GRO1064_VAR = saved;
    }
  });

  it("returns only the four browser fields even when stdout carries more", async () => {
    execFileSyncMock.mockReturnValue(okStdout({ secret_extra: "leak" }));
    const res = await call({ a: null, b: "fixture:demo", prompt: "hi" });
    expect(res.status).toBe(201);
    expect(await res.json()).toEqual({
      workspace_id: WS_ID,
      job_id: JOB_ID,
      status: "queued",
      position: 1,
    });
  });

  it("maps a validation refusal to 400 with the server message", async () => {
    execFileSyncMock.mockImplementation(() => {
      throw cliFailure('{"error": "subject \\"fixture:x\\" is not in the subject list", "kind": "validation"}\n');
    });
    const res = await call({ a: null, b: "fixture:x", prompt: "hi" });
    expect(res.status).toBe(400);
    const body = (await res.json()) as { error: string };
    expect(body.error).toContain("not in the subject list");
  });

  it("maps queue_full to 429 with the verified workspace id", async () => {
    execFileSyncMock.mockImplementation(() => {
      throw cliFailure(
        `{"error": "queue is full (1/1)", "kind": "queue_full", "workspace_id": "${WS_ID}"}\n`,
      );
    });
    const res = await call({ a: null, b: "fixture:demo", prompt: "hi" });
    expect(res.status).toBe(429);
    const body = (await res.json()) as { error: string; workspace_id: string };
    expect(body.workspace_id).toBe(WS_ID);
  });

  it("drops a malformed workspace id from a queue_full refusal", async () => {
    execFileSyncMock.mockImplementation(() => {
      throw cliFailure('{"error": "queue is full", "kind": "queue_full", "workspace_id": "/etc/passwd"}\n');
    });
    const res = await call({ a: null, b: "fixture:demo", prompt: "hi" });
    expect(res.status).toBe(429);
    const body = (await res.json()) as { workspace_id?: string };
    expect(body.workspace_id).toBeUndefined();
  });

  it("maps plan_build_failed to 502 with a sanitized detail", async () => {
    execFileSyncMock.mockImplementation(() => {
      throw cliFailure(
        '{"error": "plan_build_failed", "kind": "plan_build_failed", "detail": "bad plan at /tmp/x"}\n',
      );
    });
    const res = await call({ a: null, b: "fixture:demo", prompt: "hi" });
    expect(res.status).toBe(502);
    const body = (await res.json()) as { error: string; detail?: string };
    expect(body.error).toBe("failed to build run plan");
    expect(body.detail).not.toContain("/tmp/x");
  });

  it("forwards the CLI detail for internal refusions instead of a bare exit code (review 4)", async () => {
    execFileSyncMock.mockImplementation(() => {
      throw cliFailure(
        '{"error": "internal error (OperationalError)", "kind": "internal", "detail": "database is locked"}\n',
      );
    });
    const res = await call({ a: null, b: "fixture:demo", prompt: "hi" });
    expect(res.status).toBe(502);
    const body = (await res.json()) as { error: string; detail?: string };
    expect(body.error).toBe("quick compare failed");
    expect(body.detail).toContain("database is locked");
  });

  it("maps a non-JSON stderr (raw traceback) to a fixed 502 message", async () => {
    execFileSyncMock.mockImplementation(() => {
      throw cliFailure("Traceback (most recent call last):\n  File \"/srv/secret.py\", line 1\nboom\n");
    });
    const res = await call({ a: null, b: "fixture:demo", prompt: "hi" });
    expect(res.status).toBe(502);
    const body = (await res.json()) as { error: string; detail?: string };
    expect(body.error).not.toContain("Traceback");
    expect(JSON.stringify(body)).not.toContain("/srv/secret.py");
  });

  it("rejects a stdout payload that fails the strict result schema", async () => {
    execFileSyncMock.mockReturnValue(JSON.stringify({ workspace_id: "not-a-ws-id" }));
    const res = await call({ a: null, b: "fixture:demo", prompt: "hi" });
    expect(res.status).toBe(502);
  });

  it("treats position 0 (worker already picked the job up) as success, not 502 (review 3-1)", async () => {
    // Simulates the observed outcome of a worker dequeuing between the
    // insert and the position count: the enqueue succeeded, so a 502 here
    // would push the user into a duplicate workspace/job on retry.
    execFileSyncMock.mockReturnValue(okStdout({ position: 0 }));
    const res = await call({ a: null, b: "fixture:demo", prompt: "hi" });
    expect(res.status).toBe(201);
    expect(await res.json()).toEqual({
      workspace_id: WS_ID,
      job_id: JOB_ID,
      status: "queued",
      position: 0,
    });
  });
});
