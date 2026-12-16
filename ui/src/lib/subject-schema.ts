/**
 * Subject listing schema (GRO-1063, R10/R30). Mirrors the Python
 * `SubjectListing` model in `src/micro_eval/engine/subjects.py`; the shared
 * golden fixture `tests/contract/golden/subject-listing.json` keeps the two
 * in lock-step. Strict everywhere: any extra field (e.g. a smuggled symlink
 * target) fails parsing and the route answers 502.
 *
 * Length limits count Unicode code points (like Python's len() and the
 * `codePointLength` pattern established in pairwise.ts): a plain .max()
 * would count UTF-16 code units and reject non-BMP names the Python side
 * accepts (review round 4, finding 2).
 */

import { z } from "zod";

const SUBJECT_ALIAS_RE = /^[a-z][a-z0-9-]{0,31}$/;

/**
 * Length check in Unicode code points (like Python's len()): a plain
 * .max() would count UTF-16 code units. Exported for sibling schemas such
 * as quick-compare.ts so every length rule counts the same way.
 */
export const codePointLength = (max: number) => (value: string) => [...value].length <= max;

const RelativeSubjectPath = z
  .string()
  .min(1)
  .refine(codePointLength(1024), "relative path must be at most 1024 code points")
  .refine(
    (p) =>
      !p.startsWith("/") &&
      !p.includes("\\") &&
      !p.includes("\0") &&
      p.split("/").every((s) => s !== "" && s !== "." && s !== ".."),
    "relative POSIX path required",
  );

export const SubjectEntrySchema = z
  .object({
    id: z.string().refine(codePointLength(1100), "id must be at most 1100 code points"),
    alias: z.string().regex(SUBJECT_ALIAS_RE),
    relative_path: RelativeSubjectPath,
    name: z.string().refine(codePointLength(256), "name must be at most 256 code points"),
    version: z
      .string()
      .refine(codePointLength(128), "version must be at most 128 code points")
      .nullable(),
    digest: z.string().regex(/^[a-f0-9]{64}$/),
  })
  .strict()
  .refine((e) => e.id === `${e.alias}:${e.relative_path}`, "id must be alias:relative_path");

export const SubjectRootStatusSchema = z
  .object({
    alias: z.string().regex(SUBJECT_ALIAS_RE),
    available: z.boolean(),
    subject_count: z.number().int().nonnegative(),
    truncated: z.boolean(),
  })
  .strict();

export const SubjectSkipSchema = z
  .object({
    alias: z.string().regex(SUBJECT_ALIAS_RE),
    relative_path: RelativeSubjectPath,
    reason: z.enum([
      "symlink",
      "reserved_name",
      "too_large",
      "too_many_entries",
      "invalid_skill_md",
      "unreadable",
      "redacted",
    ]),
  })
  .strict();

export const SubjectListingSchema = z
  .object({
    schema_version: z.literal("1.0"),
    // Aligned with the Python registration cap (MAX_REGISTERED_ROOTS = 64):
    // the server listing never carries the per-workspace project entry.
    roots: z.array(SubjectRootStatusSchema).max(64),
    subjects: z.array(SubjectEntrySchema).max(500),
    skipped: z.array(SubjectSkipSchema).max(500),
    skipped_truncated: z.boolean(),
    truncated: z.boolean(),
  })
  .strict();

export type SubjectListing = z.infer<typeof SubjectListingSchema>;
export type SubjectEntry = z.infer<typeof SubjectEntrySchema>;
export type SubjectSkip = z.infer<typeof SubjectSkipSchema>;
export type SubjectRootStatus = z.infer<typeof SubjectRootStatusSchema>;
