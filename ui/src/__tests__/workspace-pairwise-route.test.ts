// @vitest-environment node
/**
 * Pairwise API route tests (GRO-1065): server-mode gating, member header
 * handling, exact CLI argv/stdin forwarding, strict payload validation and
 * the already_voted -> 409 mapping.
 */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const paths = vi.hoisted(() => ({ runsDir: "" }));
const execMock = vi.hoisted(() => vi.fn());

vi.mock("@/lib/server-mode", () => ({ isServerMode: () => true }));
vi.mock("@/lib/workspace-api", () => ({
  getWorkspaceRunsDir: () => paths.runsDir,
  resolveWorkspacePath: () => paths.runsDir,
  resolveWorkspaceRunDir: (_workspaceId: string, runId: string) => path.join(paths.runsDir, runId),
  resolveInsideRunDir: (runDir: string, fileName: string) => path.join(runDir, fileName),
}));
vi.mock("node:child_process", () => ({
  execFileSync: execMock,
}));

import { GET, POST } from "@/app/api/workspaces/[id]/runs/[runId]/pairwise/route";

const RUN_ID = "run-pairwise-fixture";
const WORKSPACE_ID = "ws-test";

function blindViewPayload() {
  return {
    schema_version: "1.0",
    state: "blind",
    total_pairs: 1,
    voted_pairs: 0,
    skipped_pairs: 0,
    pairs: [
      {
        pair_id: "pair-0000000000000001",
        index: 1,
        task_id: "task-1",
        repetition: 1,
        voted: false,
        blocked: false,
        my_vote: null,
        left: {
          status: "pass",
          text: "left output",
          text_source: "output",
          truncated: false,
          original_bytes: 12,
          cost: null,
        },
        right: {
          status: "pass",
          text: "right output",
          text_source: "output",
          truncated: false,
          original_bytes: 13,
          cost: null,
        },
      },
    ],
    reveal: null,
  };
}

function context() {
  return { params: Promise.resolve({ id: WORKSPACE_ID, runId: RUN_ID }) };
}

beforeEach(() => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "micro-eval-pairwise-route-"));
  paths.runsDir = tmpDir;
  fs.mkdirSync(path.join(tmpDir, RUN_ID), { recursive: true });
  fs.writeFileSync(path.join(tmpDir, RUN_ID, "run.json"), JSON.stringify({ id: RUN_ID }));
  execMock.mockReset();
});

afterEach(() => {
  fs.rmSync(paths.runsDir, { recursive: true, force: true });
  paths.runsDir = "";
});

