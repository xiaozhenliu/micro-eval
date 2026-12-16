// @vitest-environment node
/**
 * GRO-1293: the preview schema parses the cross-language goldens (written
 * from the real `config preview` result) and stays strict.
 */
import { describe, it, expect } from "vitest";
import fs from "node:fs";
import path from "node:path";
import { ColumnPreviewSchema, ConfigPreviewSchema } from "../preview-schema";

const GOLDEN_DIR = path.resolve(__dirname, "../../../../tests/contract/golden");
const load = (name: string) => JSON.parse(fs.readFileSync(path.join(GOLDEN_DIR, name), "utf-8"));

describe("ConfigPreviewSchema", () => {
  it.each([
    "config-preview-components.json",
    "config-preview-errors.json",
    "config-preview-matrix.json",
    "config-preview-matrix-errors.json",
  ])("parses %s", (name) => {
    expect(() => ConfigPreviewSchema.parse(load(name))).not.toThrow();
  });

  it("keeps the dimensions and field paths of the valid golden", () => {
    const preview = ConfigPreviewSchema.parse(load("config-preview-components.json"));
    expect(preview.valid).toBe(true);
    expect(preview.columns.map((c) => c.differing_dimensions)).toEqual([null, ["agent"], ["agent", "subject"]]);
    const broken = ConfigPreviewSchema.parse(load("config-preview-errors.json"));
    expect(broken.errors[0].path).toBe("configurations[0].params");
  });

  it("keeps the matrix draft columns and matrix error path (GRO-1286)", () => {
    const preview = ConfigPreviewSchema.parse(load("config-preview-matrix.json"));
    expect(preview.columns.map((c) => c.id)).toEqual(["default", "claude-sonnet-5-5"]);
    expect(preview.columns.map((c) => c.differing_dimensions)).toEqual([null, ["model"]]);
    const broken = ConfigPreviewSchema.parse(load("config-preview-matrix-errors.json"));
    expect(broken.errors[0].path).toBe("matrix.params[1]");
  });

  it("rejects an unexpected field at every level", () => {
    const top = load("config-preview-components.json");
    top.extra = 1;
    expect(() => ConfigPreviewSchema.parse(top)).toThrow();
    const column = load("config-preview-components.json");
    column.columns[0].env = {};
    expect(() => ConfigPreviewSchema.parse(column)).toThrow();
    const error = load("config-preview-errors.json");
    error.errors[0].input = "x";
    expect(() => ConfigPreviewSchema.parse(error)).toThrow();
  });

  it("rejects an unknown dimension name", () => {
    const bad = load("config-preview-components.json");
    bad.columns[1].differing_dimensions = ["colour"];
    expect(() => ConfigPreviewSchema.parse(bad)).toThrow();
  });
});

describe("ColumnPreviewSchema", () => {
  it("adds the edited column position and ids, and stays strict", () => {
    const base = { ...load("config-preview-components.json"), edited_index: 1, configuration_ids: ["a", null] };
    expect(ColumnPreviewSchema.parse(base).configuration_ids).toEqual(["a", null]);
    expect(() => ColumnPreviewSchema.parse({ ...base, extra: 1 })).toThrow();
    const { edited_index: _omit, ...without } = base;
    void _omit;
    expect(() => ColumnPreviewSchema.parse(without)).toThrow();
  });
});
