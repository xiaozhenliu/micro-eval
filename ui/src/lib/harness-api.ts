/**
 * Server-only bridge to `micro-eval harness list` (GRO-1285). The argv is a
 * fixed list and no request input exists, so nothing from the browser ever
 * reaches the command line. The catalog is a code constant on the Python
 * side: it needs no project, no data root and no secrets, so the same call
 * serves local mode and server mode.
 */
import { execFileSync } from "node:child_process";
import { HarnessCatalogSchema, type HarnessCatalog } from "./harness-schema";
import { allowlistedEnv } from "./subject-api";
import { uvBin } from "./server-validation";

const EXEC_TIMEOUT_MS = 30_000;
const MAX_BUFFER = 1024 * 1024;

export function listHarnesses(): HarnessCatalog {
  const stdout = execFileSync(
    uvBin(),
    ["run", "micro-eval", "harness", "list", "--format", "json"],
    {
      encoding: "utf-8",
      timeout: EXEC_TIMEOUT_MS,
      maxBuffer: MAX_BUFFER,
      env: allowlistedEnv(),
    },
  );
  return HarnessCatalogSchema.parse(JSON.parse(stdout));
}
