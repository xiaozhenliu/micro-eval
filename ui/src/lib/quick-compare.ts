/**
 * Quick compare schemas and pure state rules (GRO-1064). Mirrors the Python
 * request model in src/micro_eval/server/quick_compare.py: strict schemas,
 * the same UTF-8 prompt byte cap, and the shared English message constants
 * (R16). No I/O, no React — fully unit-testable and shared between the API
 * route and the QuickCompareForm component.
 */
import { z } from "zod";
import { codePointLength, type SubjectListing } from "./subject-schema";

export const QUICK_PROMPT_MAX_BYTES = 64 * 1024;

/** Shared with the Python side (BOTH_NONE_MESSAGE); shown under the play button. */
export const BOTH_NONE_MESSAGE =
  'A and B are both "none" with the same tool tier: pick a skill for at least one side, ' +
  "or choose a different tool tier on one side. With nothing mounted and the same tools " +
  "the two columns would be identical and there is nothing to compare.";

/** R9: `project` is never listed and quick compare refuses its ids. */
export const PROJECT_ROOT_MESSAGE =
  'subjects under "project" cannot be used in quick compare; pick one from a user-level root';

/** R14: A/A comparison is allowed with a variance-only caveat. */
export const SAME_SUBJECT_MESSAGE =
  "Both sides are the same: this only shows run-to-run variation.";

/** Mirrors TWO_DIMENSIONS_MESSAGE in the Python request validator. */
export const TWO_DIMENSIONS_MESSAGE =
  "A and B differ in both the skill and the tool tier: change only one of " +
  "them, otherwise the difference cannot be attributed to the skill or to " +
  "the permissions.";

/** Mirrors CONFIRM_TOOLS_MESSAGE in the Python request validator. */
export const CONFIRM_TOOLS_MESSAGE =
  "tool tiers above edit must be confirmed: confirm_tools is required " +
  "after reading the warning for the selected tier";

/** Shown when a refreshed listing no longer contains a selected id. */
export const SUBJECT_LIST_CHANGED_MESSAGE = "subject list changed";

/** Verbatim mirrors of the Python model's prompt messages (review finding 8). */
export const PROMPT_BLANK_MESSAGE = "prompt must not be blank";
export const PROMPT_TOO_LONG_MESSAGE = `prompt too long (max ${QUICK_PROMPT_MAX_BYTES} UTF-8 bytes)`;

const utf8Bytes = (value: string): number => new TextEncoder().encode(value).length;

export function promptIssue(prompt: string): string | null {
  if (prompt.trim().length === 0) return PROMPT_BLANK_MESSAGE;
  if (utf8Bytes(prompt) > QUICK_PROMPT_MAX_BYTES) {
    return PROMPT_TOO_LONG_MESSAGE;
  }
  return null;
}

/**
 * Shape check only; the server's `lookup_subject` is the authority. The
 * alias part must never contain "/" so an absolute path smuggled into the
 * alias cannot be echoed back by the server (review finding 3); length is
 * counted in code points, matching Python and SubjectListingSchema
 * (review finding 6).
 */
export const SubjectIdSchema = z
  .string()
  .min(3)
  .refine(codePointLength(1100), "id must be at most 1100 code points")
  .refine((v) => {
    const alias = v.slice(0, v.indexOf(":"));
    return v.includes(":") && !/[\u0000-\u001f\\]/.test(v) && !alias.includes("/");
  }, "invalid subject id");

/**
 * Tool permission tiers of one column (GRO-1201 / GRO-1239), ordered from the
 * least to the most permissive. Mirrors QuickCompareTier on the Python side.
 */
export const TOOL_TIERS = ["edit", "web", "shell"] as const;
export type ToolTier = (typeof TOOL_TIERS)[number];
export const ToolTierSchema = z.enum(TOOL_TIERS);

export function tierRank(tier: ToolTier): number {
  return TOOL_TIERS.indexOf(tier);
}