describe("workspace pairwise route: GET", () => {
  it("forwards the member header as evaluator with a fixed argv", async () => {
    execMock.mockReturnValue(JSON.stringify(blindViewPayload()));
    const response = await GET(
      new Request(`http://localhost/api/workspaces/${WORKSPACE_ID}/runs/${RUN_ID}/pairwise`, {
        headers: { "X-Micro-Eval-Member": "alice" },
      }),
      context(),
    );
    expect(response.status).toBe(200);
    expect(execMock).toHaveBeenCalledTimes(1);
    const [bin, args, options] = execMock.mock.calls[0];
    expect(bin).toBe("uv");
    expect(args).toEqual(["run", "micro-eval", "pairwise", "view", "--run-id", RUN_ID]);
    expect(options.input).toBe(JSON.stringify({ evaluator: "alice" }));
    expect(options.cwd).toBe(paths.runsDir);
    expect(response.headers.get("cache-control")).toBe("no-store");
    const body = await response.json();
    expect(body.state).toBe("blind");
    expect(body.pairs).toHaveLength(1);
  });

  it("returns 400 without a member header", async () => {
    const response = await GET(
      new Request(`http://localhost/api/workspaces/${WORKSPACE_ID}/runs/${RUN_ID}/pairwise`),
      context(),
    );
    expect(response.status).toBe(400);
    expect(execMock).not.toHaveBeenCalled();
  });

  it("returns 502 without passthrough when the CLI injects identity fields", async () => {
    const poisoned = blindViewPayload() as { pairs: Array<Record<string, unknown>> };
    poisoned.pairs[0].configuration_id = "cfg-alpha-7f3";
    execMock.mockReturnValue(JSON.stringify(poisoned));
    const response = await GET(
      new Request(`http://localhost/api/workspaces/${WORKSPACE_ID}/runs/${RUN_ID}/pairwise`, {
        headers: { "X-Micro-Eval-Member": "alice" },
      }),
      context(),
    );
    expect(response.status).toBe(502);
    const text = JSON.stringify(await response.json());
    expect(text).not.toContain("cfg-alpha-7f3");
  });

  it("sets Cache-Control: no-store on every GET response", async () => {
    execMock.mockReturnValue(JSON.stringify(blindViewPayload()));
    const response = await GET(
      new Request(`http://localhost/api/workspaces/${WORKSPACE_ID}/runs/${RUN_ID}/pairwise`, {
        headers: { "X-Micro-Eval-Member": "alice" },
      }),
      context(),
    );
    expect(response.headers.get("cache-control")).toBe("no-store");

    const missing = await GET(
      new Request(`http://localhost/api/workspaces/${WORKSPACE_ID}/runs/${RUN_ID}/pairwise`),
      context(),
    );
    expect(missing.status).toBe(400);
    expect(missing.headers.get("cache-control")).toBe("no-store");
  });

  it("drops unknown kind/reason from foreign structured stderr (no passthrough)", async () => {
    execMock.mockImplementation(() => {
      throw Object.assign(
        new Error("uv failed"),
        {
          stderr: JSON.stringify({
            error: "failed to read /etc/secret-config for cfg-alpha-7f3",
            kind: "dependency_error",
            reason: "path:/etc/secret-config",
          }),
          status: 1,
        },
      );
    });
    const response = await GET(
      new Request(`http://localhost/api/workspaces/${WORKSPACE_ID}/runs/${RUN_ID}/pairwise`, {
        headers: { "X-Micro-Eval-Member": "alice" },
      }),
      context(),
    );
    expect(response.status).toBe(502);
    const body = await response.json();
    expect(body.error).toBe("pairwise backend failed");
    expect(body.kind).toBeUndefined();
    expect(body.reason).toBeUndefined();
    const text = JSON.stringify(body);
    expect(text).not.toContain("/etc/secret-config");
    expect(text).not.toContain("cfg-alpha-7f3");
  });

  it("never echoes the stderr error text even when kind/reason are known (round 3, #5)", async () => {
    execMock.mockImplementation(() => {
      throw Object.assign(
        new Error("x"),
        {
          stderr: JSON.stringify({
            error: "cannot compare cfg-alpha-7f3 (Alpha Hidden Name) in /home/xz/runs/secret",
            kind: "validation",
            reason: "not_pairwise",
          }),
          status: 1,
        },
      );
    });
    const response = await GET(
      new Request(`http://localhost/api/workspaces/${WORKSPACE_ID}/runs/${RUN_ID}/pairwise`, {
        headers: { "X-Micro-Eval-Member": "alice" },
      }),
      context(),
    );
    expect(response.status).toBe(422);
    const body = await response.json();
    expect(body.error).toBe(
      "blind comparison requires a run with exactly two configurations",
    );
    const text = JSON.stringify(body);
    expect(text).not.toContain("cfg-alpha-7f3");
    expect(text).not.toContain("Alpha Hidden Name");
    expect(text).not.toContain("/home/xz/runs/secret");
  });

  it("drops an unlisted reason even when the kind is known", async () => {
    execMock.mockImplementation(() => {
      throw Object.assign(
        new Error("x"),
        {
          stderr: JSON.stringify({ error: "boom", kind: "validation", reason: "path:/home/xz/leak" }),
          status: 1,
        },
      );
    });
    const response = await GET(
      new Request(`http://localhost/api/workspaces/${WORKSPACE_ID}/runs/${RUN_ID}/pairwise`, {
        headers: { "X-Micro-Eval-Member": "alice" },
      }),
      context(),
    );
    expect(response.status).toBe(422);
    const body = await response.json();
    expect(body.reason).toBeUndefined();
    expect(JSON.stringify(body)).not.toContain("/home/xz/leak");
  });

  it("maps CLI failures: not_pairwise -> 422, run_not_finished -> 409, not_found -> 404", async () => {
    const cases: Array<[Record<string, string>, number]> = [
      [{ error: "blind comparison requires two configurations", kind: "validation", reason: "not_pairwise" }, 422],
      [{ error: "run has not finished", kind: "conflict", reason: "run_not_finished" }, 409],
      [{ error: "run not found", kind: "not_found", reason: "run_not_found" }, 404],
    ];
    for (const [cliError, status] of cases) {
      execMock.mockImplementation(() => {
        throw Object.assign(new Error("failed"), { stderr: JSON.stringify(cliError), status: 1 });
      });
      const response = await GET(
        new Request(`http://localhost/api/workspaces/${WORKSPACE_ID}/runs/${RUN_ID}/pairwise`, {
          headers: { "X-Micro-Eval-Member": "alice" },
        }),
        context(),
      );
      expect(response.status).toBe(status);
      const body = await response.json();
      expect(body.reason).toBe(cliError.reason);
    }
  });
});

