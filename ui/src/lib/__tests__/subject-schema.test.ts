// @vitest-environment node
/**
 * GRO-1063 vitest contract for the subject listing schema (R10/R30):
 * - parses the cross-language golden `subject-listing.json`;
 * - rejects absolute/traversal relative paths, id/alias/path mismatch,
 *   extra fields (strict), bad digests, and unknown skip reasons.
 */

import { describe, it, expect } from "vitest";
import fs from "node:fs";
import path from "node:path";
import {
  SubjectListingSchema,
  SubjectEntrySchema,
  SubjectSkipSchema,
} from "../subject-schema";

const GOLDEN_PATH = path.resolve(
  __dirname,
  "../../../../tests/contract/golden/subject-listing.json",
);

function loadGolden(): unknown {
  return JSON.parse(fs.readFileSync(GOLDEN_PATH, "utf-8"));
}

const VALID_LISTING = {
  schema_version: "1.0",
  roots: [{ alias: "team", available: true, subject_count: 1, truncated: false }],
  subjects: [
    {
      id: "team:demo",
      alias: "team",
      relative_path: "demo",
      name: "demo",
      version: "1.2",
      digest: "a".repeat(64),
    },
  ],
  skipped: [],
  skipped_truncated: false,
  truncated: false,
};

describe("SubjectListingSchema golden contract", () => {
  it("parses the generated golden fixture", () => {
    const parsed = SubjectListingSchema.parse(loadGolden());
    expect(parsed.subjects).toHaveLength(2);
    expect(parsed.skipped[0].reason).toBe("symlink");
    expect(parsed.roots.map((r) => r.alias)).toEqual([
      "claude-user",
      "agents-user",
      "codex-user",
    ]);
  });

  it("accepts a well-formed listing", () => {
    expect(() => SubjectListingSchema.parse(VALID_LISTING)).not.toThrow();
  });

  it("rejects extra top-level fields (strict)", () => {
    expect(() =>
      SubjectListingSchema.parse({ ...VALID_LISTING, extra: true }),
    ).toThrow();
  });
});

describe("SubjectEntrySchema (R10 six fields)", () => {
  const valid = VALID_LISTING.subjects[0];

  it("rejects id that does not equal alias:relative_path", () => {
    expect(() => SubjectEntrySchema.parse({ ...valid, id: "team:other" })).toThrow();
  });

  it("rejects absolute or traversal relative paths", () => {
    for (const bad of ["/abs", "../up", "a/../b", "a//b", "a/./b", "a\\b", ""]) {
      expect(() =>
        SubjectEntrySchema.parse({ ...valid, relative_path: bad, id: `team:${bad}` }),
      ).toThrow();
    }
  });

  it("rejects bad digests, versions, names, and extra fields", () => {
    expect(() => SubjectEntrySchema.parse({ ...valid, digest: "XYZ" })).toThrow();
    expect(() => SubjectEntrySchema.parse({ ...valid, version: 1 })).toThrow();
    expect(() => SubjectEntrySchema.parse({ ...valid, name: "x".repeat(257) })).toThrow();
    expect(() => SubjectEntrySchema.parse({ ...valid, target: "/etc" })).toThrow();
  });

  it("counts name/version length in code points, not UTF-16 units", () => {
    // 129 emoji = 129 code points but 258 UTF-16 units: Python's len()
    // accepts it, so the schema must too (review round 4, finding 2).
    const emojiName = "😀".repeat(129);
    expect(() =>
      SubjectEntrySchema.parse({
        ...valid,
        name: emojiName,
        id: `team:${valid.relative_path}`,
      }),
    ).not.toThrow();
    expect(() =>
      SubjectEntrySchema.parse({
        ...valid,
        version: "🌟".repeat(128),
        name: emojiName,
        id: `team:${valid.relative_path}`,
      }),
    ).not.toThrow();
    // 257 code points is still rejected on both sides.
    expect(() =>
      SubjectEntrySchema.parse({ ...valid, name: "😀".repeat(257) }),
    ).toThrow();
  });

  it("counts relative_path length in code points too", () => {
    const emojiPath = "😀".repeat(600); // 600 code points, 1200 UTF-16 units
    expect(() =>
      SubjectEntrySchema.parse({
        ...valid,
        relative_path: emojiPath,
        id: `team:${emojiPath}`,
      }),
    ).not.toThrow();
    expect(() =>
      SubjectEntrySchema.parse({
        ...valid,
        relative_path: "😀".repeat(1025),
        id: `team:${"😀".repeat(1025)}`,
      }),
    ).toThrow();
  });
});

describe("SubjectSkipSchema (R30 three fields)", () => {
  const valid = { alias: "team", relative_path: "linked", reason: "symlink" as const };

  it("accepts every documented reason", () => {
    for (const reason of [
      "symlink",
      "reserved_name",
      "too_large",
      "too_many_entries",
      "invalid_skill_md",
      "unreadable",
      "redacted",
    ]) {
      expect(() => SubjectSkipSchema.parse({ ...valid, reason })).not.toThrow();
    }
  });

  it("rejects unknown reasons, targets, and absolute paths", () => {
    expect(() => SubjectSkipSchema.parse({ ...valid, reason: "not_found" })).toThrow();
    expect(() => SubjectSkipSchema.parse({ ...valid, target: "/etc" })).toThrow();
    expect(() =>
      SubjectSkipSchema.parse({ ...valid, relative_path: "/abs/link" }),
    ).toThrow();
  });
});

describe("SubjectListingSchema root cap (aligned with Python registration)", () => {
  it("accepts 64 root statuses and rejects 65", () => {
    const rootStatus = (i: number) => ({
      alias: `r${String(i).padStart(2, "0")}`,
      available: true,
      subject_count: 0,
      truncated: false,
    });
    const withRoots = (n: number) => ({
      ...VALID_LISTING,
      subjects: [],
      roots: Array.from({ length: n }, (_, i) => rootStatus(i)),
    });
    expect(() => SubjectListingSchema.parse(withRoots(64))).not.toThrow();
    expect(() => SubjectListingSchema.parse(withRoots(65))).toThrow();
  });
});
