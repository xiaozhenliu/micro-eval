/**
 * Pure state rules of the component configuration form (GRO-1297): the form
 * state of one column, the payload it saves, the draft it previews and the
 * mapping of preview errors onto fields. No I/O, no React.
 *
 * The browser never derives an argv and never re-implements a validation
 * rule: for a catalog harness the payload carries only harness / model /
 * params (Python derives the invocation), and every error shown comes from
 * the preview route or from the save route. The only checks here are shape
 * checks of the zod input schema that already guard the PUT route.
 */
import type { HarnessInfo, HarnessParamInfo } from "./harness-schema";
import type { ConfigPreview, PreviewError } from "./preview-schema";
import type { ConfigurationDraft, EnvironmentDraft, MountDraft } from "./project-schema";
import { argvFromLines, commandToText, envToText, parseEnvLines, slugifyId } from "./form-helpers";
import type { SubjectEntry } from "./subject-schema";

export const CUSTOM_HARNESS = "custom";

/** Start of the placeholder `config show` puts in place of a declared secret value. */
const REDACTION_MARKER = "[REDACTED:";

export type Role = "none" | "baseline" | "candidate";
export type SubjectDeclaration = NonNullable<ConfigurationDraft["subject"]>;
export type InputMode = "stdin" | "file";
export type OutputMode = "stdout" | "file" | "directory";

/** A harness other than "custom" (or an argv-only column) is derived by Python. */
export function isDerivedHarness(harness: string | null): harness is string {
  return harness !== null && harness !== CUSTOM_HARNESS;
}

/**
 * Timeout suggested for a column whose timeout was never touched. This is
 * only the value the input starts with, not a rule: Python validates the
 * submitted number.
 */
export function suggestedTimeoutS(harness: string | null): number {
  if (harness === "claude-code" || harness === "codex-cli") return 900;
  if (harness === "echo") return 10;
  if (harness === CUSTOM_HARNESS || harness === null) return 60;
  return 300;
}

/** Environment fields the form edits; "" in an enum field (or empty text in a limit) is "inherit". */
export interface EnvironmentFormState {
  isolation_level: string;
  trust_level: string;
  network_policy: string;
  /** Limit text as typed; a redaction placeholder stays text. */
  memory_mb: string;
  cpu_cores: string;
}

export const ENVIRONMENT_ENUM_FIELDS = ["isolation_level", "trust_level", "network_policy"] as const;
export type EnvironmentEnumField = (typeof ENVIRONMENT_ENUM_FIELDS)[number];

/**
 * Choices of the three enum fields. They mirror the Python enums (IsolationLevel,
 * TrustLevel, NetworkPolicy) and only fill the dropdowns; a value outside them
 * can only come from a stored file and is kept as it is.
 */
export const ENVIRONMENT_CHOICES: Record<EnvironmentEnumField, readonly string[]> = {
  isolation_level: ["logical", "os_policy", "container", "vm"],
  trust_level: ["trusted", "semi_trusted", "untrusted", "adversarial"],
  network_policy: ["full", "allowlist", "none"],
};

/** Mount declaration of a custom column: "" / false is "no rule for this kind". */
export interface MountFormState {
  skillTargetDir: string;
  instructionsTargetFile: string;
  prompt: boolean;
}

export interface ColumnFormState {
  name: string;
  id: string;
  idTouched: boolean;
  role: Role;
  repetitions: number;
  /**
   * `null` is an argv-only column from before components (shown as "custom",
   * kept as `null` on save); `undefined` is a new column that has not picked
   * a harness yet (the first catalog entry is used).
   */
  harness: string | null | undefined;
  /** "" means unset. */
  model: string;
  /** Only the params the user set; unset ones keep the harness default. */
  params: Record<string, unknown>;
  subject: SubjectDeclaration | null;
  timeoutS: number;
  timeoutTouched: boolean;
  argvLines: string;
  inputMode: InputMode;
  outputMode: OutputMode;
  envText: string;
  secretsText: string;
  /** This column's own environment; unset fields inherit. */
  environment: EnvironmentFormState;
  /** Mount rules of a custom column. */
  mount: MountFormState;
  /**
   * Env keys a duplicate did not copy because their value was a redaction
   * placeholder (a declared secret): such an entry can never be saved for a
   * new column, so the form tells the user instead.
   */
  droppedSecretEnvKeys: string[];
}

export interface InitialStateOptions {
  /** Start a copy of `base`: new id and name, no role. */
  duplicate?: { nameSuffix: string; takenIds: string[] };
}

function uniqueCopyId(baseId: string, taken: string[]): string {
  const used = new Set(taken);
  let candidate = `${baseId}-copy`;
  for (let n = 2; used.has(candidate); n += 1) candidate = `${baseId}-copy-${n}`;
  return candidate;
}

