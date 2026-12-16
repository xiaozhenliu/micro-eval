import { describe, expect, it } from "vitest";
import { invalidEntriesReason } from "./workspace-setup";

describe("invalidEntriesReason", () => {
  it("returns undefined when nothing is invalid", () => {
    expect(invalidEntriesReason({ invalidConfigurations: 0, invalidTasks: 0 })).toBeUndefined();
  });
  it("points configuration errors at the Advanced tab", () => {
    expect(invalidEntriesReason({ invalidConfigurations: 2, invalidTasks: 0 })).toBe(
      "Fix 2 invalid configurations in the Advanced tab first",
    );
  });
  it("points task file errors at the Tasks tab", () => {
    expect(invalidEntriesReason({ invalidConfigurations: 0, invalidTasks: 1 })).toBe(
      "Fix 1 invalid task file in the Tasks tab first",
    );
  });
  it("names both tabs when both kinds are invalid", () => {
    expect(invalidEntriesReason({ invalidConfigurations: 1, invalidTasks: 3 })).toBe(
      "Fix 1 invalid configuration in the Advanced tab and 3 invalid task files in the Tasks tab first",
    );
  });
});
