/**
 * Pydantic <-> zod JSON Schema parity (GRO-289, step 1).
 *
 * The Pydantic side is the committed snapshot
 * tests/contract/golden/json-schema/pydantic-models.json, written from
 * `model_json_schema()` by scripts/generate-golden.py (CI `golden-sync`
 * fails when it is stale). The zod side is `z.toJSONSchema(..., io: "input")`
 * of the hand-written mirrors in ../schema.ts and ../project-schema.ts.
 *
 * Compared: property names, required-on-input, enum values, JSON types
 * (incl. nullability), nested objects/arrays/records, extra-key policy.
 * Not compared: min/max/regex/format constraints (covered by validator tests
 * and golden fixtures) and the preprocess legacy-migration shims.
 *
 * Every remaining difference must be listed in ALLOWED_DIFFERENCES with a
 * reason. Stale entries fail too, so the list cannot rot.
 */

import { describe, it, expect } from "vitest";
import fs from "node:fs";
import path from "node:path";
import * as schema from "../schema";
import * as projectSchema from "../project-schema";
import * as pairwise from "../pairwise";
import * as quickCompare from "../quick-compare";
import * as subjectSchema from "../subject-schema";
import * as harnessSchema from "../harness-schema";
import { ABSENT, diffShapes, enumKind, shapeOf, zodShape } from "./json-schema-parity";

const SNAPSHOT = path.resolve(
  __dirname,
  "../../../../tests/contract/golden/json-schema/pydantic-models.json",
);
const pydantic = JSON.parse(fs.readFileSync(SNAPSHOT, "utf-8")) as Record<string, Record<string, unknown>>;

// Root pairs. Nested schemas (CellResult, DecisionReport, SameStartSnapshot,
// AgentSpec, WorkspaceSpec, ...) are compared through their parents so each
// difference is reported exactly once.
const PAIRS: Array<{ model: string; zodName: string; zod: Parameters<typeof zodShape>[0] }> = [
  { model: "RunRecord", zodName: "schema.ts RunSchema", zod: schema.RunSchema },
  { model: "JobDTO", zodName: "schema.ts JobSchema", zod: schema.JobSchema },
  { model: "WorkspaceMeta", zodName: "schema.ts WorkspaceMetaSchema", zod: schema.WorkspaceMetaSchema },
  { model: "ConfigurationSpec", zodName: "project-schema.ts ConfigurationInputSchema", zod: projectSchema.ConfigurationInputSchema },
  { model: "TaskSpec", zodName: "project-schema.ts TaskInputSchema", zod: projectSchema.TaskInputSchema },
  // GRO-1250: dict-built payloads (Python shape: micro_eval.models.dto_shapes).
  { model: "ProjectDraft", zodName: "project-schema.ts ProjectDraftSchema", zod: projectSchema.ProjectDraftSchema },
  { model: "RawConfig", zodName: "project-schema.ts RawConfigSchema", zod: projectSchema.RawConfigSchema },
  { model: "SetRawResult", zodName: "project-schema.ts SetRawResultSchema", zod: projectSchema.SetRawResultSchema },
  { model: "QuickCompareResponse", zodName: "quick-compare.ts QuickCompareResultSchema", zod: quickCompare.QuickCompareResultSchema },
  { model: "QuickCompareLimits", zodName: "quick-compare.ts QuickCompareLimitsSchema", zod: quickCompare.QuickCompareLimitsSchema },
  // GRO-1250: remaining mirrors that already have a Pydantic model.
  { model: "QuickCompareRequest", zodName: "quick-compare.ts QuickCompareRequestSchema", zod: quickCompare.QuickCompareRequestSchema },
  { model: "SubjectListing", zodName: "subject-schema.ts SubjectListingSchema", zod: subjectSchema.SubjectListingSchema },
  { model: "HarnessCatalog", zodName: "harness-schema.ts HarnessCatalogSchema", zod: harnessSchema.HarnessCatalogSchema },
  { model: "BlindPairwiseView", zodName: "pairwise.ts BlindPairwiseViewSchema", zod: pairwise.BlindPairwiseViewSchema },
  { model: "PairwiseVoteRequest", zodName: "pairwise.ts PairwiseVoteRequestSchema", zod: pairwise.PairwiseVoteRequestSchema },
  { model: "PairwiseVoteResponse", zodName: "pairwise.ts PairwiseVoteResponseSchema", zod: pairwise.PairwiseVoteResponseSchema },
];

interface AllowedDifference {
  model: string;
  /** Exact path, or a prefix covering the whole subtree (must set `zod`). */
  path: string | { prefix: string };
  /** Exact expected descriptor per side; the entry stops matching if either side changes. */
  python?: string;
  zod?: string;
  reason: string;
}