/** Form state for a new column (`base` null), an edit, or a duplicate of `base`. */
export function initialColumnState(base: ConfigurationDraft | null, options: InitialStateOptions = {}): ColumnFormState {
  if (base === null) {
    return {
      name: "",
      id: "",
      idTouched: false,
      role: "none",
      repetitions: 1,
      harness: undefined,
      model: "",
      params: {},
      subject: null,
      timeoutS: suggestedTimeoutS("claude-code"),
      timeoutTouched: false,
      argvLines: "",
      inputMode: "stdin",
      outputMode: "stdout",
      envText: "",
      secretsText: "",
      environment: environmentFormFrom(null),
      mount: mountFormFrom(null),
      droppedSecretEnvKeys: [],
    };
  }
  const duplicate = options.duplicate;
  // The editor refuses a secret value in the env of a new column (it must be
  // declared under required_secrets), so a copy leaves those entries behind.
  const droppedSecretEnvKeys: string[] = [];
  let env = base.agent.env;
  if (duplicate) {
    env = {};
    for (const [key, value] of Object.entries(base.agent.env)) {
      if (value.includes(REDACTION_MARKER)) droppedSecretEnvKeys.push(key);
      else env[key] = value;
    }
  }
  return {
    name: duplicate ? `${base.name}${duplicate.nameSuffix}` : base.name,
    id: duplicate ? uniqueCopyId(base.id, duplicate.takenIds) : base.id,
    idTouched: !duplicate,
    // A copy never keeps the role: a second baseline would silently change
    // what every other column is compared with.
    role: duplicate ? "none" : ((base.role as Role | null) ?? "none"),
    repetitions: base.repetitions,
    harness: base.harness ?? null,
    model: base.model ?? "",
    params: { ...base.params },
    subject: base.subject,
    timeoutS: base.agent.timeout_s,
    timeoutTouched: true,
    argvLines: commandToText(base.agent.command),
    inputMode: base.agent.input_mode,
    outputMode: base.agent.output_mode,
    envText: envToText(env),
    secretsText: base.agent.required_secrets.join("\n"),
    environment: environmentFormFrom(base.environment),
    mount: mountFormFrom(base.mount),
    droppedSecretEnvKeys,
  };
}

/** The harness the state stands for once the catalog is known. */
export function resolveHarness(state: ColumnFormState, catalog: readonly HarnessInfo[] | null): string | null {
  if (state.harness !== undefined) return state.harness;
  return catalog && catalog.length > 0 ? catalog[0].id : null;
}

/** Applies a harness change: params of another harness do not carry over. */
export function withHarness(state: ColumnFormState, next: string, info: HarnessInfo | undefined): ColumnFormState {
  return {
    ...state,
    harness: next,
    params: {},
    model: info && !info.accepts_model ? "" : state.model,
    timeoutS: state.timeoutTouched ? state.timeoutS : suggestedTimeoutS(next),
  };
}

// ---------------------------------------------------------------------------
// Params
// ---------------------------------------------------------------------------

export function paramEffectiveValue(info: HarnessParamInfo, params: Record<string, unknown>): unknown {
  return Object.prototype.hasOwnProperty.call(params, info.name) ? params[info.name] : info.default;
}

function sameValue(a: unknown, b: unknown): boolean {
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && [...a].sort().join("\u0000") === [...b].sort().join("\u0000");
  }
  return a === b;
}

/**
 * Sets one param from the form. A value equal to the harness default removes
 * the key, and `undefined` clears it, so the saved YAML only holds what the
 * user actually chose.
 */
export function withParam(
  params: Record<string, unknown>,
  info: HarnessParamInfo,
  value: unknown,
): Record<string, unknown> {
  const next = { ...params };
  if (value === undefined || sameValue(value, info.default)) delete next[info.name];
  else next[info.name] = value;
  return next;
}

// ---------------------------------------------------------------------------
// Subject
// ---------------------------------------------------------------------------

export function subjectKey(subject: Pick<SubjectDeclaration, "root" | "path">): string {
  return `${subject.root}:${subject.path}`;
}

/** The declaration a listed subject stands for (the listing only holds skills). */
export function subjectFromEntry(entry: SubjectEntry): SubjectDeclaration {
  return { kind: "skill", root: entry.alias, path: entry.relative_path, version: entry.version };
}

// ---------------------------------------------------------------------------
// Environment and mount
// ---------------------------------------------------------------------------

