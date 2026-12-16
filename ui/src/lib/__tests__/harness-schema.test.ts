// @vitest-environment node
/**
 * GRO-1285: the harness catalog schema parses the cross-language golden
 * `harness-catalog.json` (written from the real `harness list` payload) and
 * rejects any extra field, so nothing secret-shaped can ride along.
 */

import { describe, it, expect } from "vitest";
import fs from "node:fs";
import path from "node:path";
import { HarnessCatalogSchema } from "../harness-schema";

const GOLDEN_PATH = path.resolve(__dirname, "../../../../tests/contract/golden/harness-catalog.json");

function loadGolden(): Record<string, unknown> {
  return JSON.parse(fs.readFileSync(GOLDEN_PATH, "utf-8"));
}

describe("HarnessCatalogSchema", () => {
  it("parses the golden catalog", () => {
    const catalog = HarnessCatalogSchema.parse(loadGolden());
    expect(catalog.harnesses.map((h) => h.id)).toEqual(["claude-code", "codex-cli", "echo", "custom"]);
    const claude = catalog.harnesses[0];
    expect(claude.params.map((p) => p.name)).toEqual(["max_turns", "permission_mode", "allowed_tools"]);
    expect(claude.params[0].default).toBe(10);
    expect(claude.cost_self_report).toBe(true);
  });

  it("rejects an extra field on an entry", () => {
    const golden = loadGolden() as { harnesses: Record<string, unknown>[] };
    golden.harnesses[0].executable = "/usr/local/bin/claude";
    expect(() => HarnessCatalogSchema.parse(golden)).toThrow();
  });

  it("rejects an unknown schema version", () => {
    expect(() => HarnessCatalogSchema.parse({ ...loadGolden(), schema_version: "2.0" })).toThrow();
  });
});
