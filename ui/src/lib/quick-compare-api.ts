/**
 * Server-only bridge to `micro-eval workspace quick-compare` (GRO-1064).
 * Every call is argv-only: the fixed subcommand flags, the server data
 * root, and the member id (already validated by MEMBER_RE). The request
 * JSON — prompt and subject ids included — travels through stdin only,
 * never through the command line.
 */
import { execFileSync } from "node:child_process";
import { getServerDataRoot } from "./server-mode";
import {
  parseCliRefusal,
  redactDeclaredSecrets,
  sanitizeErrorDetail,
  sanitizePlanBuildDetail,
  uvBin,
} from "./server-validation";
import { allowlistedEnv } from "./subject-api";
import {
  QuickCompareLimitsSchema,
  QuickCompareRequestSchema,
  QuickCompareResultSchema,
  type QuickCompareLimits,
  type QuickCompareResult,
} from "./quick-compare";

const EXEC_TIMEOUT_MS = 60_000;
const MAX_BUFFER = 8 * 1024 * 1024;

const WORKSPACE_ID_RE = /^ws-\d{8}T\d{6}Z-[a-f0-9]{8}$/;

/** Carries the HTTP status (and, on queue_full, the kept workspace id). */
export class QuickCompareApiError extends Error {
  readonly status: number;
  readonly workspaceId: string | null;
  readonly detail: string | null;

  constructor(
    message: string,
    status: number,
    options: { workspaceId?: string | null; detail?: string | null } = {},
  ) {
    super(message);
    this.status = status;
    this.workspaceId = options.workspaceId ?? null;
    this.detail = options.detail ?? null;
  }
}

type ParsedRefusal = {
  error: string;
  kind?: unknown;
  detail?: unknown;
  workspace_id?: unknown;
};

function fromRefusal(refusal: ParsedRefusal, exitCode: number | null): QuickCompareApiError {
  const kind = typeof refusal.kind === "string" ? refusal.kind : null;
  const rawDetail = typeof refusal.detail === "string" ? refusal.detail : "";
  if (kind === "validation") {
    return new QuickCompareApiError(refusal.error, 400);
  }
  if (kind === "queue_full") {
    const workspaceId =
      typeof refusal.workspace_id === "string" && WORKSPACE_ID_RE.test(refusal.workspace_id)
        ? refusal.workspace_id
        : null;
    return new QuickCompareApiError(refusal.error, 429, { workspaceId });
  }
  if (kind === "plan_build_failed") {
    return new QuickCompareApiError("failed to build run plan", 502, {
      detail: sanitizePlanBuildDetail(rawDetail),
    });
  }
  return new QuickCompareApiError("quick compare failed", 502, {
    detail: redactDeclaredSecrets(sanitizeErrorDetail(rawDetail || `exit ${exitCode ?? "unknown"}`)),
  });
}

/**
 * Runs the generator CLI for one member and returns the parsed result.
 * Throws QuickCompareApiError (HTTP-status-shaped) on every refusal; a
 * stdout payload that fails the strict result schema is a contract break
 * and maps to 502.
 */
export function runQuickCompare(member: string, body: unknown): QuickCompareResult {
  const parsed = QuickCompareRequestSchema.parse(body);
  let stdout: string;
  try {
    stdout = execFileSync(
      uvBin(),
      ["run", "micro-eval", "workspace", "quick-compare", "--data-root", getServerDataRoot(), "--owner", member],
      {
        encoding: "utf-8",
        timeout: EXEC_TIMEOUT_MS,
        maxBuffer: MAX_BUFFER,
        // Host environment inheritance must be allowlisted (development
        // security guidelines); same allowlist as the subjects bridge
        // (review finding 2).
        env: allowlistedEnv(),
        input: JSON.stringify(parsed),
      },
    );
  } catch (err) {
    const refusal = parseCliRefusal(err);
    if (refusal && typeof refusal.error === "string") {
      throw fromRefusal(refusal as ParsedRefusal, (err as { status?: number | null }).status ?? null);
    }
    const message = err instanceof Error ? err.message : String(err);
    throw new QuickCompareApiError("quick compare failed", 502, {
      detail: redactDeclaredSecrets(sanitizeErrorDetail(message)),
    });
  }
  try {
    return QuickCompareResultSchema.parse(JSON.parse(stdout));
  } catch {
    throw new QuickCompareApiError("quick compare command returned invalid JSON", 502);
  }
}

/**
 * Reads the server's tool tier cap through the read-only CLI command. The
 * argv is fixed apart from the server data root; the output is parsed with a
 * strict schema, so nothing else from server.json can reach the browser.
 */
export function readQuickCompareLimits(): QuickCompareLimits {
  const stdout = execFileSync(
    uvBin(),
    ["run", "micro-eval", "workspace", "quick-compare-limits", "--data-root", getServerDataRoot()],
    {
      encoding: "utf-8",
      timeout: EXEC_TIMEOUT_MS,
      maxBuffer: MAX_BUFFER,
      env: allowlistedEnv(),
    },
  );
  return QuickCompareLimitsSchema.parse(JSON.parse(stdout));
}