/** Form state of a stored environment (a column's or `defaults.environment`). */
export function environmentFormFrom(environment: EnvironmentDraft | null): EnvironmentFormState {
  const limits = environment?.resource_limits ?? null;
  return {
    isolation_level: environment?.isolation_level ?? "",
    trust_level: environment?.trust_level ?? "",
    network_policy: environment?.network_policy ?? "",
    memory_mb: limits?.memory_mb == null ? "" : String(limits.memory_mb),
    cpu_cores: limits?.cpu_cores == null ? "" : String(limits.cpu_cores),
  };
}

export function sameEnvironmentForm(a: EnvironmentFormState, b: EnvironmentFormState): boolean {
  return (
    a.isolation_level === b.isolation_level &&
    a.trust_level === b.trust_level &&
    a.network_policy === b.network_policy &&
    a.memory_mb === b.memory_mb &&
    a.cpu_cores === b.cpu_cores
  );
}

const PLAIN_NUMBER_RE = /^[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?$/i;

/**
 * A limit as typed: a plain number is sent as a number, anything else (a
 * redaction placeholder, half-typed text) as text, so Python names the
 * problem at the field instead of the browser guessing.
 */
function limitFromText(text: string): number | string | null {
  const trimmed = text.trim();
  if (trimmed === "") return null;
  if (PLAIN_NUMBER_RE.test(trimmed)) {
    const numeric = Number(trimmed);
    if (Number.isFinite(numeric)) return numeric;
  }
  return trimmed;
}

/**
 * The environment as the save and preview take it. An untouched form sends
 * the stored environment as stored (open then save changes nothing); an
 * edited one sends only what is set, and `null` when nothing is.
 */
export function environmentToInput(
  state: EnvironmentFormState,
  base: EnvironmentDraft | null,
): Record<string, unknown> | null {
  if (sameEnvironmentForm(state, environmentFormFrom(base))) return base;
  const memory = limitFromText(state.memory_mb);
  const cpu = limitFromText(state.cpu_cores);
  const environment = {
    isolation_level: state.isolation_level === "" ? null : state.isolation_level,
    trust_level: state.trust_level === "" ? null : state.trust_level,
    network_policy: state.network_policy === "" ? null : state.network_policy,
    resource_limits: memory === null && cpu === null ? null : { memory_mb: memory, cpu_cores: cpu },
  };
  return Object.values(environment).every((value) => value === null) ? null : environment;
}

/** Form state of a stored mount declaration. */
export function mountFormFrom(mount: MountDraft | null): MountFormState {
  return {
    skillTargetDir: mount?.skill?.target_dir ?? "",
    instructionsTargetFile: mount?.instructions?.target_file ?? "",
    prompt: mount?.prompt != null,
  };
}

export function sameMountForm(a: MountFormState, b: MountFormState): boolean {
  return (
    a.skillTargetDir === b.skillTargetDir && a.instructionsTargetFile === b.instructionsTargetFile && a.prompt === b.prompt
  );
}

/**
 * The mount of a custom column. A catalog harness has none (Python refuses
 * one there); an untouched form sends the stored one as stored; an edited one
 * sends the rules that are set. The paths are only trimmed: whether a path is
 * acceptable is Python's rule, reported at the field by the preview.
 */
export function mountToInput(
  state: MountFormState,
  base: MountDraft | null,
  derived: boolean,
): Record<string, unknown> | null {
  if (derived) return null;
  if (sameMountForm(state, mountFormFrom(base))) return base;
  const mount: Record<string, unknown> = {};
  if (state.skillTargetDir.trim() !== "") mount.skill = { target_dir: state.skillTargetDir.trim() };
  if (state.instructionsTargetFile.trim() !== "") {
    mount.instructions = { target_file: state.instructionsTargetFile.trim() };
  }
  if (state.prompt) mount.prompt = {};
  return Object.keys(mount).length === 0 ? null : mount;
}

// ---------------------------------------------------------------------------
// Payload
// ---------------------------------------------------------------------------

/** An untouched model is sent as stored (a legal value may have spaces); an edited one is trimmed. */
function modelToInput(state: ColumnFormState, base: ConfigurationDraft | null): string | null {
  if (base !== null && state.model === (base.model ?? "")) return base.model ?? null;
  return state.model.trim() === "" ? null : state.model.trim();
}

/**
 * The column as the PUT route (and the preview) takes it, before zod parsing.
 *
 * `base` is the stored column the state was started from (the edited column
 * or the source of a duplicate). Fields the form does not edit
 * (skills_profile, parameters) are carried over from it unchanged, and so are
 * argv, env, environment and mount when their form state is untouched, so
 * opening a column and saving it without a change writes the same column
 * (GRO-1296 / I9.1 regression rule).
 */
export function columnToInput(
  state: ColumnFormState,
  base: ConfigurationDraft | null,
  harness: string | null,
): Record<string, unknown> {
  const derived = isDerivedHarness(harness);
  const trimmedName = state.name.trim();

  const envUntouched = base !== null && state.envText === envToText(base.agent.env);
  const env = envUntouched ? base.agent.env : parseEnvLines(state.envText).env;
  const requiredSecrets = state.secretsText
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line !== "");

  // agent.name is a display field of the AgentSpec: keep the stored one, and
  // follow the harness only when it still carried the previous harness id.
  let agentName: string;
  if (base && base.agent.name.trim() !== "") {
    agentName = derived && harness !== base.harness && base.agent.name === (base.harness ?? "") ? harness : base.agent.name;
  } else {
    agentName = derived ? harness : trimmedName;
  }

  const agent: Record<string, unknown> = {
    name: agentName,
    timeout_s: state.timeoutS,
    env,
    required_secrets: requiredSecrets,
  };
  if (!derived) {
    const argvUntouched = base !== null && state.argvLines === commandToText(base.agent.command);
    agent.command = argvUntouched ? base.agent.command : argvFromLines(state.argvLines);
    agent.input_mode = state.inputMode;
    agent.output_mode = state.outputMode;
  }

  return {
    id: state.id,
    name: trimmedName,
    agent,
    repetitions: state.repetitions,
    role: state.role === "none" ? null : state.role,
    skills_profile: base?.skills_profile ?? {},
    parameters: base?.parameters ?? {},
    subject: state.subject,
    harness,
    model: modelToInput(state, base),
    params: derived ? state.params : {},
    environment: environmentToInput(state.environment, base?.environment ?? null),
    mount: mountToInput(state.mount, base?.mount ?? null, derived),
  };
}

