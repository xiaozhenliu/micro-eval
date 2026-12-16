import { effectiveComparability, type Comparability, type Run } from "@/lib/schema";

// Plain-language names for the comparability dimensions (spec section 7).
const DIMENSION_LABELS: Record<string, string> = {
  harness: "harness",
  model: "model",
  params: "parameters",
  agent: "agent (harness, model and parameters)",
  subject: "subject (skill)",
  environment: "environment",
};

function dimensionLabel(name: string): string {
  return DIMENSION_LABELS[name] ?? name;
}

/** Which dimensions differ between the two columns, and why not to conclude. */
export function ComparabilityNotice({ comparability }: { comparability: Comparability | null | undefined }) {
  if (!comparability) return null;
  const differing = comparability.differing_dimensions;
  let body: string;
  if (comparability.status === "legacy") {
    body = "This run was planned before per-dimension comparability existed, so only the same-start checks applied.";
  } else if (comparability.status === "not_comparable") {
    body =
      `The two columns differ in ${differing.length} dimensions (${differing.map(dimensionLabel).join(", ")}). ` +
      "A result difference cannot be attributed to one of them. Change one dimension at a time, " +
      "or list them in evaluation.tested_dimensions if the multi-dimension comparison is intentional.";
  } else if (differing.length === 0) {
    body = "No configuration dimension differs; any difference reflects run-to-run variance.";
  } else if (differing.length === 1) {
    body = `The two columns differ in one dimension: ${dimensionLabel(differing[0])}.`;
  } else {
    body =
      `The two columns differ in ${differing.map(dimensionLabel).join(", ")}; ` +
      "this multi-dimension comparison is declared in evaluation.tested_dimensions.";
  }
  const tone = comparability.status === "not_comparable" ? "text-red-300" : "text-neutral-300";
  return (
    <div className="mt-4 rounded border border-neutral-800 p-3 text-sm" data-testid="comparability-notice" data-status={comparability.status}>
      <div className="text-xs text-neutral-400 mb-1" title="Which configuration dimensions differ between baseline and candidate">
        Differing dimensions
      </div>
      <p className={tone}>{body}</p>
      {comparability.status !== "legacy" && differing.length > 0 && (
        <ul className="mt-2 flex flex-wrap gap-2" data-testid="differing-dimensions">
          {differing.map((name) => (
            <li key={name} className="rounded bg-neutral-800 px-2 py-0.5 font-mono text-xs">
              {name}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function DecisionSummary({ run }: { run: Run }) {
  const decision = run.decision;
  const stats = decision?.aggregation.per_configuration ?? {};
  return (
    <section className="bg-neutral-900 border border-neutral-800 rounded-lg p-4 mb-6">
      <div className="flex flex-wrap gap-4 items-center justify-between">
        <div>
          <p className="text-xs text-neutral-400 mb-1" title="Overall verdict for this run — based on evidence, comparability, and statistical confidence">Decision</p>
          <h3 className="text-lg font-semibold">{decision?.verdict ?? "inconclusive"}</h3>
        </div>
        <div>
          <p className="text-xs text-neutral-400 mb-1" title="Statistical confidence level of the verdict">Confidence</p>
          <p>{decision?.confidence ?? "low"}</p>
        </div>
        <div>
          <p className="text-xs text-neutral-400 mb-1" title="Number of evidence items backing this decision">Evidence refs</p>
          <p>{decision?.evidence_refs.length ?? 0}</p>
        </div>
        <div>
          <p className="text-xs text-neutral-400 mb-1" title="Identifier for the decision report that produced this verdict">Decision report</p>
          <p className="font-mono text-xs">{decision?.decision_report_id ? decision.decision_report_id.split("::").slice(-1)[0] : "embedded"}</p>
        </div>
        <div>
          <p className="text-xs text-neutral-400 mb-1" title="Fingerprint of replay-affecting inputs; equal digests mean comparable runs">Replay digest</p>
          <p className="font-mono text-xs">{run.replay_canonical?.digest.slice(0, 12) ?? "missing"}</p>
        </div>
      </div>
      {Object.keys(stats).length > 0 && (
        <div className="mt-4 grid gap-2 md:grid-cols-2">
          {Object.entries(stats).map(([configuration, row]) => (
            <div key={configuration} className="rounded border border-neutral-800 p-3 text-sm">
              <div className="font-mono text-xs text-neutral-300">{configuration}</div>
              <div className="mt-1 text-neutral-400">
                pass {formatRate(row.pass_rate)} · n={row.n_cells} · latency {formatMs(row.mean_latency_ms)}
                {row.caveats.includes("low_sample") && (
                  <span
                    className="text-amber-300"
                    title="Fewer than 3 repetitions — treat differences as noise until rerun"
                  >
                    {" "}
                    · low sample
                  </span>
                )}
              </div>
              {!hasOnlyPassAt1(row.pass_at_k) && (
                <div className="mt-1 text-xs text-neutral-500">pass@k {formatPassAtK(row.pass_at_k)}</div>
              )}
            </div>
          ))}
        </div>
      )}
      {decision?.comparison && (
        <div className="mt-4 rounded border border-neutral-800 p-3 text-sm">
          <div className="font-medium">
            {decision.comparison.candidate_configuration_id} relative to {decision.comparison.baseline_configuration_id}
          </div>
          <div className="mt-1 text-xs text-neutral-400">
            threshold {Math.round(decision.comparison.decision_threshold * 100)} percentage points
          </div>
          <div className="mt-2 space-y-1">
            {decision.comparison.tasks.map((task) => (
              <div key={task.task_id} className="flex flex-wrap gap-x-3 gap-y-1 text-neutral-300">
                <span className="font-mono">{task.task_id}</span>
                <span>{task.direction}</span>
                <span>delta {task.delta >= 0 ? "+" : ""}{Math.round(task.delta * 100)}pp</span>
                <span>n={task.baseline_sample_count}/{task.candidate_sample_count}</span>
                {task.caveats.includes("low_sample") && <span className="text-amber-300">low sample</span>}
              </div>
            ))}
          </div>
        </div>
      )}
      <ComparabilityNotice comparability={effectiveComparability(run)} />
      {decision?.recommended_action && (
        <p className="mt-3 text-sm text-neutral-300">{decision.recommended_action}</p>
      )}
    </section>
  );
}

function formatRate(value: number | null): string {
  return value == null ? "--" : `${Math.round(value * 100)}%`;
}

function formatMs(value: number | null): string {
  return value == null ? "--" : `${(value / 1000).toFixed(2)}s`;
}

function formatPassAtK(value: Record<string, number> | null): string {
  if (!value) return "--";
  return Object.entries(value)
    .sort(([a], [b]) => Number(a) - Number(b))
    .map(([k, v]) => `@${k} ${Math.round(v * 100)}%`)
    .join(", ");
}

function hasOnlyPassAt1(value: Record<string, number> | null): boolean {
  if (!value) return false;
  const keys = Object.keys(value);
  return keys.length === 1 && keys[0] === "1";
}
