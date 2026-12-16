/**
 * Helpers for the Pydantic <-> zod JSON Schema parity check (GRO-289).
 *
 * Both sides are reduced to the same flat "shape map": one entry per
 * property path, whose value lists the accepted JSON types, enum values and
 * whether the property is required on input. Constraints (min/max, regex,
 * format) are intentionally NOT compared; they are covered by the golden
 * fixtures and the dedicated validator tests. JSON Schema forms this
 * normaliser cannot compare faithfully make it throw instead of guessing.
 */

import { z } from "zod";

type JsonSchema = Record<string, unknown>;

/** path -> descriptor, e.g. "agent.command[]" -> "string req". */
export type ShapeMap = Map<string, string>;

const MAX_DEPTH = 12;

// Keywords that never change which values are accepted.
const ANNOTATION_KEYS = new Set([
  "$ref", "default", "description", "title", "$comment", "examples",
  "deprecated", "readOnly", "writeOnly", "$schema", "$id",
]);
const UNSUPPORTED_KEYS = [
  "not", "if", "then", "else", "patternProperties", "prefixItems", "contains",
  "dependentSchemas", "$dynamicRef", "unevaluatedProperties",
];

function asSchema(value: unknown): JsonSchema {
  // `false` is "no extra keys": an empty strict object (GRO-1296 mount.prompt)
  // has no value schema, which reads the same as an unconstrained one here.
  if (value === true || value === false || value === undefined) return {};
  return value as JsonSchema;
}

function assertSupported(node: JsonSchema): void {
  for (const key of UNSUPPORTED_KEYS) {
    if (key in node) throw new Error(`unsupported JSON Schema keyword "${key}"; extend json-schema-parity.ts`);
  }
}

/** Follow a local `$ref` ("#/$defs/Name" or "#/definitions/Name"). */
function resolveRef(node: JsonSchema, root: JsonSchema): JsonSchema {
  let current = node;
  for (let i = 0; i < MAX_DEPTH && typeof current.$ref === "string"; i += 1) {
    const extra = Object.keys(current).filter((key) => !ANNOTATION_KEYS.has(key));
    if (extra.length > 0) {
      throw new Error(`unsupported $ref siblings [${extra.join(", ")}]; extend json-schema-parity.ts`);
    }
    const ref = current.$ref;
    const match = /^#\/(\$defs|definitions)\/(.+)$/.exec(ref);
    if (!match) throw new Error(`unsupported $ref: ${ref}`);
    const defs = (root[match[1]] ?? {}) as Record<string, JsonSchema>;
    const target = defs[match[2]];
    if (!target) throw new Error(`unresolved $ref: ${ref}`);
    current = target;
  }
  return current;
}

/** Canonical enum encoding: keeps JSON types, no separator ambiguity. */
export function enumKind(values: unknown[]): string {
  return `enum${JSON.stringify(values.map((value) => JSON.stringify(value)).sort())}`;
}

interface Alternative {
  kind: string;
  schema: JsonSchema;
  /** Set for enum/const alternatives so sibling enums can be merged. */
  enumValues?: unknown[];
}

/** Flatten anyOf/oneOf/type-arrays/enums into primitive alternatives. */
function alternatives(rawNode: JsonSchema, root: JsonSchema): Alternative[] {
  const node = resolveRef(rawNode, root);
  assertSupported(node);
  const combinators = ["anyOf", "oneOf", "allOf"].filter((key) => Array.isArray(node[key]));
  if (combinators.length > 0) {
    const structural = Object.keys(node).filter((key) => !ANNOTATION_KEYS.has(key) && !combinators.includes(key));
    if (combinators.length > 1 || structural.length > 0) {
      throw new Error(`unsupported combinator mix [${[...combinators, ...structural].join(", ")}]; extend json-schema-parity.ts`);
    }
    const members = node[combinators[0]] as JsonSchema[];
    // A single-member allOf is only a wrapper (Pydantic default + $ref); a real
    // intersection cannot be flattened into a union.
    // oneOf is exclusive (overlapping branches reject) and allOf is an
    // intersection; neither can be flattened into an anyOf-style union.
    if (combinators[0] !== "anyOf" && members.length !== 1) {
      throw new Error(`unsupported ${combinators[0]} with several members; extend json-schema-parity.ts`);
    }
    return members.flatMap((member) => alternatives(member, root));
  }
  if (Array.isArray(node.enum)) return [{ kind: enumKind(node.enum), schema: node, enumValues: node.enum }];
  if ("const" in node) return [{ kind: enumKind([node.const]), schema: node, enumValues: [node.const] }];
  if (Array.isArray(node.type)) {
    return (node.type as string[]).flatMap((type) => alternatives({ ...node, type }, root));
  }
  switch (node.type) {
    case "object": {
      const hasProps = node.properties && Object.keys(node.properties as object).length > 0;
      return [{ kind: hasProps ? "object" : "record", schema: node }];
    }
    case "array":
      return [{ kind: "array", schema: node }];
    case "string":
    case "integer":
    case "number":
    case "boolean":
    case "null":
      return [{ kind: node.type, schema: node }];
    default:
      return [{ kind: "any", schema: node }];
  }
}