/** Env lines that cannot be parsed, as field issues of `agent.env`. */
export function envLineIssues(envText: string): FieldIssue[] {
  return parseEnvLines(envText).errors.map((message) => ({ path: "agent.env", message }));
}

// ---------------------------------------------------------------------------
// Preview
// ---------------------------------------------------------------------------

export interface FieldIssue {
  path: string;
  message: string;
}

export interface OtherColumnIssue extends FieldIssue {
  columnId: string | null;
}

export interface MappedPreviewErrors {
  /** Problems of the edited column; `path` is relative to the column ("" = the column itself). */
  mine: FieldIssue[];
  others: OtherColumnIssue[];
  /** Document-level problems (tasks, guardrails, ...). */
  project: FieldIssue[];
}

const COLUMN_PATH_RE = /^configurations\[(\d+)\](?:\.(.*))?$/;

export function mapPreviewErrors(errors: readonly PreviewError[], index: number, ids: readonly (string | null)[]): MappedPreviewErrors {
  const result: MappedPreviewErrors = { mine: [], others: [], project: [] };
  for (const error of errors) {
    const match = COLUMN_PATH_RE.exec(error.path);
    if (!match) {
      result.project.push({ path: error.path, message: error.message });
      continue;
    }
    const at = Number(match[1]);
    const rest = match[2] ?? "";
    if (at === index) result.mine.push({ path: rest, message: error.message });
    else result.others.push({ path: rest, message: error.message, columnId: ids[at] ?? null });
  }
  return result;
}

/** Whether `path` is `field` or something below it (`params` owns `params[0]`). */
export function pathUnder(path: string, field: string): boolean {
  return path === field || path.startsWith(`${field}.`) || path.startsWith(`${field}[`);
}

/** Issues of `issues` that belong to `field`. */
export function issuesFor(issues: readonly FieldIssue[], field: string): FieldIssue[] {
  return issues.filter((issue) => pathUnder(issue.path, field));
}

/** Fields the form renders; an issue under none of them is shown in a general list. */
export function renderedFields(harness: string | null): string[] {
  const common = [
    "id",
    "name",
    "role",
    "repetitions",
    "harness",
    "model",
    "params",
    "subject",
    "agent.timeout_s",
    "agent.env",
    "agent.required_secrets",
    "environment",
  ];
  return isDerivedHarness(harness)
    ? common
    : [...common, "agent.command", "agent.input_mode", "agent.output_mode", "mount"];
}

export function unplacedIssues(issues: readonly FieldIssue[], harness: string | null): FieldIssue[] {
  const fields = renderedFields(harness);
  return issues.filter((issue) => !fields.some((field) => pathUnder(issue.path, field)));
}

/** The preview column of the edited column, when the preview lists it. */
export function previewColumnFor(preview: ConfigPreview | null, id: string) {
  return preview?.columns.find((column) => column.id === id) ?? null;
}

export { slugifyId };
