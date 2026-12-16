export interface InvalidEntryCounts {
  /** Configuration entries in eval.yaml that fail validation (fixed in the Advanced tab). */
  invalidConfigurations: number;
  /** Task files that fail to parse (listed and deletable in the Tasks tab). */
  invalidTasks: number;
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** Enqueue-disabled reason pointing at the tab that fixes each kind of invalid entry. */
export function invalidEntriesReason({ invalidConfigurations, invalidTasks }: InvalidEntryCounts): string | undefined {
  const configs = plural(invalidConfigurations, "invalid configuration", "invalid configurations");
  const tasks = plural(invalidTasks, "invalid task file", "invalid task files");
  if (invalidConfigurations > 0 && invalidTasks > 0) {
    return `Fix ${configs} in the Advanced tab and ${tasks} in the Tasks tab first`;
  }
  if (invalidConfigurations > 0) return `Fix ${configs} in the Advanced tab first`;
  if (invalidTasks > 0) return `Fix ${tasks} in the Tasks tab first`;
  return undefined;
}
