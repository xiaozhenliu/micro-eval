/** Self-tests proving the parity normaliser catches the drift classes it claims to. */
import { describe, it, expect } from "vitest";
import { z } from "zod";
import { diffShapes, shapeOf, zodShape } from "./json-schema-parity";

const drift = (py: Record<string, unknown>, zd: z.ZodType) => diffShapes(shapeOf(py), zodShape(zd)).map((d) => d.path);

describe("json-schema-parity normaliser", () => {
  it("accepts equal shapes regardless of union order", () => {
    const py = { type: "object", properties: { a: { anyOf: [{ type: "string" }, { type: "integer" }] } }, required: ["a"] };
    expect(drift(py, z.object({ a: z.union([z.number().int(), z.string()]) }))).toEqual([]);
  });

  it("detects required-ness, nullability and type changes", () => {
    const py = { type: "object", properties: { a: { type: "string" } }, required: ["a"] };
    expect(drift(py, z.object({ a: z.string().optional() }))).toEqual(["a"]);
    expect(drift(py, z.object({ a: z.string().nullable() }))).toEqual(["a"]);
    expect(drift(py, z.object({ a: z.boolean() }))).toEqual(["a"]);
  });

  it("does not let enum values collide across types or separators", () => {
    const py = { type: "object", properties: { m: { type: "string", enum: ["file", "stdin"] } }, required: ["m"] };
    expect(drift(py, z.object({ m: z.enum(["file|stdin"]) }))).toEqual(["m"]);
    const num = { type: "object", properties: { m: { enum: [1] } }, required: ["m"] };
    expect(drift(num, z.object({ m: z.literal("1") }))).toEqual(["m"]);
  });

  it("merges literal unions into one enum but still compares the values", () => {
    const py = { type: "object", properties: { r: { enum: [1, 3] } }, required: ["r"] };
    expect(drift(py, z.object({ r: z.union([z.literal(1), z.literal(3)]) }))).toEqual([]);
    expect(drift(py, z.object({ r: z.union([z.literal(1), z.literal(2)]) }))).toEqual(["r"]);
    expect(drift(py, z.object({ r: z.literal(1) }))).toEqual(["r"]);
  });

  it("keeps every structured union branch visible", () => {
    const py = {
      type: "object",
      properties: { c: { type: "array", items: { type: "string" } } },
      required: ["c"],
    };
    expect(drift(py, z.object({ c: z.union([z.array(z.boolean()), z.array(z.string())]) }))).not.toEqual([]);
    const ws = {
      type: "object",
      properties: { w: { anyOf: [{ type: "object", properties: { p: { type: "string" } }, required: ["p"] }, { type: "string" }] } },
      required: ["w"],
    };
    const widened = z.object({ w: z.union([z.object({ p: z.string() }), z.object({ p: z.number() }), z.string()]) });
    expect(drift(ws, widened)).not.toEqual([]);
  });

  it("refuses forms it cannot compare faithfully", () => {
    expect(() => shapeOf({ type: "object", properties: { a: { $ref: "#/$defs/E", enum: ["x"] } }, $defs: { E: { enum: ["x", "y"] } } })).toThrow(/siblings/);
    expect(() => shapeOf({ type: "object", properties: { a: { allOf: [{ type: "string" }, { type: "number" }] } } })).toThrow(/allOf/);
    expect(() => shapeOf({ type: "object", properties: { a: { oneOf: [{ type: "integer" }, { type: "number" }] } } })).toThrow(/oneOf/);
    expect(() => shapeOf({ type: "object", properties: { a: { not: { type: "string" } } } })).toThrow(/unsupported/);
  });
});
