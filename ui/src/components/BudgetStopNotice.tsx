import type { Run } from "@/lib/schema";
import { budgetStop } from "@/lib/budget";

/** Legacy-route notice for a run stopped by `budget_usd` (English-only like its page). */
export function BudgetStopNotice({ run }: { run: Run }) {
  const stop = budgetStop(run);
  if (!stop) return null;
  return (
    <section className="border border-amber-500/30 bg-amber-500/10 rounded-lg p-4 mb-6" data-testid="budget-stop">
      <h3 className="font-semibold text-amber-200 mb-1">
        Stopped: budget reached{stop.budgetUsd != null && ` ($${stop.budgetUsd.toFixed(2)})`}
      </h3>
      <p className="text-sm text-amber-100/90">
        {stop.notExecuted.length}/{stop.total} cells not executed
      </p>
      {stop.notExecuted.length > 0 && (
        <details className="mt-2 text-sm text-amber-100/90">
          <summary className="cursor-pointer">Not executed cells</summary>
          <ul className="mt-1 space-y-1 font-mono text-xs">
            {stop.notExecuted.map((cell) => (
              <li key={cell}>{cell}</li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
