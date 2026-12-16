import type Database from "better-sqlite3";

// Trend query shared by the local and workspace trends routes. Mirrors
// SqliteStore.trend_series in src/micro_eval/store/sqlite_store.py
// (GRO-1284): breakpoints are judged per dimension when both neighbouring runs
// carry dimension digests, and fall back to the whole-run config hash when
// either run predates them.

type Db = InstanceType<typeof Database>;

export interface DriftDimensionChange {
  dimension: string;
  previous_digest: string;
  current_digest: string;
}

export interface TrendPoint {
  run_id: string;
  created_at: string;
  value: number | null;
  verdict: string | null;
  confidence: string | null;
  drift_break: boolean;
  drift_basis: "dimension" | "legacy" | null;
  previous_run_id: string | null;
  drift_dimensions: DriftDimensionChange[];
}

export interface TrendBreakpoint {
  run_id: string;
  previous_run_id: string | null;
  created_at: string;
  basis: "dimension" | "legacy" | null;
  dimensions: string[];
}

export interface TrendSeries {
  configuration_id: string;
  metric: string;
  points: TrendPoint[];
  drift_count: number;
  breakpoints: TrendBreakpoint[];
  dimension_breakpoints: Record<string, string[]>;
}

const DIMENSION_ORDER = ["harness", "model", "params", "subject", "environment"];

function dimensionRank(dimension: string): number {
  const index = DIMENSION_ORDER.indexOf(dimension);
  return index === -1 ? DIMENSION_ORDER.length : index;
}

export function queryTrend(
  db: Db,
  configurationId: string,
  metric: string,
  limit: number,
): TrendSeries {
  const metricColumn =
    metric === "mean_latency_ms"
      ? "rc.mean_latency_ms"
      : metric === "total_cost_amount"
        ? "rc.total_cost_amount"
        : "rc.pass_rate";

  const rows = db
    .prepare(
      `SELECT r.run_id, r.created_at, r.verdict, r.confidence, r.config_hash,
              ${metricColumn} as value
       FROM run_configurations rc
       JOIN runs r ON rc.run_id = r.run_id
       WHERE rc.configuration_id = ?
       ORDER BY r.created_at ASC, r.run_id ASC
       LIMIT ?`,
    )
    .all(configurationId, limit) as Array<{
    run_id: string;
    created_at: string;
    verdict: string | null;
    confidence: string | null;
    config_hash: string;
    value: number | null;
  }>;

  // An index written before schema v2 has neither table; every point then
  // takes the legacy comparison.
  const withDimensions = new Set<string>();
  const driftByRun = new Map<string, DriftDimensionChange[]>();
  try {
    const dimensionRows = db
      .prepare(
        "SELECT DISTINCT run_id FROM run_configuration_dimensions WHERE configuration_id = ?",
      )
      .all(configurationId) as Array<{ run_id: string }>;
    for (const row of dimensionRows) withDimensions.add(row.run_id);
    const driftRows = db
      .prepare(
        `SELECT run_id, dimension, previous_digest, current_digest
         FROM dimension_drift WHERE configuration_id = ?`,
      )
      .all(configurationId) as Array<DriftDimensionChange & { run_id: string }>;
    for (const row of driftRows) {
      const list = driftByRun.get(row.run_id) ?? [];
      list.push({
        dimension: row.dimension,
        previous_digest: row.previous_digest,
        current_digest: row.current_digest,
      });
      driftByRun.set(row.run_id, list);
    }
  } catch {
    withDimensions.clear();
    driftByRun.clear();
  }

  let prevHash: string | null = null;
  let prevRunId: string | null = null;
  const points: TrendPoint[] = rows.map((row) => {
    let basis: TrendPoint["drift_basis"] = null;
    let dimensions: DriftDimensionChange[] = [];
    let driftBreak = false;
    if (prevRunId !== null) {
      if (withDimensions.has(prevRunId) && withDimensions.has(row.run_id)) {
        basis = "dimension";
        dimensions = [...(driftByRun.get(row.run_id) ?? [])].sort(
          (a, b) => dimensionRank(a.dimension) - dimensionRank(b.dimension),
        );
        driftBreak = dimensions.length > 0;
      } else {
        basis = "legacy";
        driftBreak = row.config_hash !== prevHash;
      }
    }
    const point: TrendPoint = {
      run_id: row.run_id,
      created_at: row.created_at,
      value: row.value,
      verdict: row.verdict,
      confidence: row.confidence,
      drift_break: driftBreak,
      drift_basis: basis,
      previous_run_id: prevRunId,
      drift_dimensions: dimensions,
    };
    prevHash = row.config_hash;
    prevRunId = row.run_id;
    return point;
  });

  const breakpoints: TrendBreakpoint[] = [];
  const dimensionBreakpoints: Record<string, string[]> = Object.create(null);
  for (const point of points) {
    if (!point.drift_break) continue;
    const names = point.drift_dimensions.map((change) => change.dimension);
    breakpoints.push({
      run_id: point.run_id,
      previous_run_id: point.previous_run_id,
      created_at: point.created_at,
      basis: point.drift_basis,
      dimensions: names,
    });
    for (const name of names) {
      (dimensionBreakpoints[name] ??= []).push(point.run_id);
    }
  }

  return {
    configuration_id: configurationId,
    metric,
    points,
    drift_count: breakpoints.length,
    breakpoints,
    dimension_breakpoints: { ...dimensionBreakpoints },
  };
}
