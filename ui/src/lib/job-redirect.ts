/**
 * Job-page redirect whitelist (GRO-1066, R20): only quick compare jobs —
 * the ones the quick compare form enqueues with `?then=compare` — land on
 * the blind side-by-side page when they finish. Every other `then` value
 * (including arrays and junk) is treated as absent so the default run-page
 * behavior of published workspaces is unchanged.
 */

export type JobRedirect = "run" | "compare";

/** Only the literal string `compare` is accepted; everything else means `run`. */
export function parseJobRedirect(raw: string | string[] | undefined): JobRedirect {
  // Repeated query keys deliver an array; the whitelist deliberately treats
  // that as absent (run) so `?then=compare&then=junk` cannot smuggle in a
  // compare redirect through a second value (adversarial review finding 6).
  if (Array.isArray(raw)) return "run";
  return raw === "compare" ? "compare" : "run";
}
