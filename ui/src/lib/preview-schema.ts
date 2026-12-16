/**
 * Configuration preview result schema (GRO-1293). Mirrors the JSON that
 * `micro-eval config preview` prints (`src/micro_eval/config/preview.py`).
 * Strict everywhere: an unexpected field fails parsing instead of being
 * forwarded to the browser. The browser only displays this result; it never
 * builds an argv itself.
 */

import { z } from "zod";

export const PreviewDimensionSchema = z.enum([
  "harness",
  "agent",
  "model",
  "params",
  "subject",
  "environment",
]);

export const PreviewErrorSchema = z
  .object({
    /** Field path such as `configurations[1].params`; empty for a document-level error. */
    path: z.string(),
    message: z.string(),
  })
  .strict();

/** Layer an effective environment field came from (the engine's lookup order). */
export const EnvironmentSourceSchema = z.enum(["column", "defaults", "task", "builtin"]);

export const EnvironmentFieldPreviewSchema = z
  .object({
    /** Enum text, the declared limits (a mapping) or null for "not declared". */
    value: z.union([z.string(), z.record(z.string(), z.union([z.number(), z.string()])), z.null()]),
    source: EnvironmentSourceSchema,
    /** The tasks disagree (only through a legacy task field); `value` is null then. */
    varies_by_task: z.boolean(),
  })
  .strict();

/** Effective environment of a column, from the planner's own lookup. */
export const EnvironmentPreviewSchema = z
  .object({
    isolation_level: EnvironmentFieldPreviewSchema,
    trust_level: EnvironmentFieldPreviewSchema,
    network_policy: EnvironmentFieldPreviewSchema,
    resource_limits: EnvironmentFieldPreviewSchema,
  })
  .strict();

export const PreviewColumnSchema = z
  .object({
    id: z.string(),
    harness: z.string(),
    model: z.string().nullable(),
    /** Effective params with harness defaults applied. */
    params: z.record(z.string(), z.unknown()),
    /** Redacted derived argv; null for argv-style / custom columns. */
    argv: z.array(z.string()).nullable(),
    /** Dimensions that differ from the baseline column; null for the baseline or when unknown. */
    differing_dimensions: z.array(PreviewDimensionSchema).nullable(),
    /** Effective environment with the layer of each field; null when the column has none to show. */
    environment: EnvironmentPreviewSchema.nullable(),
  })
  .strict();

export const ConfigPreviewSchema = z
  .object({
    schema_version: z.literal("1.0"),
    valid: z.boolean(),
    errors: z.array(PreviewErrorSchema),
    warnings: z.array(z.string()),
    baseline_id: z.string().nullable(),
    columns: z.array(PreviewColumnSchema),
  })
  .strict();

/**
 * Result of `config preview --column` (GRO-1297): the preview of the stored
 * document with the edited column replaced, plus where that column is.
 */
export const ColumnPreviewSchema = ConfigPreviewSchema.extend({
  /** Position of the edited column in the assembled document; -1 when no document could be built. */
  edited_index: z.number().int(),
  /** Id of each configurations[] entry in document order; null for an entry without a string id. */
  configuration_ids: z.array(z.string().nullable()),
}).strict();

export type PreviewError = z.infer<typeof PreviewErrorSchema>;
export type PreviewColumn = z.infer<typeof PreviewColumnSchema>;
export type EnvironmentPreview = z.infer<typeof EnvironmentPreviewSchema>;
export type EnvironmentSource = z.infer<typeof EnvironmentSourceSchema>;
export type ConfigPreview = z.infer<typeof ConfigPreviewSchema>;
export type ColumnPreview = z.infer<typeof ColumnPreviewSchema>;
