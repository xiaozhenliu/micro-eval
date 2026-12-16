import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { collectProjectTags } from "../known-tags";

function runJson(tags: string[]): string {
  return JSON.stringify({ evaluations: [{ evaluator_type: "human", failure_tags: tags }] });
}

describe("collectProjectTags", () => {
  const roots: string[] = [];
  afterEach(() => {
    for (const root of roots.splice(0)) fs.rmSync(root, { recursive: true, force: true });
  });

  it("reads real run.json files and ignores symlinked ones that point outside", () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "known-tags-"));
    roots.push(root);
    const runsDir = path.join(root, "runs");
    fs.mkdirSync(path.join(runsDir, "run-a"), { recursive: true });
    fs.writeFileSync(path.join(runsDir, "run-a", "run.json"), runJson(["inside-tag"]));

    const outside = path.join(root, "outside.json");
    fs.writeFileSync(outside, runJson(["outside-canary"]));
    fs.mkdirSync(path.join(runsDir, "run-b"));
    fs.symlinkSync(outside, path.join(runsDir, "run-b", "run.json"));

    expect(collectProjectTags(runsDir)).toEqual(["inside-tag"]);
  });
});
