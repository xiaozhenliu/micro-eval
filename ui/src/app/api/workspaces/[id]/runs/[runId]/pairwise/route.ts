import { execFileSync } from "node:child_process";
import fs from "node:fs";
import { NextResponse } from "next/server";
import { isServerMode } from "@/lib/server-mode";
import { resolveWorkspacePath, resolveWorkspaceRunDir, resolveInsideRunDir } from "@/lib/workspace-api";
import { uvBin, validateWriteRequest, readMemberHeader, SAFE_SEGMENT_RE } from "@/lib/server-validation";
import {
  BlindPairwiseViewSchema,
  PairwiseVoteRequestSchema,
  type PairwiseVoteRequest,
  PairwiseVoteResponseSchema,
} from "@/lib/pairwise";

interface RouteContext {
  params: Promise<{ id: string; runId: string }>;
}

const EXEC_TIMEOUT_MS = 30_000;
// 60 pairs x 2 sides x 64 KiB plus JSON escaping/redaction headroom.
const MAX_BUFFER_BYTES = 16 * 1024 * 1024;

/**
 * Closed vocabulary emitted by `micro-eval pairwise` (cli/pairwise_cmd.py).
 * A stderr JSON line whose kind or reason falls outside these sets is not
 * ours (e.g. uv or a dependency printing a structured error, which may embed
 * paths or configuration identity): its fields are dropped and a fixed
 * message is returned instead, so nothing unvetted reaches the blind API.
 */
const KNOWN_KINDS = new Set(["validation", "conflict", "not_found", "internal"]);
const KNOWN_REASONS = new Set([
  "invalid_json",
  "member_required",
  "invalid_vote",
  "invalid_pair_id",
  "invalid_winner",
  "invalid_failure_tags",
  "comment_too_long",
  "not_pairwise",
  "too_many_pairs",
  "response_too_large",
  "run_not_finished",
  "run_not_found",
  "pair_not_found",
  "already_voted",
  "vote_incomplete",
  "pairs_stale",
  "inconsistent_state",
  "validation_error",
  "internal",
]);

/**
 * Fixed messages indexed by CLI reason: the error text returned to the blind
 * client comes exclusively from this map, never from the CLI's stderr (a
 * foreign structured error with a whitelisted kind could otherwise carry
 * column names or other non-path identity strings; review round 3, finding 5).
 */
const REASON_MESSAGES: Record<string, string> = {
  member_required: "a valid member header is required",
  invalid_json: "the backend rejected the input payload",
  invalid_vote: "invalid vote payload",
  invalid_pair_id: "invalid pair id",
  invalid_winner: "invalid winner",
  invalid_failure_tags: "invalid failure tags",
  comment_too_long: "comment is too long",
  not_pairwise: "blind comparison requires a run with exactly two configurations",
  too_many_pairs: "this run has too many pairs for blind comparison",
  response_too_large: "blind comparison payload is too large",
  run_not_finished: "this run has not finished yet",
  run_not_found: "run not found",
  pair_not_found: "pair not found",
  already_voted: "this member already voted on this pair",
  vote_incomplete: "existing vote records are incomplete",
  pairs_stale: "the blind pair session is stale",
  inconsistent_state: "inconsistent pairwise state",
  validation_error: "the backend rejected the payload",
  internal: "internal pairwise backend error",
};

function fixedMessageFor(kind: string | undefined, reason: string | undefined): string {
  if (kind && reason) {
    const mapped = REASON_MESSAGES[reason];
    if (mapped) return mapped;
  }
  if (kind === "not_found") return "not found";
  if (kind === "validation") return "the backend rejected the payload";
  if (kind === "conflict") return "the request conflicts with persisted state";
  return "pairwise backend failed";
}

/**
 * Every response of this route carries member vote state; none of it may be
 * cached (plan section 5.1), including error responses such as 409.
 */
function jsonNoStore(data: unknown, status: number): NextResponse {
  return NextResponse.json(data, { status, headers: { "Cache-Control": "no-store" } });
}

/** Applies no-store to responses produced by shared validators. */
function withNoStore(response: NextResponse): NextResponse {
  response.headers.set("Cache-Control", "no-store");
  return response;
}

/**
 * Local fixed mapping for the pairwise CLI error contract (plan 5.4): the
 * existing config-route mapping is untouched; request-zod failures are 400,
 * Python validation is 422, conflict 409, internal/unstructured 502.
 */
function statusForCliFailure(kind: string | undefined): number {
  if (kind === "not_found") return 404;
  if (kind === "validation") return 422;
  if (kind === "conflict") return 409;
  return 502;
}

function cliFailureResponse(err: unknown): NextResponse {
  const errObj = err as { stderr?: string | Buffer; status?: number | null };
  const stderr = errObj.stderr !== undefined ? String(errObj.stderr) : err instanceof Error ? err.message : String(err);
  const parsed = parseCliKindReason(stderr);
  // The message is always one of our fixed strings; nothing from stderr —
  // not even a whitelisted-kind error field — reaches the client.
  const message = fixedMessageFor(parsed?.kind, parsed?.reason);
  return jsonNoStore(
    {
      error: message,
      kind: parsed?.kind,
      reason: parsed?.reason,
    },
    statusForCliFailure(parsed?.kind),
  );
}