export interface ToolTierInfo {
  label: string;
  /** What the tier lets the agent do (shown next to the selector). */
  summary: string;
  /** Warning shown before the member confirms; null for the default tier. */
  warning: string | null;
}

/** Plain statements of what each tier opens up and what it does not protect. */
export const TOOL_TIER_INFO: Record<ToolTier, ToolTierInfo> = {
  edit: {
    label: "edit (default)",
    summary: "The agent can read and edit files in its workspace. No web access, no commands.",
    warning: null,
  },
  web: {
    label: "web",
    summary: "Also allows web search and fetching web pages.",
    warning:
      "The agent can search the web and fetch any URL from the machine that runs the server, " +
      "including internal network addresses; fetched addresses are not filtered.",
  },
  shell: {
    label: "shell",
    summary: "Also allows web search and fetching, and running shell commands.",
    warning:
      "The agent can run commands and use the network. On macOS the commands run in a Seatbelt " +
      "sandbox that restricts writes to the cell workspace only: it does NOT stop the agent from " +
      "reading files on this machine, including credentials in your home directory, and it does " +
      "not limit network access. Linux (bubblewrap) is not verified with Claude Code.",
  },
};

/** Second warning for the shell tier when this machine has no OS sandbox. */
export const NO_SANDBOX_WARNING =
  "This machine has no usable OS sandbox. The agent would run commands with the full " +
  "permissions of the user who started the server and could read or write any file that user can.";

export const QuickCompareRequestSchema = z
  .object({
    a: SubjectIdSchema.nullable(),
    b: SubjectIdSchema.nullable(),
    prompt: z
      .string()
      .refine((v) => v.trim().length > 0, PROMPT_BLANK_MESSAGE)
      .refine((v) => utf8Bytes(v) <= QUICK_PROMPT_MAX_BYTES, PROMPT_TOO_LONG_MESSAGE),
    // Widened to 1 | 3 by GRO-1066 (resolution R13): the "Run 3 times"
    // switch sends 3; every other value stays refused so one request can
    // never enqueue an unbounded number of cells.
    repetitions: z.union([z.literal(1), z.literal(3)]).optional(),
    // Tool tiers per column and the confirmations (GRO-1239). All optional:
    // an edit/edit request carries none of them, which keeps the request and
    // the generated project identical to what existed before tiers.
    a_tools: ToolTierSchema.optional(),
    b_tools: ToolTierSchema.optional(),
    confirm_tools: z.boolean().optional(),
    confirm_unsandboxed: z.boolean().optional(),
  })
  .strict()
  .refine((v) => v.a === v.b || (v.a_tools ?? "edit") === (v.b_tools ?? "edit"), {
    message: TWO_DIMENSIONS_MESSAGE,
    path: ["b_tools"],
  })
  .refine(
    (v) => v.a !== null || v.b !== null || (v.a_tools ?? "edit") !== (v.b_tools ?? "edit"),
    { message: BOTH_NONE_MESSAGE, path: ["b"] },
  )
  .refine(
    (v) => (v.a_tools ?? "edit") === "edit" && (v.b_tools ?? "edit") === "edit" || v.confirm_tools === true,
    { message: CONFIRM_TOOLS_MESSAGE, path: ["confirm_tools"] },
  )
  .refine((v) => ![v.a, v.b].some((id) => id?.startsWith("project:")), {
    message: PROJECT_ROOT_MESSAGE,
  });

export type QuickCompareRequest = z.infer<typeof QuickCompareRequestSchema>;

/**
 * Lexical guard for the raw request body (adversarial review finding 1,
 * hardened in round 3): `JSON.parse` turns the JSON number `3.0` into the
 * plain value 3, so the float spelling is lost before zod (and the CLI
 * stdin bridge) ever sees it. Plan §3.3 requires float spellings to answer
 * 400, so the route inspects the raw text first.
 *
 * A plain regex is not enough: JSON allows escaped key spellings
 * (`"repetitio\u006es"`), which parse to `repetitions` but never match a
 * literal pattern. Instead this walks the raw text with a minimal JSON
 * tokenizer: every object-member key is unescaped and compared, and the
 * member's value token is checked for a fraction or exponent. Malformed
 * input returns false — the route's JSON.parse reports it as a 400 anyway.
 */