describe("workspace pairwise route: POST", () => {
  const validBody = { pair_id: "pair-0000000000000001", winner: "left", comment: "" };

  function postRequest(body: unknown, headers: Record<string, string> = {}) {
    return POST(
      new Request(`http://localhost/api/workspaces/${WORKSPACE_ID}/runs/${RUN_ID}/pairwise`, {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "X-Micro-Eval-Member": "alice",
          ...headers,
        },
        body: JSON.stringify(body),
      }),
      context(),
    );
  }

  it("forwards the vote with the member as evaluator", async () => {
    execMock.mockReturnValue(
      JSON.stringify({ schema_version: "1.0", state: "blind", voted_pairs: 1, total_pairs: 3 }),
    );
    const response = await postRequest(validBody);
    expect(response.status).toBe(200);
    const [bin, args, options] = execMock.mock.calls[0];
    expect(bin).toBe("uv");
    expect(args).toEqual(["run", "micro-eval", "pairwise", "vote", "--run-id", RUN_ID]);
    expect(JSON.parse(options.input)).toEqual({
      ...validBody,
      left_failure_tags: [],
      right_failure_tags: [],
      evaluator: "alice",
    });
    const body = await response.json();
    expect(body.voted_pairs).toBe(1);
  });

  it("forwards per-slot failure tags de-duplicated, in input order", async () => {
    execMock.mockReturnValue(
      JSON.stringify({ schema_version: "1.0", state: "blind", voted_pairs: 1, total_pairs: 3 }),
    );
    const response = await postRequest({
      ...validBody,
      left_failure_tags: ["a", "b", "a"],
      right_failure_tags: ["wrong-format"],
    });
    expect(response.status).toBe(200);
    const sent = JSON.parse(execMock.mock.calls[0][2].input);
    expect(sent.left_failure_tags).toEqual(["a", "b"]);
    expect(sent.right_failure_tags).toEqual(["wrong-format"]);
  });

  it("rejects invalid or too many failure tags with 400 and never calls the CLI", async () => {
    const tooMany = Array.from({ length: 11 }, (_, i) => `t${i}`);
    for (const bad of [["Bad Tag"], ["<img src=x>"], ["x".repeat(41)], [""], tooMany, "not-a-list"]) {
      const response = await postRequest({ ...validBody, left_failure_tags: bad });
      expect(response.status).toBe(400);
      expect(JSON.stringify(await response.json())).not.toContain("<img");
    }
    const response = await postRequest({ ...validBody, right_failure_tags: ["UPPER"] });
    expect(response.status).toBe(400);
    expect(execMock).not.toHaveBeenCalled();
  });

  it("maps a CLI invalid_failure_tags failure to a fixed 422 message", async () => {
    execMock.mockImplementation(() => {
      throw Object.assign(new Error("failed"), {
        stderr: JSON.stringify({ error: "echo <b>x</b>", kind: "validation", reason: "invalid_failure_tags" }),
        status: 1,
      });
    });
    const response = await postRequest({ ...validBody, left_failure_tags: ["ok"] });
    expect(response.status).toBe(422);
    const body = await response.json();
    expect(body.reason).toBe("invalid_failure_tags");
    expect(body.error).toBe("invalid failure tags");
  });

  it("returns 400 without a member header", async () => {
    const response = await POST(
      new Request(`http://localhost/api/workspaces/${WORKSPACE_ID}/runs/${RUN_ID}/pairwise`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(validBody),
      }),
      context(),
    );
    expect(response.status).toBe(400);
    expect(execMock).not.toHaveBeenCalled();
  });

  it("returns 400 without a JSON content type", async () => {
    const response = await POST(
      new Request(`http://localhost/api/workspaces/${WORKSPACE_ID}/runs/${RUN_ID}/pairwise`, {
        method: "POST",
        headers: { "X-Micro-Eval-Member": "alice" },
        body: JSON.stringify(validBody),
      }),
      context(),
    );
    expect(response.status).toBe(400);
    expect(execMock).not.toHaveBeenCalled();
  });

  it("rejects an evaluator field in the body, bad pair ids, bad winners and long comments", async () => {
    const badBodies = [
      { ...validBody, evaluator: "attacker" },
      { ...validBody, pair_id: "pair-ZZZ" },
      { ...validBody, winner: "up" },
      { ...validBody, comment: "x".repeat(5001) },
    ];
    for (const body of badBodies) {
      const response = await postRequest(body);
      expect(response.status).toBe(400);
      expect(execMock).not.toHaveBeenCalled();
    }
  });

  it("maps already_voted to 409 and marks error responses no-store", async () => {
    execMock.mockImplementation(() => {
      throw Object.assign(
        new Error("voted"),
        { stderr: JSON.stringify({ error: "this member already voted", kind: "conflict", reason: "already_voted" }), status: 1 },
      );
    });
    const response = await postRequest(validBody);
    expect(response.status).toBe(409);
    expect(response.headers.get("cache-control")).toBe("no-store");
    const body = await response.json();
    expect(body.reason).toBe("already_voted");
  });

  it("marks zod-rejection responses no-store as well", async () => {
    const response = await postRequest({ ...validBody, winner: "up" });
    expect(response.status).toBe(400);
    expect(response.headers.get("cache-control")).toBe("no-store");
  });
});

// Silence the unused import when execFileSync is replaced by the mock.
void execFileSync;
