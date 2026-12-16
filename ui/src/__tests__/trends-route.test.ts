// @vitest-environment node
/**
 * GRO-1284: GET /api/trends reads the SQLite index written by the Python
 * store. The fixture (tests/contract/trends/index.sql + expected.json) is
 * shared with tests/contract/test_trends_contract.py, so both readers must
 * return per-column, per-dimension breakpoints identically, including runs
 * that predate dimension digests.
 */

import { describe, it, expect, beforeAll, afterAll } from "vitest";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import Database from "better-sqlite3";
import { GET } from "@/app/api/trends/route";

const FIXTURE_DIR = path.resolve(__dirname, "../../../tests/contract/trends");

let root: string;
let previousRoot: string | undefined;

function makeProject(sql: string): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "me-trends-"));
  fs.mkdirSync(path.join(dir, ".micro-eval"));
  const db = new Database(path.join(dir, ".micro-eval", "index.db"));
  // The dump lists tables alphabetically, so a child can precede its parent.
  db.pragma("foreign_keys = OFF");
  db.exec(sql);
  db.close();
  return dir;
}

beforeAll(() => {
  previousRoot = process.env.MICRO_EVAL_PROJECT_ROOT;
  root = makeProject(fs.readFileSync(path.join(FIXTURE_DIR, "index.sql"), "utf-8"));
  process.env.MICRO_EVAL_PROJECT_ROOT = root;
});

afterAll(() => {
  if (previousRoot === undefined) delete process.env.MICRO_EVAL_PROJECT_ROOT;
  else process.env.MICRO_EVAL_PROJECT_ROOT = previousRoot;
  fs.rmSync(root, { recursive: true, force: true });
});

describe("GET /api/trends", () => {
  it("matches the Python reader on the shared fixture", async () => {
    const expected = JSON.parse(
      fs.readFileSync(path.join(FIXTURE_DIR, "expected.json"), "utf-8"),
    );
    const res = await GET(new Request("http://localhost/api/trends"));
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual(expected);
  });

  it("returns breakpoints per dimension for one column", async () => {
    const res = await GET(
      new Request("http://localhost/api/trends?configuration_id=cand"),
    );
    const series = await res.json();
    expect(series.dimension_breakpoints).toEqual({
      subject: ["run-04"],
      harness: ["run-06"],
      environment: ["run-06"],
    });
    expect(series.breakpoints.map((b: { basis: string }) => b.basis)).toEqual([
      "legacy",
      "dimension",
      "dimension",
    ]);
  });

  it("falls back to the legacy comparison on a pre-v2 index", async () => {
    // Remove the two v2 tables (and their rows) to mimic an unmigrated index.
    const stripped = fs
      .readFileSync(path.join(FIXTURE_DIR, "index.sql"), "utf-8")
      .replace(
        /CREATE TABLE (dimension_drift|run_configuration_dimensions) \([\s\S]*?\n\);\n/g,
        "",
      )
      .split("\n")
      .filter((line) => !/^INSERT INTO "(dimension_drift|run_configuration_dimensions)"/.test(line))
      .join("\n");
    const dir = makeProject(stripped);
    process.env.MICRO_EVAL_PROJECT_ROOT = dir;
    try {
      const res = await GET(
        new Request("http://localhost/api/trends?configuration_id=cand"),
      );
      expect(res.status).toBe(200);
      const series = await res.json();
      expect(series.points.every((p: { drift_basis: string | null }) => p.drift_basis !== "dimension")).toBe(true);
      expect(series.dimension_breakpoints).toEqual({});
    } finally {
      process.env.MICRO_EVAL_PROJECT_ROOT = root;
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });
});
