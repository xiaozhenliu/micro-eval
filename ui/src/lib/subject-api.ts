/**
 * Server-only bridge to `micro-eval subjects list` (GRO-1063). The argv is a
 * fixed list — the only variable is the resolved server data root — so no
 * request input ever reaches the command line. The CLI prints one
 * SubjectListing JSON object on stdout; failures follow the shared
 * `{"error", "kind"}` stderr contract.
 */
import { execFileSync } from "node:child_process";
import { getServerDataRoot } from "./server-mode";
import { uvBin } from "./server-validation";
import { SubjectListingSchema, type SubjectListing } from "./subject-schema";

const EXEC_TIMEOUT_MS = 30_000;
const MAX_BUFFER = 8 * 1024 * 1024;

/**
 * Allowlisted environment for the CLI child (development security
 * guidelines: host environment inheritance must be allowlisted). `uv` needs
 * PATH/HOME; the engine needs the MICRO_EVAL_* flags (server mode, data
 * root, uv path) — including MICRO_EVAL_SECRET_*, which the CLI's redactor
 * reads to mask declared secrets before they ever reach this process.
 * UV_* tuning variables ride along so cache/venv configuration survives.
 * Exported for the other server-side CLI bridges (quick-compare).
 */
export function allowlistedEnv(env: NodeJS.ProcessEnv = process.env): NodeJS.ProcessEnv {
  const clean: NodeJS.ProcessEnv = { NODE_ENV: env.NODE_ENV };
  if (typeof env.PATH === "string") clean.PATH = env.PATH;
  if (typeof env.HOME === "string") clean.HOME = env.HOME;
  for (const [key, value] of Object.entries(env)) {
    if ((key.startsWith("MICRO_EVAL_") || key.startsWith("UV_")) && typeof value === "string") {
      clean[key] = value;
    }
  }
  return clean;
}

export function listSubjects(): SubjectListing {
  const stdout = execFileSync(
    uvBin(),
    ["run", "micro-eval", "subjects", "list", "--data-root", getServerDataRoot()],
    {
      encoding: "utf-8",
      timeout: EXEC_TIMEOUT_MS,
      maxBuffer: MAX_BUFFER,
      env: allowlistedEnv(),
    },
  );
  return SubjectListingSchema.parse(JSON.parse(stdout));
}