const WRITE_SCHEMA_VERSION =
  "Write-path input schema: schema_version is stamped by the Python model default and must not be sent by the form/API client.";
const READER_STRICT =
  "Reader strictness: Python keeps a default only for lenient loading of legacy JSON; every Python writer emits the field, so the UI treats absence as a corrupt file.";
const PASS_FAIL_NARROWING =
  "Python pass_fail is a free str; the engine only emits pass/fail, and the UI narrows it to that enum.";
const INT_AS_NUMBER =
  "Python field is an int; zod uses z.number() and so also accepts fractions. Harmless because Python is the only writer; tightening to .int() would also add a +/-2^53 range limit.";
const READER_LENIENT =
  "Reader leniency: the Python producer builds this payload as a dict and always emits the field; the zod default only lets the UI tolerate an older CLI binary that omits it.";
const RESPONSE_DEFAULT_STRICT =
  "Response-only model: Python gives the field a default but its serializer always emits it; the UI treats absence as a corrupt payload (the blind view is parsed strictly).";
const VERSION_GATE =
  "Python keeps schema_version a free string with a default so the producer can bump it; the zod literal is the reader's version gate and rejects any other major.";
const UNKNOWN_KEYS_VALIDATOR =
  "Python rejects unknown keys in a model_validator(mode=before) that never echoes the key; the JSON Schema cannot express it, and zod's strict object has the same effect.";
const STR_ENUM = (values: string[]): string => enumKind(values);

/** Python required (dict-built payload) vs zod default, same type on both sides. */
function readerLenient(model: string, path: string, kind: string): AllowedDifference {
  return { model, path, python: `${kind} req`, zod: `${kind} opt`, reason: READER_LENIENT };
}

/** Python optional-with-default vs zod required in a response-only model. */
function responseStrict(model: string, path: string, kind: string): AllowedDifference {
  return { model, path, python: `${kind} opt`, zod: `${kind} req`, reason: RESPONSE_DEFAULT_STRICT };
}

/** Python optional-with-default vs zod required, same type on both sides. */
function readerStrict(model: string, path: string, kind: string): AllowedDifference {
  return { model, path, python: `${kind} opt`, zod: `${kind} req`, reason: READER_STRICT };
}

const RUN_STATUS = STR_ENUM(["cancelled", "completed", "failed", "partial", "planned", "running"]);
const VERDICT = STR_ENUM(["improved", "inconclusive", "mixed", "needs_human_review", "not_comparable", "regressed"]);
const GATE_STATUS = STR_ENUM(["fail", "pass", "warn"]);
const PASS_FAIL_PY = "null|string opt";
const PASS_FAIL_ZOD = `${enumKind(["fail", "pass"])}|null opt`;