export function hasFloatRepetitionsLiteral(rawJson: string): boolean {
  let i = 0;
  const n = rawJson.length;
  const isWs = (c: string) => c === " " || c === "\t" || c === "\n" || c === "\r";
  const skipWs = () => {
    while (i < n && isWs(rawJson[i])) i += 1;
  };
  // Reads one JSON string token (opening quote at i) and returns the
  // UNESCAPED key text plus the index just past the closing quote.
  const readString = (): { value: string; end: number } | null => {
    if (rawJson[i] !== '"') return null;
    let j = i + 1;
    while (j < n) {
      if (rawJson[j] === "\\") {
        j += 2;
        continue;
      }
      if (rawJson[j] === '"') {
        const token = rawJson.slice(i, j + 1);
        try {
          return { value: JSON.parse(token) as string, end: j + 1 };
        } catch {
          return null;
        }
      }
      j += 1;
    }
    return null;
  };
  // A JSON number token; floats carry a fraction or an exponent.
  const isFloatNumberToken = (): boolean => {
    if (rawJson[i] === "-") i += 1;
    const start = i;
    while (i < n && rawJson[i] >= "0" && rawJson[i] <= "9") i += 1;
    if (i === start) return false; // not a number token at all
    if (rawJson[i] === ".") return true;
    if (rawJson[i] === "e" || rawJson[i] === "E") return true;
    return false;
  };

  while (i < n) {
    const c = rawJson[i];
    if (isWs(c) || c === "{" || c === "}" || c === "[" || c === "]" || c === ":" || c === ",") {
      i += 1;
      continue;
    }
    if (c === '"') {
      const str = readString();
      if (str === null) return false;
      i = str.end;
      skipWs();
      // A string followed by ':' is an object-member key: inspect its value.
      if (rawJson[i] === ":") {
        i += 1;
        skipWs();
        if (str.value === "repetitions" && isFloatNumberToken()) return true;
      }
      continue;
    }
    // Numbers, true/false/null: skip one full scalar token.
    if (c === "-" || (c >= "0" && c <= "9")) {
      i += 1;
      while (i < n && !"{}[],:\"\t\n\r ".includes(rawJson[i])) i += 1;
      continue;
    }
    i += 1;
  }
  return false;
}

/**
 * Only the fields the browser may see; the CLI stdout may carry more.
 * ``position`` also accepts 0 (codex round-3 review, finding 1): the
 * server counts it atomically with the insert, but a defensive 0 — a job
 * already picked up by the time the value is read — means "already being
 * processed", never a failed enqueue, and must not surface as a 502.
 */
export const QuickCompareResultSchema = z.object({
  workspace_id: z.string().regex(/^ws-\d{8}T\d{6}Z-[a-f0-9]{8}$/),
  job_id: z.string().regex(/^job-\d{8}T\d{6}Z-[a-f0-9]{8}$/),
  status: z.literal("queued"),
  position: z.number().int().min(0).nullable(),
});

export type QuickCompareResult = z.infer<typeof QuickCompareResultSchema>;

/**
 * Read-only server cap on the tool tier of a quick compare (GRO-1237).
 * Display only: the server re-validates every request against server.json
 * and re-checks sandbox availability at submit time.
 */
export const QuickCompareLimitsSchema = z.object({
  schema_version: z.literal("1.0"),
  max_tools: ToolTierSchema,
  // Whether this host has a usable OS sandbox (GRO-1239); a boolean only.
  sandbox_available: z.boolean(),
});

export type QuickCompareLimits = z.infer<typeof QuickCompareLimitsSchema>;

