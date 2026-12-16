/**
 * Server-only bridge to `micro-eval config preview` (GRO-1293). The argv is a
 * fixed list plus the resolved workspace path and data root; the draft goes
 * to the child over stdin only, never through argv or a shell. The call is
 * bounded by a timeout and an output cap, and the child runs with the
 * allowlisted environment (it needs MICRO_EVAL_SECRET_* only to redact them).
 *
 * Exit codes of the CLI: 0 = valid draft, 3 = the draft has errors (both put
 * the result JSON on stdout), 1 = the preview itself failed (JSON error on
 * stderr, see extractCliError).
 */
import { execFile } from "node:child_process";
import { extractCliError } from "./project-api";
import { ColumnPreviewSchema, ConfigPreviewSchema, type ColumnPreview, type ConfigPreview } from "./preview-schema";
import type { ZodType } from "zod";
import { getServerDataRoot } from "./server-mode";
import { allowlistedEnv } from "./subject-api";
import { sanitizeErrorDetail, uvBin } from "./server-validation";

export const PREVIEW_TIMEOUT_MS = 20_000;
/** Largest accepted request body; the CLI enforces the same limit again. */
export const MAX_PREVIEW_BYTES = 1024 * 1024;
const MAX_OUTPUT_BYTES = 8 * 1024 * 1024;
const DRAFT_ERRORS_EXIT_CODE = 3;

export class PreviewApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

/** Reads the body as text, refusing to buffer more than `limit` bytes. */
export async function readBoundedText(request: Request, limit: number): Promise<string | null> {
  const declared = Number(request.headers.get("content-length"));
  if (Number.isFinite(declared) && declared > limit) return null;
  if (!request.body) return "";
  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > limit) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  return Buffer.concat(chunks).toString("utf-8");
}

interface ExecFailure extends Error {
  code?: number | string;
  killed?: boolean;
  signal?: string | null;
}

/** Previews `draftJson` (an eval.yaml document as JSON text) against a workspace. */
export function runConfigPreview(wsPath: string, draftJson: string): Promise<ConfigPreview> {
  return runPreviewCli(wsPath, draftJson, [], ConfigPreviewSchema);
}

/**
 * Previews one edited column (`{editing_id, configuration}` as JSON text): the
 * CLI builds the would-be eval.yaml from the stored file, so no project
 * setting or secret value passes through the browser.
 */
export function runColumnPreview(wsPath: string, bodyJson: string): Promise<ColumnPreview> {
  return runPreviewCli(wsPath, bodyJson, ["--column"], ColumnPreviewSchema);
}

function runPreviewCli<T>(wsPath: string, stdinJson: string, extraArgs: string[], schema: ZodType<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    const child = execFile(
      uvBin(),
      ["run", "micro-eval", "config", "preview", "--project", wsPath, "--data-root", getServerDataRoot(), ...extraArgs],
      {
        encoding: "utf-8",
        timeout: PREVIEW_TIMEOUT_MS,
        maxBuffer: MAX_OUTPUT_BYTES,
        env: allowlistedEnv(),
      },
      (error, stdout, stderr) => {
        const failure = error as ExecFailure | null;
        if (failure && failure.code !== DRAFT_ERRORS_EXIT_CODE) {
          if (failure.killed || failure.signal === "SIGTERM") {
            reject(new PreviewApiError("preview timed out", 504));
          } else if (failure.code === "ERR_CHILD_PROCESS_STDIO_MAXBUFFER") {
            reject(new PreviewApiError("preview result too large", 502));
          } else {
            const exitCode = typeof failure.code === "number" ? failure.code : null;
            const { message, status } = extractCliError(String(stderr ?? failure.message), exitCode);
            reject(new PreviewApiError(sanitizeErrorDetail(message), status));
          }
          return;
        }
        try {
          resolve(schema.parse(JSON.parse(String(stdout))));
        } catch {
          // A payload that fails the strict schema is a CLI contract break:
          // a fixed message, never the parse detail.
          reject(new PreviewApiError("config preview returned an invalid result", 502));
        }
      },
    );
    // A child that exits early closes the pipe; that surfaces through the callback.
    child.stdin?.on("error", () => {});
    child.stdin?.end(stdinJson);
  });
}
