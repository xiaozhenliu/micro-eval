import type { CostMetric, DecisionReport } from "@/lib/schema";
import {
  NOMINAL_COST_LABEL,
  NOMINAL_COST_TITLE,
  formatCostTotal,
  isNominalCostReporter,
} from "@/lib/cost";

export function CostPanel({ decision }: { decision: DecisionReport | null }) {
  const rows = Object.entries(decision?.aggregation.per_configuration ?? {});
  const runTotal = rows.length > 1 ? decision?.aggregation.total_cost ?? null : null;
  return (
    <section className="border border-neutral-800 rounded-lg bg-neutral-950 p-4">
      <h3 className="text-base font-semibold mb-3">Cost and latency</h3>
      {rows.length === 0 ? (
        <p className="text-sm text-neutral-500">No aggregation data.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-neutral-800 text-left text-neutral-400">
                <th className="pb-2 pr-4 font-medium">Configuration</th>
                <th className="pb-2 pr-4 font-medium">Cost</th>
                <th className="pb-2 pr-4 font-medium">Source</th>
                <th className="pb-2 pr-4 font-medium">Mean latency</th>
                <th className="pb-2 pr-4 font-medium">Median latency</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(([configuration, stats]) => (
                <tr key={configuration} className="border-b border-neutral-800/50">
                  <td className="py-2 pr-4 font-mono text-xs">{configuration}</td>
                  <td className="py-2 pr-4">
                    {formatCostTotal(stats.total_cost)}
                    <NominalNote cost={stats.total_cost} />
                  </td>
                  <td className="py-2 pr-4 text-neutral-400">{stats.total_cost?.source ?? "unavailable"}</td>
                  <td className="py-2 pr-4">{formatMs(stats.mean_latency_ms)}</td>
                  <td className="py-2 pr-4">{formatMs(stats.median_latency_ms)}</td>
                </tr>
              ))}
            </tbody>
            {runTotal && (
              <tfoot>
                <tr data-testid="run-cost-total">
                  <td className="pt-2 pr-4 text-neutral-400">Run total</td>
                  <td className="pt-2 pr-4">
                    {formatCostTotal(runTotal)}
                    <NominalNote cost={runTotal} />
                  </td>
                  <td className="pt-2 pr-4 text-neutral-400">{runTotal.source}</td>
                  <td colSpan={2} />
                </tr>
              </tfoot>
            )}
          </table>
        </div>
      )}
    </section>
  );
}

function NominalNote({ cost }: { cost: CostMetric | null | undefined }) {
  if (!cost || cost.amount === null || !isNominalCostReporter(cost.reporter)) return null;
  return (
    <span className="ml-2 text-neutral-400" title={NOMINAL_COST_TITLE} data-testid="nominal-cost-note">
      {NOMINAL_COST_LABEL}
    </span>
  );
}

function formatMs(value: number | null): string {
  return value == null ? "--" : `${(value / 1000).toFixed(2)}s`;
}
