/**
 * Pure text helpers shared by the configuration and task forms: id
 * slugification, KEY=VALUE env parsing and read-only argv display. No I/O,
 * no React. Nothing here builds or derives an argv: argv arrays come from the
 * Python side (the preview and the draft) and are only formatted for display.
 */

/**
 * Lowercases, collapses any run of characters outside SAFE_ID_RE's allowed
 * set into a single "-", and trims leading/trailing "-". Returns "" if the
 * result is empty or made only of dots (SAFE_ID_RE rejects dot-only ids).
 */
export function slugifyId(name: string): string {
  const lowered = name.toLowerCase();
  const collapsed = lowered.replace(/[^a-z0-9_.:-]+/g, "-");
  const trimmed = collapsed.replace(/^-+|-+$/g, "");
  if (trimmed === "" || /^\.+$/.test(trimmed)) return "";
  return trimmed;
}

export interface ParseEnvResult {
  env: Record<string, string>;
  errors: string[];
}

const ENV_KEY_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;

/**
 * Parses `KEY=VALUE` lines (one per line, split at the first "="). Blank
 * lines are ignored. Lines missing "=" or with an invalid KEY are reported
 * in `errors` and excluded from `env`.
 */
export function parseEnvLines(text: string): ParseEnvResult {
  const env: Record<string, string> = {};
  const errors: string[] = [];

  for (const rawLine of text.split("\n")) {
    const line = rawLine.replace(/\r$/, "");
    if (line.trim() === "") continue;

    const idx = line.indexOf("=");
    if (idx === -1) {
      errors.push(`missing "=" in: ${line}`);
      continue;
    }

    const key = line.slice(0, idx).trim();
    const value = line.slice(idx + 1);
    if (!ENV_KEY_RE.test(key)) {
      errors.push(`invalid env key: ${key || "(empty)"}`);
      continue;
    }
    env[key] = value;
  }

  return { env, errors };
}

/** One `KEY=VALUE` line per entry; the inverse of parseEnvLines for ordinary values. */
export function envToText(env: Record<string, string>): string {
  return Object.entries(env)
    .map(([k, v]) => `${k}=${v}`)
    .join("\n");
}

/** One argv entry per line (the custom argv editor's text form). */
export function commandToText(command: string[]): string {
  return command.join("\n");
}

/**
 * Splits the custom argv editor's text into argv entries: each non-empty
 * line is exactly one entry, with no shell splitting.
 */
export function argvFromLines(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.replace(/\r$/, ""))
    .filter((line) => line.trim() !== "");
}

/** Quotes an argv entry for display only if it contains whitespace. */
export function quoteArgIfNeeded(arg: string): string {
  return /\s/.test(arg) ? `"${arg}"` : arg;
}

/** Read-only display string for an argv array that already exists. */
export function formatArgv(command: string[]): string {
  return command.map(quoteArgIfNeeded).join(" ");
}

/** Truncated argv summary for list rows. */
export function formatArgvSummary(command: string[], maxLen = 72): string {
  const joined = formatArgv(command);
  return joined.length > maxLen ? joined.slice(0, maxLen - 1) + "…" : joined;
}