const ALLOWED_DIFFERENCES: AllowedDifference[] = [
  // --- Reader strictness (Python optional-with-default, zod required) ---
  readerStrict("RunRecord", "same_start_snapshot.config_hash", "string"),
  readerStrict("RunRecord", "same_start_snapshot.python_version", "string"),
  readerStrict("RunRecord", "same_start_snapshot.timestamp", "string"),
  readerStrict("RunRecord", "same_start_snapshot.workspace_type", "string"),
  readerStrict("RunRecord", "replay_canonical.config_hash", "string"),
  readerStrict("RunRecord", "replay_canonical.digest", "string"),
  readerStrict("RunRecord", "replay_canonical.tool_version", "string"),
  readerStrict("RunRecord", "results[].cell_snapshot.timestamp", "string"),
  readerStrict("RunRecord", "results[].cell_snapshot.workspace_path", "string"),
  readerStrict("RunRecord", "results[].snapshot_gate_result.status", GATE_STATUS),
  readerStrict("RunRecord", "evaluations[].evaluator", "string"),
  readerStrict("RunRecord", "decision.verdict", VERDICT),
  readerStrict("RunRecord", "status", RUN_STATUS),

  // --- Derived invocation (GRO-1297) ---
  // A component column does not author agent.command: Python derives it from
  // the harness, so the form omits it and zod must accept the absence. Python
  // still requires the field on the stored spec.
  {
    model: "ConfigurationSpec",
    path: "agent.command",
    python: "array req",
    zod: "array opt",
    reason: "A component column omits agent.command (Python derives it from the harness); the form input schema must accept the absence while the stored spec always carries it.",
  },

  // --- Redacted limit placeholder (GRO-1298) ---
  // A limit equal to a declared secret is shown as a placeholder string and
  // sent back as one to mean "keep the stored number"; Python restores it
  // before validating, so the model itself stays numeric.
  {
    model: "ConfigurationSpec",
    path: "environment.resource_limits.memory_mb",
    python: "integer|null opt",
    zod: "integer|null|string opt",
    reason: "Accepts the [REDACTED:NAME] placeholder of a limit that equals a declared secret; the editor restores the stored number before validation.",
  },
  {
    model: "ConfigurationSpec",
    path: "environment.resource_limits.cpu_cores",
    python: "null|number opt",
    zod: "null|number|string opt",
    reason: "Accepts the [REDACTED:NAME] placeholder of a limit that equals a declared secret; the editor restores the stored number before validation.",
  },

  // --- Unknown-key rejection (GRO-1292) ---
  // Python rejects unknown keys in a before-validator (with a message that
  // never echoes the key), so the JSON Schema still says "ignore"; zod is
  // strict and gives the same observable behaviour.
  { model: "ConfigurationSpec", path: "environment#extras", python: "ignore", zod: "forbid", reason: UNKNOWN_KEYS_VALIDATOR },
  { model: "ConfigurationSpec", path: "environment.resource_limits#extras", python: "ignore", zod: "forbid", reason: UNKNOWN_KEYS_VALIDATOR },
  // GRO-1296: the mount rules of a custom column use the same validator.
  { model: "ConfigurationSpec", path: "mount#extras", python: "ignore", zod: "forbid", reason: UNKNOWN_KEYS_VALIDATOR },
  { model: "ConfigurationSpec", path: "mount.skill#extras", python: "ignore", zod: "forbid", reason: UNKNOWN_KEYS_VALIDATOR },
  { model: "ConfigurationSpec", path: "mount.instructions#extras", python: "ignore", zod: "forbid", reason: UNKNOWN_KEYS_VALIDATOR },

  // --- Python int vs zod number ---
  { model: "RunRecord", path: "artifacts[].size_bytes", python: "integer req", zod: "number req", reason: INT_AS_NUMBER },
  { model: "RunRecord", path: "replay_canonical.max_concurrency", python: "integer opt", zod: "number req", reason: `${INT_AS_NUMBER} (Also reader strictness: Python has a default.)` },

  // --- Intentional zod narrowing / looseness ---
  { model: "RunRecord", path: "results[].pass_fail", python: PASS_FAIL_PY, zod: PASS_FAIL_ZOD, reason: PASS_FAIL_NARROWING },
  { model: "RunRecord", path: "evaluations[].pass_fail", python: PASS_FAIL_PY, zod: PASS_FAIL_ZOD, reason: PASS_FAIL_NARROWING },
  {
    model: "RunRecord",
    path: "evaluation_contract",
    python: "null|object opt",
    zod: "null|record opt",
    reason:
      "UI deliberately treats the evaluation contract as an opaque record (z.record(unknown)); Python types it as EvaluationContract. Its fields are not parsed through RunSchema.",
  },
  {
    model: "RunRecord",
    path: "evaluation_contract{}",
    python: ABSENT,
    zod: "any req",
    reason: "Value side of the opaque z.record(unknown) described on evaluation_contract.",
  },
  {
    model: "RunRecord",
    path: { prefix: "evaluation_contract" },
    zod: ABSENT,
    reason: "Typed EvaluationContract members that the opaque z.record(unknown) does not declare (see evaluation_contract).",
  },
  {
    model: "WorkspaceMeta",
    path: { prefix: "git_pin" },
    zod: ABSENT,
    reason: "Python-only reserved field; nothing in the UI reads or displays it (zod strips it on parse).",
  },
  {
    model: "TaskSpec",
    path: "revision_id",
    python: "string opt",
    zod: ABSENT,
    reason: "Derived server-side by hashing the task file on load (loader.py); must never be sent by the client.",
  },
  {
    model: "TaskSpec",
    path: { prefix: "expectations[].argv" },
    zod: ABSENT,
    reason: "Legacy alias normalised into `command` by ExpectationSpec.validate_expectation; ExpectationInputSchema is .loose() so it passes through untouched.",
  },
  {
    model: "TaskSpec",
    path: { prefix: "expectations[].target" },
    zod: ABSENT,
    reason: "Legacy alias for `stream` normalised by ExpectationSpec.validate_expectation; carried through by .loose().",
  },

  // --- schema_version omitted from write-path inputs ---
  ...["schema_version", "agent.schema_version", "subject.schema_version"].map(
    (p): AllowedDifference => ({ model: "ConfigurationSpec", path: p, python: "string opt", zod: ABSENT, reason: WRITE_SCHEMA_VERSION }),
  ),
  ...["schema_version", "workspace.schema_version", "rubric.schema_version", "expectations[].schema_version"].map(
    (p): AllowedDifference => ({ model: "TaskSpec", path: p, python: "string opt", zod: ABSENT, reason: WRITE_SCHEMA_VERSION }),
  ),

  // --- GRO-1250: dict-built payloads (shape: micro_eval.models.dto_shapes) ---
  ...([
    ["configuration_errors", "array"],
    ["configurations", "array"],
    ["configurations[].agent.env", "record"],
    ["configurations[].agent.required_secrets", "array"],
    ["configurations[].environment", "null|object"],
    ["configurations[].environment.isolation_level", enumKind(["logical", "os_policy", "container", "vm"]) + "|null"],
    ["configurations[].environment.network_policy", enumKind(["full", "allowlist", "none"]) + "|null"],
    ["configurations[].environment.resource_limits", "null|object"],
    ["configurations[].environment.resource_limits.cpu_cores", "null|number|string"],
    ["configurations[].environment.resource_limits.memory_mb", "integer|null|string"],
    ["configurations[].environment.trust_level", enumKind(["trusted", "semi_trusted", "untrusted", "adversarial"]) + "|null"],
    ["configurations[].harness", "null|string"],
    ["configurations[].model", "null|string"],
    ["configurations[].mount", "null|object"],
    ["configurations[].mount.instructions", "null|object"],
    ["configurations[].mount.prompt", "null|record"],
    ["configurations[].mount.skill", "null|object"],
    ["configurations[].params", "record"],
    ["configurations[].parameters", "record"],
    ["configurations[].repetitions", "integer"],
    ["configurations[].role", "null|string"],
    ["configurations[].skills_profile", "record"],
    ["configurations[].subject", "null|object"],
    ["configurations[].subject.root", "string"],
    ["configurations[].subject.version", "null|string"],
    ["defaults", "object"],
    ["defaults.environment", "null|object"],
    ["defaults.environment.isolation_level", enumKind(["logical", "os_policy", "container", "vm"]) + "|null"],
    ["defaults.environment.network_policy", enumKind(["full", "allowlist", "none"]) + "|null"],
    ["defaults.environment.resource_limits", "null|object"],
    ["defaults.environment.resource_limits.cpu_cores", "null|number|string"],
    ["defaults.environment.resource_limits.memory_mb", "integer|null|string"],
    ["defaults.environment.trust_level", enumKind(["trusted", "semi_trusted", "untrusted", "adversarial"]) + "|null"],
    ["description", "string"],
    ["tasks", "array"],
    ["tasks[].task.business_impact_tier", "integer"],
    ["tasks[].task.description", "string"],
    ["tasks[].task.expectations", "array"],
    ["tasks[].task.expected_output", "null|string"],
    ["tasks[].task.rubric", "null|record|string"],
    ["tasks[].task.tags", "array"],
    ["tasks[].task.workspace", "record"],
    ["warnings", "array"],
  ] as const).map(([p, kind]) => readerLenient("ProjectDraft", p, kind)),
  ...["configurations", "workspace_name", "plan_digest", "isolation_level"].map(
    (p): AllowedDifference => ({
      model: "QuickCompareResponse",
      path: { prefix: p },
      zod: ABSENT,
      reason: "QuickCompareResultSchema lists only the fields the browser may see (workspace_id, job_id, status, position); the CLI response also carries workspace name, plan digest, column roles/subject ids and tier echoes that the route never forwards.",
    }),
  ),

  // --- GRO-1250: pairwise / subject listing (response-only models) ---
  ...(["SubjectListing", "BlindPairwiseView", "PairwiseVoteResponse"] as const).map(
    (model): AllowedDifference => ({
      model,
      path: "schema_version",
      python: "string opt",
      zod: enumKind(["1.0"]) + " req",
      reason: VERSION_GATE,
    }),
  ),
  responseStrict("BlindPairwiseView", "pairs", "array"),
  responseStrict("BlindPairwiseView", "pairs[].blocked", "boolean"),
  responseStrict("BlindPairwiseView", "pairs[].my_vote", enumKind(["left", "right", "same"]) + "|null"),
  responseStrict("BlindPairwiseView", "pairs[].left.cost", "null|object"),
  responseStrict("BlindPairwiseView", "pairs[].right.cost", "null|object"),
  responseStrict("BlindPairwiseView", "reveal", "null|object"),
  responseStrict("BlindPairwiseView", "reveal.pairs", "array"),
  responseStrict("BlindPairwiseView", "reveal.pairs[].left.role", "null|string"),
  responseStrict("BlindPairwiseView", "reveal.pairs[].right.role", "null|string"),
  {
    model: "PairwiseVoteRequest",
    path: "evaluator",
    python: "string req",
    zod: ABSENT,
    reason: "The browser must not send an evaluator: the Next route takes the member from the trusted header and passes it to the CLI, so the route adds it to the CLI stdin, so only the Python model carries it; the zod schema is .strict() and rejects a client-sent one.",
  },
];

