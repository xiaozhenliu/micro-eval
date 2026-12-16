// @vitest-environment node
/**
 * Save-annotation route contract (GRO-1283): both evaluate routes accept and
 * validate `failure_tags`, forward them to the CLI, and never echo a rejected
 * tag back to the caller.
 */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const paths = vi.hoisted(() => ({ runsDir: "" }));
const execMock = vi.hoisted(() => vi.fn());
const GOLDEN_RUN = path.resolve(__dirname, "../../../tests/contract/golden/run-phase2-full.json");
const golden = JSON.parse(fs.readFileSync(GOLDEN_RUN, "utf-8"));
const RUN_ID: string = golden.id;
const CELL_ID: string = golden.results[0].cell_id;

vi.mock("@/lib/server-mode", () => ({ isServerMode: () => false }));
vi.mock("node:child_process", () => ({ execFileSync: execMock }));
vi.mock("@/lib/api", () => ({
  getProjectRoot: () => "/tmp/project-root",
  getRun: async () => golden,
}));
vi.mock("@/lib/workspace-api", () => ({
  resolveWorkspacePath: () => paths.runsDir,
  resolveWorkspaceRunDir: (_ws: string, runId: string) => path.join(paths.runsDir, runId),
  resolveInsideRunDir: (runDir: string, fileName: string) => path.join(runDir, fileName),
}));

import { POST as localPost } from "@/app/api/runs/[id]/cells/[cellId]/evaluate/route";
import { POST as workspacePost } from "@/app/api/workspaces/[id]/runs/[runId]/cells/[cellId]/evaluate/route";
import * as serverMode from "@/lib/server-mode";

const BASE = { pass_fail: "fail", score: 0, comment: "x" };

function request(body: unknown) {
  return new Request("http://localhost/api/evaluate", {
    method: "POST",
    headers: { "content-type": "application/json", "X-Micro-Eval-Member": "alice" },
    body: JSON.stringify(body),
  });
}

beforeEach(() => {
  paths.runsDir = fs.mkdtempSync(path.join(os.tmpdir(), "micro-eval-evaluate-route-"));
  fs.mkdirSync(path.join(paths.runsDir, RUN_ID), { recursive: true });
  fs.writeFileSync(path.join(paths.runsDir, RUN_ID, "run.json"), JSON.stringify(golden));
  execMock.mockReset();
  execMock.mockReturnValue(JSON.stringify({ evaluation: {}, evidence: {}, decision: null }));
});

afterEach(() => {
  fs.rmSync(paths.runsDir, { recursive: true, force: true });
});

const routes = [
  {
    name: "local route",
    serverMode: false,
    call: (body: unknown) => localPost(request(body), { params: Promise.resolve({ id: RUN_ID, cellId: CELL_ID }) }),
  },
  {
    name: "workspace route",
    serverMode: true,
    call: (body: unknown) =>
      workspacePost(request(body), { params: Promise.resolve({ id: "ws-test", runId: RUN_ID, cellId: CELL_ID }) }),
  },
];

describe.each(routes)("evaluate $name: failure_tags", ({ serverMode: inServer, call }) => {
  beforeEach(() => {
    vi.spyOn(serverMode, "isServerMode").mockReturnValue(inServer);
  });
  afterEach(() => vi.restoreAllMocks());

  it("forwards de-duplicated tags to the CLI over stdin", async () => {
    const response = await call({ ...BASE, failure_tags: ["wrong-format", "a", "wrong-format"] });
    expect(response.status).toBe(200);
    const sent = JSON.parse(execMock.mock.calls[0][2].input);
    expect(sent.failure_tags).toEqual(["wrong-format", "a"]);
  });

  it("defaults to an empty list so untagged saves keep working", async () => {
    const response = await call(BASE);
    expect(response.status).toBe(200);
    expect(JSON.parse(execMock.mock.calls[0][2].input).failure_tags).toEqual([]);
  });

  it.each([
    [["Bad Tag"]],
    [["<script>alert(1)</script>"]],
    [["x".repeat(41)]],
    [[""]],
    [Array.from({ length: 11 }, (_, i) => `t${i}`)],
    ["wrong-format"],
    [[42]],
  ])("rejects %j with 400 and does not call the CLI", async (bad) => {
    const response = await call({ ...BASE, failure_tags: bad });
    expect(response.status).toBe(400);
    const text = JSON.stringify(await response.json());
    expect(text).not.toContain("<script>");
    expect(text).not.toContain("xxxxxxxx");
    expect(execMock).not.toHaveBeenCalled();
  });
});