function parseCliKindReason(
  stderr: string,
): { kind?: string; reason?: string } | null {
  const lines = stderr.split("\n");
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    const line = lines[i].trim();
    if (line === "") continue;
    try {
      const parsed = JSON.parse(line) as unknown;
      if (!parsed || typeof parsed !== "object" || !("error" in parsed)) continue;
      const record = parsed as { kind?: unknown; reason?: unknown };
      const kind = typeof record.kind === "string" && KNOWN_KINDS.has(record.kind) ? record.kind : undefined;
      const reason =
        typeof record.reason === "string" && KNOWN_REASONS.has(record.reason) ? record.reason : undefined;
      if (!kind) {
        // Unknown kind: treat the whole line as untrusted.
        return { kind: undefined, reason: undefined };
      }
      return { kind, reason };
    } catch {
      continue;
    }
  }
  return null;
}

function resolvePaths(id: string, runId: string): { wsPath: string } | NextResponse {
  if (!SAFE_SEGMENT_RE.test(runId)) {
    return jsonNoStore({ error: "invalid run id" }, 400);
  }
  const wsPath = resolveWorkspacePath(id);
  if (!wsPath) return jsonNoStore({ error: "workspace not found" }, 404);
  const runDir = resolveWorkspaceRunDir(id, runId);
  if (!runDir) return jsonNoStore({ error: "run not found" }, 404);
  const runJsonPath = resolveInsideRunDir(runDir, "run.json");
  if (!runJsonPath || !fs.existsSync(runJsonPath)) {
    return jsonNoStore({ error: "run not found" }, 404);
  }
  return { wsPath };
}

function runPairwiseCli(wsPath: string, args: string[], input: string): string {
  return execFileSync(uvBin(), ["run", "micro-eval", "pairwise", ...args], {
    input,
    encoding: "utf-8",
    cwd: wsPath,
    timeout: EXEC_TIMEOUT_MS,
    maxBuffer: MAX_BUFFER_BYTES,
  });
}

export async function GET(request: Request, context: RouteContext) {
  if (!isServerMode()) return jsonNoStore({ error: "not found" }, 404);

  const member = readMemberHeader(request);
  if (!member) {
    // reason lets the page route back to the member prompt instead of a
    // dead-end error state when a stored name is invalid (round 3, #7).
    return jsonNoStore(
      { error: "valid X-Micro-Eval-Member header required", reason: "member_required" },
      400,
    );
  }

  const { id, runId } = await context.params;
  const resolved = resolvePaths(id, runId);
  if (resolved instanceof NextResponse) return resolved;

  try {
    const stdout = runPairwiseCli(resolved.wsPath, ["view", "--run-id", runId], JSON.stringify({ evaluator: member }));
    const parsed = BlindPairwiseViewSchema.safeParse(JSON.parse(stdout));
    if (!parsed.success) {
      // Never pass the raw CLI payload through: strict parsing is the last
      // identity firewall for the blind view (plan 5.3).
      return jsonNoStore({ error: "pairwise backend returned an invalid payload" }, 502);
    }
    return jsonNoStore(parsed.data, 200);
  } catch (err) {
    if (err instanceof SyntaxError) {
      return jsonNoStore({ error: "pairwise backend returned invalid JSON" }, 502);
    }
    return cliFailureResponse(err);
  }
}

export async function POST(request: Request, context: RouteContext) {
  if (!isServerMode()) return jsonNoStore({ error: "not found" }, 404);

  const validation = validateWriteRequest(request);
  if (validation instanceof NextResponse) return withNoStore(validation);
  const { member } = validation;

  const { id, runId } = await context.params;
  const resolved = resolvePaths(id, runId);
  if (resolved instanceof NextResponse) return resolved;

  let body: PairwiseVoteRequest;
  try {
    const parsed = PairwiseVoteRequestSchema.parse(await request.json());
    body = parsed;
  } catch {
    return jsonNoStore({ error: "invalid vote payload" }, 400);
  }

  try {
    const stdout = runPairwiseCli(
      resolved.wsPath,
      ["vote", "--run-id", runId],
      JSON.stringify({ ...body, evaluator: member }),
    );
    const parsed = PairwiseVoteResponseSchema.safeParse(JSON.parse(stdout));
    if (!parsed.success) {
      return jsonNoStore({ error: "pairwise backend returned an invalid payload" }, 502);
    }
    return jsonNoStore(parsed.data, 200);
  } catch (err) {
    if (err instanceof SyntaxError) {
      return jsonNoStore({ error: "pairwise backend returned invalid JSON" }, 502);
    }
    return cliFailureResponse(err);
  }
}
