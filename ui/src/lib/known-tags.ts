import fs from "node:fs";
import path from "node:path";
import { FAILURE_TAG_RE } from "./failure-tags";
import { resolveInsideRunDir } from "./workspace-api";

const MAX_RUNS_SCANNED = 200;
const MAX_KNOWN_TAGS = 200;

/**
 * Failure tags already used by human reviews in the runs of one project, for
 * AnnotationPanel autocomplete. Reads only evaluations[].failure_tags from
 * each run.json, ignores unreadable runs, and re-checks the tag pattern so a
 * hand-edited run.json cannot inject arbitrary strings into the suggestions.
 */
export function collectProjectTags(runsDir: string | null): string[] {
  if (!runsDir || !fs.existsSync(runsDir)) return [];
  const tags = new Set<string>();
  let scanned = 0;
  for (const entry of fs.readdirSync(runsDir, { withFileTypes: true })) {
    if (!entry.isDirectory() || scanned >= MAX_RUNS_SCANNED) continue;
    scanned += 1;
    // Same containment rule as every other run read: no symlinked run.json
    // (a link could point outside this project's runs directory).
    const runJson = resolveInsideRunDir(path.join(runsDir, entry.name), "run.json");
    if (!runJson) continue;
    try {
      const raw = JSON.parse(fs.readFileSync(runJson, "utf-8")) as {
        evaluations?: { evaluator_type?: unknown; failure_tags?: unknown }[];
      };
      for (const evaluation of raw.evaluations ?? []) {
        if (evaluation.evaluator_type !== "human" || !Array.isArray(evaluation.failure_tags)) continue;
        for (const tag of evaluation.failure_tags) {
          if (typeof tag === "string" && FAILURE_TAG_RE.test(tag)) tags.add(tag);
        }
      }
    } catch {
      // Skip runs that cannot be read or parsed.
    }
  }
  return [...tags].sort().slice(0, MAX_KNOWN_TAGS);
}
