import { z } from "zod";

// Mirrors Python micro_eval.models.evaluation (normalize_failure_tags):
// identifiers, not free text. Architecture spec Part I section 5.7.
export const FAILURE_TAG_RE = /^[a-z0-9][a-z0-9_-]{0,39}$/;
export const MAX_FAILURE_TAGS = 10;

/** Drops duplicates while keeping input order. */
export function dedupeTags(tags: readonly string[]): string[] {
  return [...new Set(tags)];
}

/**
 * Zod schema for a failure tag list: every tag must match the pattern and at
 * most MAX_FAILURE_TAGS distinct tags remain after de-duplication. Issue
 * messages carry only the position, never the tag text (untrusted input).
 */
export const FailureTagsSchema = z
  .array(z.string())
  .default([])
  .superRefine((tags, ctx) => {
    tags.forEach((tag, index) => {
      if (!FAILURE_TAG_RE.test(tag)) {
        ctx.addIssue({ code: "custom", path: [index], message: `failure tag #${index + 1} is invalid` });
      }
    });
    if (dedupeTags(tags).length > MAX_FAILURE_TAGS) {
      ctx.addIssue({ code: "custom", message: `at most ${MAX_FAILURE_TAGS} distinct failure tags are allowed` });
    }
  })
  .transform(dedupeTags);

/** Parses a free-form tag input line (comma or whitespace separated). */
export function parseTagInput(text: string): string[] {
  return dedupeTags(
    text
      .split(/[\s,]+/)
      .map((tag) => tag.trim())
      .filter((tag) => tag.length > 0),
  );
}

/** Parses and validates a tag input line; error text never echoes the input. */
export function validateTagInput(text: string): { tags: string[]; error: string | null } {
  const tags = parseTagInput(text);
  const bad = tags.findIndex((tag) => !FAILURE_TAG_RE.test(tag));
  if (bad >= 0) {
    return {
      tags,
      error: `Failure tag #${bad + 1} is invalid: use 1-40 characters of a-z, 0-9, "_" or "-", starting with a letter or digit.`,
    };
  }
  if (tags.length > MAX_FAILURE_TAGS) {
    return { tags, error: `Use at most ${MAX_FAILURE_TAGS} failure tags.` };
  }
  return { tags, error: null };
}

interface TaggedEvaluation {
  cell_id: string;
  evaluator_type: string;
  failure_tags: string[];
}

export interface ColumnTagSummary {
  /** Cells of this column that carry at least one human review result. */
  reviewedCells: number;
  /** Tag -> number of reviewed cells whose last human result carries it. */
  counts: Record<string, number>;
}

/**
 * Per column and tag cell counts. Per cell only the last human review result
 * (list order, matching "last human evaluation wins", decision R17) counts.
 * Display only: the decision never reads this.
 */
export function aggregateFailureTags(
  results: readonly { cell_id: string; configuration_id: string }[],
  evaluations: readonly TaggedEvaluation[],
): Record<string, ColumnTagSummary> {
  const lastByCell = new Map<string, TaggedEvaluation>();
  for (const evaluation of evaluations) {
    if (evaluation.evaluator_type === "human") lastByCell.set(evaluation.cell_id, evaluation);
  }
  // Null-prototype maps: a valid column id or tag such as "constructor" must
  // not read an inherited Object property.
  const summary = Object.create(null) as Record<string, ColumnTagSummary>;
  for (const result of results) {
    const column = (summary[result.configuration_id] ??= {
      reviewedCells: 0,
      counts: Object.create(null) as Record<string, number>,
    });
    const last = lastByCell.get(result.cell_id);
    if (!last) continue;
    column.reviewedCells += 1;
    for (const tag of dedupeTags(last.failure_tags)) {
      column.counts[tag] = (column.counts[tag] ?? 0) + 1;
    }
  }
  return summary;
}

/** Tags already used in the given evaluations, sorted, for autocomplete. */
export function collectKnownTags(evaluations: readonly TaggedEvaluation[]): string[] {
  const tags = new Set<string>();
  for (const evaluation of evaluations) {
    if (evaluation.evaluator_type === "human") evaluation.failure_tags.forEach((tag) => tags.add(tag));
  }
  return [...tags].sort();
}