export interface QuickCompareChoices {
  a: string | null;
  b: string | null;
  prompt: string;
  /** The "Run 3 times" switch (GRO-1066, R13): omit/1 for a single run, 3 for three. */
  repetitions?: 1 | 3;
  /** Tool tier per column; omitted means edit. */
  aTools?: ToolTier;
  bTools?: ToolTier;
  /** Member ticked the warning for the selected tiers. */
  confirmTools?: boolean;
  /** Member ticked the second warning (shell without an OS sandbox). */
  confirmUnsandboxed?: boolean;
}

export type SubjectLoadState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "ready"; listing: SubjectListing };

export interface QuickCompareFormState {
  subjects: SubjectLoadState;
  a: string | null;
  b: string | null;
  prompt: string;
  submit: "idle" | "submitting" | "navigating";
  /** Tool tiers per column (GRO-1239); edit when omitted. */
  aTools?: ToolTier;
  bTools?: ToolTier;
  /** Server cap from the limits endpoint; edit until it has loaded. */
  maxTools?: ToolTier;
  /** Whether this host has an OS sandbox; null while unknown. */
  sandboxAvailable?: boolean | null;
  confirmTools?: boolean;
  confirmUnsandboxed?: boolean;
}

/** Tiers above edit need a confirmation. */
export function tiersElevated(aTools: ToolTier = "edit", bTools: ToolTier = "edit"): boolean {
  return aTools !== "edit" || bTools !== "edit";
}

/** shell on a machine without an OS sandbox needs the second confirmation. */
export function needsUnsandboxedConfirmation(
  aTools: ToolTier = "edit",
  bTools: ToolTier = "edit",
  sandboxAvailable: boolean | null = null,
): boolean {
  // An unknown state is treated as "no sandbox": show the stricter warning.
  return (aTools === "shell" || bTools === "shell") && sandboxAvailable !== true;
}

/** subject and tier both differ: refused, the difference could not be attributed. */
export function twoDimensionsIssue(
  a: string | null,
  b: string | null,
  aTools: ToolTier = "edit",
  bTools: ToolTier = "edit",
): string | null {
  return a !== b && aTools !== bTools ? TWO_DIMENSIONS_MESSAGE : null;
}

/**
 * The play button is enabled only when the listing is ready, at least one
 * side carries a subject, the prompt passes both checks, and no request is
 * in flight. The first failing reason is shown next to the button.
 */
export function canSubmit(
  state: Pick<QuickCompareFormState, "subjects" | "a" | "b" | "prompt" | "submit"> &
    Partial<
      Pick<
        QuickCompareFormState,
        "aTools" | "bTools" | "maxTools" | "sandboxAvailable" | "confirmTools" | "confirmUnsandboxed"
      >
    >,
): { ok: boolean; reason: string | null } {
  if (state.subjects.status !== "ready") {
    return { ok: false, reason: state.subjects.status === "loading" ? "loading subjects…" : state.subjects.message };
  }
  const aTools = state.aTools ?? "edit";
  const bTools = state.bTools ?? "edit";
  const cap = state.maxTools ?? "edit";
  const twoDimensions = twoDimensionsIssue(state.a, state.b, aTools, bTools);
  if (twoDimensions !== null) {
    return { ok: false, reason: twoDimensions };
  }
  if (state.a === null && state.b === null && aTools === bTools) {
    return { ok: false, reason: BOTH_NONE_MESSAGE };
  }
  for (const [side, tier] of [["A", aTools], ["B", bTools]] as const) {
    if (tierRank(tier) > tierRank(cap)) {
      return { ok: false, reason: `Tool tier "${tier}" on side ${side} is above the server limit "${cap}".` };
    }
  }
  const issue = promptIssue(state.prompt);
  if (issue !== null) {
    return { ok: false, reason: issue };
  }
  if (tiersElevated(aTools, bTools) && state.confirmTools !== true) {
    return { ok: false, reason: "Confirm the tool permission warning to run." };
  }
  if (
    needsUnsandboxedConfirmation(aTools, bTools, state.sandboxAvailable ?? null) &&
    state.confirmUnsandboxed !== true
  ) {
    return { ok: false, reason: "Confirm the no-sandbox warning to run." };
  }
  if (state.submit !== "idle") {
    return { ok: false, reason: null };
  }
  return { ok: true, reason: null };
}