function extrasKind(schema: JsonSchema): string {
  const extra = schema.additionalProperties;
  if (extra === undefined) return "ignore";
  if (extra === false) return "forbid";
  if (extra === true) return "allow";
  return Object.keys(extra as object).length === 0 ? "allow" : "typed";
}

const byKey = (x: string, y: string): number => (x < y ? -1 : x > y ? 1 : 0);

function visit(
  rawNode: JsonSchema,
  path: string,
  required: boolean,
  root: JsonSchema,
  out: ShapeMap,
  depth: number,
): void {
  if (depth > MAX_DEPTH) throw new Error(`schema nesting deeper than ${MAX_DEPTH} at ${path}`);
  const alts = alternatives(rawNode, root);
  // `z.union([z.literal(1), z.literal(3)])` and Pydantic `Literal[1, 3]` accept
  // the same values: several enum/const alternatives collapse into one enum.
  const enumAlts = alts.filter((alt) => alt.enumValues !== undefined);
  const kinds = alts.filter((alt) => alt.enumValues === undefined).map((alt) => alt.kind);
  if (enumAlts.length > 0) kinds.push(enumKind(enumAlts.flatMap((alt) => alt.enumValues as unknown[])));
  const kindSet = new Set(kinds);
  // JSON Schema "integer" is a subset of "number": Python `int | float` and
  // zod `z.number()` describe the same accepted values.
  if (kindSet.has("number")) kindSet.delete("integer");
  out.set(path, `${[...kindSet].sort().join("|")} ${required ? "req" : "opt"}`);

  // Each structured union branch is rendered on its own so one branch cannot
  // mask another; branches are ordered by their rendered content, which makes
  // the result independent of declaration order on either side.
  const branches: Array<{ signature: string; shape: ShapeMap }> = [];
  for (const alt of alts) {
    if (alt.kind !== "object" && alt.kind !== "record" && alt.kind !== "array") continue;
    const shape: ShapeMap = new Map();
    if (alt.kind === "object") {
      shape.set("#extras", extrasKind(alt.schema));
      const props = (alt.schema.properties ?? {}) as Record<string, JsonSchema>;
      const requiredList = new Set((alt.schema.required ?? []) as string[]);
      for (const [name, child] of Object.entries(props)) {
        visit(child, `.${name}`, requiredList.has(name), root, shape, depth + 1);
      }
    } else if (alt.kind === "record") {
      visit(asSchema(alt.schema.additionalProperties), "{}", true, root, shape, depth + 1);
    } else {
      visit(asSchema(alt.schema.items), "[]", true, root, shape, depth + 1);
    }
    const signature = `${alt.kind}:${JSON.stringify([...shape].sort(([x], [y]) => byKey(x, y)))}`;
    branches.push({ signature, shape });
  }
  branches.sort((x, y) => byKey(x.signature, y.signature));
  const unique = branches.filter((branch, i) => i === 0 || branch.signature !== branches[i - 1].signature);
  unique.forEach((branch, i) => {
    const prefix = unique.length > 1 ? `${path}<${i}>` : path;
    for (const [key, value] of branch.shape) out.set(`${prefix}${key}`, value);
  });
}

export function shapeOf(schema: JsonSchema): ShapeMap {
  const raw: ShapeMap = new Map();
  visit(schema, "", true, schema, raw, 0);
  // Present top-level properties without the leading dot ("agent.command").
  return new Map([...raw].map(([key, value]) => [key.startsWith(".") ? key.slice(1) : key, value]));
}

/**
 * zod -> JSON Schema (input side, i.e. what a caller may send). Preprocess
 * pipes (legacy-format migrations) are unwrapped to the schema they feed.
 */
export function zodShape(schema: z.ZodType): ShapeMap {
  const override = (ctx: { zodSchema: unknown; jsonSchema: JsonSchema }): void => {
    const def = (ctx.zodSchema as { _zod: { def: { type: string; in: { _zod: { def: { type: string } } }; out: z.ZodType } } })._zod.def;
    if (def.type === "pipe" && def.in._zod.def.type === "transform") {
      const inner = z.toJSONSchema(def.out, { io: "input", override } as never) as JsonSchema;
      delete inner.$schema;
      for (const key of Object.keys(ctx.jsonSchema)) delete ctx.jsonSchema[key];
      Object.assign(ctx.jsonSchema, inner);
    }
  };
  return shapeOf(z.toJSONSchema(schema, { io: "input", override } as never) as JsonSchema);
}

export interface Drift {
  path: string;
  python: string;
  zod: string;
}

export const ABSENT = "<absent>";

export function diffShapes(python: ShapeMap, zodMap: ShapeMap): Drift[] {
  const paths = [...new Set([...python.keys(), ...zodMap.keys()])].sort();
  const drifts: Drift[] = [];
  for (const path of paths) {
    const py = python.get(path) ?? ABSENT;
    const zd = zodMap.get(path) ?? ABSENT;
    if (py !== zd) drifts.push({ path, python: py, zod: zd });
  }
  return drifts;
}