export function isAllowed(
  allowed: AllowedDifference,
  model: string,
  drift: { path: string; python: string; zod: string },
): boolean {
  if (allowed.model !== model) return false;
  const p = drift.path;
  const covered =
    typeof allowed.path === "string"
      ? p === allowed.path
      : p === allowed.path.prefix ||
        (p.startsWith(allowed.path.prefix) && /^[.[{#<]/.test(p.slice(allowed.path.prefix.length)));
  if (!covered) return false;
  if (allowed.python !== undefined && drift.python !== allowed.python) return false;
  if (allowed.zod !== undefined && drift.zod !== allowed.zod) return false;
  // A subtree entry without an explicit side would accept anything below it.
  if (typeof allowed.path !== "string" && allowed.python === undefined && allowed.zod === undefined) return false;
  return true;
}

const matches = isAllowed;

describe("Pydantic <-> zod JSON Schema parity", () => {
  it("snapshot contains every compared Pydantic model", () => {
    for (const pair of PAIRS) {
      expect(pydantic[pair.model], `${pair.model} missing from pydantic-models.json; run scripts/generate-golden.py`).toBeDefined();
    }
  });

  it("zod exports a non-trivial shape for every pair", () => {
    for (const pair of PAIRS) {
      expect(zodShape(pair.zod).size, pair.zodName).toBeGreaterThanOrEqual(3);
    }
  });

  for (const pair of PAIRS) {
    it(`${pair.model} <-> ${pair.zodName} has no unlisted drift`, () => {
      const drifts = diffShapes(shapeOf(pydantic[pair.model]), zodShape(pair.zod));
      const unlisted = drifts.filter(
        (drift) => !ALLOWED_DIFFERENCES.some((allowed) => matches(allowed, pair.model, drift)),
      );
      expect(
        unlisted.map((d) => `${d.path}: pydantic=${d.python} zod=${d.zod}`),
        `Unlisted Pydantic<->zod drift for ${pair.model}. Fix the zod schema (or the model and ` +
          "re-run scripts/generate-golden.py), or add an ALLOWED_DIFFERENCES entry with a reason.",
      ).toEqual([]);
    });
  }

  it("allow-list entries are strict about both sides", () => {
    const entry: AllowedDifference = { model: "M", path: "a", python: "string opt", zod: "string req", reason: "x" };
    expect(isAllowed(entry, "M", { path: "a", python: "string opt", zod: "string req" })).toBe(true);
    // Same path but the type changed on either side: no longer allowed.
    expect(isAllowed(entry, "M", { path: "a", python: "string opt", zod: "boolean req" })).toBe(false);
    expect(isAllowed(entry, "M", { path: "a", python: "integer opt", zod: "string req" })).toBe(false);
    expect(isAllowed(entry, "M", { path: "b", python: "string opt", zod: "string req" })).toBe(false);
    const subtree: AllowedDifference = { model: "M", path: { prefix: "a" }, zod: ABSENT, reason: "x" };
    expect(isAllowed(subtree, "M", { path: "a.b", python: "string req", zod: ABSENT })).toBe(true);
    expect(isAllowed(subtree, "M", { path: "a.b", python: "string req", zod: "string req" })).toBe(false);
    expect(isAllowed(subtree, "M", { path: "ab", python: "string req", zod: ABSENT })).toBe(false);
    expect(isAllowed({ model: "M", path: { prefix: "a" }, reason: "x" }, "M", { path: "a.b", python: "x", zod: "y" })).toBe(false);
  });

  it("allow-list has no stale entries", () => {
    const stale = ALLOWED_DIFFERENCES.filter((allowed) => {
      const pair = PAIRS.find((candidate) => candidate.model === allowed.model);
      if (!pair) return true;
      const drifts = diffShapes(shapeOf(pydantic[pair.model]), zodShape(pair.zod));
      return !drifts.some((drift) => matches(allowed, pair.model, drift));
    });
    expect(stale.map((entry) => `${entry.model}:${JSON.stringify(entry.path)}`)).toEqual([]);
    for (const entry of ALLOWED_DIFFERENCES) expect(entry.reason.length).toBeGreaterThan(20);
  });
});