/** The variance-only caveat line (R14); null when sides differ or one is none. */
export function sameSubjectNotice(a: string | null, b: string | null): string | null {
  return a !== null && b !== null && a === b ? SAME_SUBJECT_MESSAGE : null;
}

/**
 * After a listing refresh, drop selected ids that no longer exist so the
 * select never submits an id the server would refuse.
 */
export function reconcileSelection(
  listing: SubjectListing,
  a: string | null,
  b: string | null,
): { a: string | null; b: string | null; changed: boolean } {
  const known = new Set(listing.subjects.map((entry) => entry.id));
  const nextA = a !== null && known.has(a) ? a : null;
  const nextB = b !== null && known.has(b) ? b : null;
  return { a: nextA, b: nextB, changed: nextA !== a || nextB !== b };
}

export interface QuickCompareRequestBody {
  a: string | null;
  b: string | null;
  prompt: string;
  repetitions?: 1 | 3;
  a_tools?: ToolTier;
  b_tools?: ToolTier;
  confirm_tools?: true;
  confirm_unsandboxed?: true;
}

/**
 * Exactly the browser inputs; never carries derived state. ``repetitions``
 * is emitted only when the "Run 3 times" switch is on (3) — an unchecked
 * switch stays absent so the default request shape is unchanged.
 */
export function toRequestBody(choices: QuickCompareChoices): QuickCompareRequestBody {
  const body: QuickCompareRequestBody = {
    a: choices.a,
    b: choices.b,
    prompt: choices.prompt,
  };
  if (choices.repetitions === 3) {
    body.repetitions = 3;
  }
  // Tier fields are emitted only when a side is above edit, so an edit/edit
  // request stays exactly the three-key shape that existed before tiers.
  const aTools = choices.aTools ?? "edit";
  const bTools = choices.bTools ?? "edit";
  if (tiersElevated(aTools, bTools)) {
    body.a_tools = aTools;
    body.b_tools = bTools;
    body.confirm_tools = true;
    if (choices.confirmUnsandboxed === true && (aTools === "shell" || bTools === "shell")) {
      body.confirm_unsandboxed = true;
    }
  }
  return body;
}

/** Per-configuration tool tier evidence read from a finished run (reveal page). */
export interface ColumnTier {
  configurationId: string;
  tier: ToolTier;
}

/**
 * Tier per configuration from the run's `tool_permissions` evidence; empty
 * for runs without that evidence (every edit/edit run). Shown only after the
 * reveal: before it the tiers would tell a voter which column is which.
 */
export function columnTiersFromRun(run: {
  results: { cell_id: string; configuration_id: string }[];
  evidence: { kind: string; cell_id: string | null; metadata: Record<string, unknown> }[];
}): ColumnTier[] {
  const configByCell = new Map(run.results.map((r) => [r.cell_id, r.configuration_id]));
  const tiers = new Map<string, ToolTier>();
  for (const item of run.evidence) {
    if (item.kind !== "tool_permissions" || item.cell_id === null) continue;
    const configurationId = configByCell.get(item.cell_id);
    const parsed = ToolTierSchema.safeParse(item.metadata.tier);
    if (configurationId !== undefined && parsed.success) {
      tiers.set(configurationId, parsed.data);
    }
  }
  return Array.from(tiers, ([configurationId, tier]) => ({ configurationId, tier }));
}

const TOOL_CAVEAT_RE = /^tool_permissions:[a-z]+: /;

/** Decision caveats written by the tool tier logic, with the machine prefix removed. */
export function toolPermissionCaveats(caveats: string[]): string[] {
  return caveats.filter((c) => TOOL_CAVEAT_RE.test(c)).map((c) => c.replace(TOOL_CAVEAT_RE, ""));
}
