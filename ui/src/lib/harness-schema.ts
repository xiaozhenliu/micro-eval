/**
 * Harness catalog schema (GRO-1285). Mirrors the Python `HarnessCatalog`
 * model in `src/micro_eval/harness/schema.py`; the golden fixture
 * `tests/contract/golden/harness-catalog.json` keeps the two in lock-step.
 * Strict everywhere: an unexpected field fails parsing, so nothing that could
 * carry a secret, environment value or host path slips through unnoticed.
 */

import { z } from "zod";

export const HarnessParamInfoSchema = z
  .object({
    name: z.string(),
    type: z.enum(["integer", "enum", "enum_list"]),
    default: z.union([z.number().int(), z.string(), z.array(z.string())]),
    choices: z.array(z.string()),
    minimum: z.number().int().nullable(),
    maximum: z.number().int().nullable(),
    description: z.string(),
  })
  .strict();

export const HarnessInfoSchema = z
  .object({
    id: z.string(),
    display_name: z.string(),
    params: z.array(HarnessParamInfoSchema),
    supported_subject_kinds: z.array(z.string()),
    model_suggestions: z.array(z.string()),
    accepts_model: z.boolean(),
    cost_self_report: z.boolean(),
  })
  .strict();

export const HarnessCatalogSchema = z
  .object({
    schema_version: z.literal("1.0"),
    harnesses: z.array(HarnessInfoSchema),
  })
  .strict();

export type HarnessParamInfo = z.infer<typeof HarnessParamInfoSchema>;
export type HarnessInfo = z.infer<typeof HarnessInfoSchema>;
export type HarnessCatalog = z.infer<typeof HarnessCatalogSchema>;
