// @vitest-environment node
/**
 * GRO-1293 route contract tests for POST /api/workspaces/[id]/project/preview:
 * success, a draft with errors, timeout, oversized request, CLI failures, and
 * the process boundary (argv list, stdin, allowlisted env, no shell).
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import fs from "node:fs";
import path from "node:path";

const WS_ID = "ws-20260912T000000Z-abcdef01";
const WS_PATH = `/tmp/root/workspaces/${WS_ID}`;

vi.mock("@/lib/workspace-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/workspace-api")>();
  return { ...actual, resolveWorkspacePath: vi.fn((id: string) => (id === WS_ID ? WS_PATH : null)) };
});

type ExecCallback = (error: Error | null, stdout: string, stderr: string) => void;
type ExecHandler = (callback: ExecCallback) => void;
const execFileMock = vi.fn();
const stdinEnd = vi.fn();

vi.mock("node:child_process", () => ({
  execFile: (...args: unknown[]) => {
    const callback = args[args.length - 1] as ExecCallback;
    execFileMock(...args);
    // The handler is installed per test; it answers on the next tick, after
    // the code under test has written the draft to stdin.
    const handler = currentHandler;
    queueMicrotask(() => handler?.(callback));
    return { stdin: { on: vi.fn(), end: (...a: unknown[]) => stdinEnd(...a) } };
  },
  execFileSync: vi.fn(),
}));

let currentHandler: ExecHandler | null = null;

import { POST } from "@/app/api/workspaces/[id]/project/preview/route";
import { MAX_PREVIEW_BYTES } from "@/lib/preview-api";

const GOLDEN_DIR = path.resolve(__dirname, "../../../tests/contract/golden");
const OK_TEXT = fs.readFileSync(path.join(GOLDEN_DIR, "config-preview-components.json"), "utf-8");
const ERRORS_TEXT = fs.readFileSync(path.join(GOLDEN_DIR, "config-preview-errors.json"), "utf-8");

class ExecError extends Error {
  code?: number | string;
  killed?: boolean;
  signal?: string | null;
  constructor(init: { code?: number | string; killed?: boolean; signal?: string | null }) {
    super("command failed");
    Object.assign(this, init);
  }
}

function answer(stdout: string, error: Error | null = null, stderr = ""): void {
  currentHandler = (callback) => callback(error, stdout, stderr);
}

function post(body: string, headers: Record<string, string> = {}): Request {
  return new Request(`http://localhost/api/workspaces/${WS_ID}/project/preview`, {
    method: "POST",
    headers: { "content-type": "application/json", "x-micro-eval-member": "alice", ...headers },
    body,
  });
}

const ctx = { params: Promise.resolve({ id: WS_ID }) };
const DRAFT = JSON.stringify({ configurations: [{ id: "a", harness: "echo" }] });
const savedEnv = { ...process.env };

describe("POST /api/workspaces/[id]/project/preview", () => {
  beforeEach(() => {
    process.env.MICRO_EVAL_SERVER_MODE = "true";
    execFileMock.mockReset();
    stdinEnd.mockReset();
    currentHandler = null;
  });
  afterEach(() => {
    process.env = { ...savedEnv };
  });

  it("returns the CLI result unchanged for a valid draft", async () => {
    answer(OK_TEXT);
    const res = await POST(post(DRAFT), ctx);
    expect(res.status).toBe(200);
    expect(res.headers.get("cache-control")).toBe("no-store");
    await expect(res.json()).resolves.toEqual(JSON.parse(OK_TEXT));
  });

  it("returns 200 with valid:false and field-path errors for a draft with errors (exit 3)", async () => {
    answer(ERRORS_TEXT, new ExecError({ code: 3 }));
    const res = await POST(post(DRAFT), ctx);
    expect(res.status).toBe(200);
    const body = await res.json();
    expect(body.valid).toBe(false);
    expect(body.errors[0].path).toBe("configurations[0].params");
  });

  it("answers 504 when the CLI is killed by the timeout", async () => {
    answer("", new ExecError({ killed: true, signal: "SIGTERM" }));
    const res = await POST(post(DRAFT), ctx);
    expect(res.status).toBe(504);
    await expect(res.json()).resolves.toEqual({ error: "preview timed out" });
  });

  it("passes a timeout and an output cap to the child process", async () => {
    answer(OK_TEXT);
    await POST(post(DRAFT), ctx);
    const options = execFileMock.mock.calls[0][2] as { timeout: number; maxBuffer: number };
    expect(options.timeout).toBeGreaterThan(0);
    expect(options.timeout).toBeLessThanOrEqual(30_000);
    expect(options.maxBuffer).toBeGreaterThan(0);
  });

  it("answers 413 for a declared oversized body without starting the CLI", async () => {
    const res = await POST(post(DRAFT, { "content-length": String(MAX_PREVIEW_BYTES + 1) }), ctx);
    expect(res.status).toBe(413);
    expect(execFileMock).not.toHaveBeenCalled();
  });

  it("answers 413 for an oversized streamed body without starting the CLI", async () => {
    const big = JSON.stringify({ pad: "a".repeat(MAX_PREVIEW_BYTES) });
    const res = await POST(post(big), ctx);
    expect(res.status).toBe(413);
    expect(execFileMock).not.toHaveBeenCalled();
  });

  it.each(["not json", "null", "[]", "42", '"text"'])("rejects body %s with 400", async (body) => {
    const res = await POST(post(body), ctx);
    expect(res.status).toBe(400);
    expect(execFileMock).not.toHaveBeenCalled();
  });

  it("is a server-mode route and needs the JSON content type and member header", async () => {
    process.env.MICRO_EVAL_SERVER_MODE = "";
    expect((await POST(post(DRAFT), ctx)).status).toBe(404);
    process.env.MICRO_EVAL_SERVER_MODE = "true";
    const noMember = new Request("http://localhost/x", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: DRAFT,
    });
    expect((await POST(noMember, ctx)).status).toBe(400);
    const wrongType = post(DRAFT, { "content-type": "text/plain" });
    expect((await POST(wrongType, ctx)).status).toBe(400);
    expect(execFileMock).not.toHaveBeenCalled();
  });

  it("answers 404 for an unknown workspace", async () => {
    const res = await POST(post(DRAFT), { params: Promise.resolve({ id: "ws-20260912T000000Z-00000000" }) });
    expect(res.status).toBe(404);
  });

  it("runs the CLI with an argv list, the draft on stdin and an allowlisted env", async () => {
    process.env.SOME_UNRELATED_HOST_VAR = "must-not-leak";
    answer(OK_TEXT);
    await POST(post(DRAFT), ctx);
    const [bin, argv, options] = execFileMock.mock.calls[0] as unknown as [
      string,
      string[],
      { env: Record<string, string>; shell?: unknown },
    ];
    expect(bin).toBe("uv");
    expect(argv.slice(0, 5)).toEqual(["run", "micro-eval", "config", "preview", "--project"]);
    expect(argv[5]).toBe(WS_PATH);
    expect(argv).toContain("--data-root");
    expect(argv.join(" ")).not.toContain("echo"); // draft content never reaches argv
    expect(options.shell).toBeUndefined();
    expect("SOME_UNRELATED_HOST_VAR" in options.env).toBe(false);
    expect(stdinEnd).toHaveBeenCalledWith(DRAFT);
  });

  it("maps a structured CLI failure to its status and never leaks raw stderr", async () => {
    answer(
      "",
      new ExecError({ code: 1 }),
      'warning: stale lock\n{"error": "stdin must contain a single JSON object", "kind": "validation"}',
    );
    const validation = await POST(post(DRAFT), ctx);
    expect(validation.status).toBe(400);
    answer("", new ExecError({ code: 1 }), "Traceback ... /Users/x/secret");
    const raw = await POST(post(DRAFT), ctx);
    expect(raw.status).toBe(502);
    expect(JSON.stringify(await raw.json())).not.toContain("/Users/x");
  });

  it("returns 502 with a fixed message when the CLI payload breaks the schema", async () => {
    const tampered = { ...JSON.parse(OK_TEXT), extra: "x" };
    answer(JSON.stringify(tampered));
    const res = await POST(post(DRAFT), ctx);
    expect(res.status).toBe(502);
    await expect(res.json()).resolves.toEqual({ error: "config preview returned an invalid result" });
    answer("not json");
    expect((await POST(post(DRAFT), ctx)).status).toBe(502);
  });
});
