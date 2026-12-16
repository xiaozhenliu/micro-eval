import { NextResponse } from "next/server";
import path from "node:path";
import Database from "better-sqlite3";
import { queryTrend, type TrendSeries } from "@/lib/trends";
import { getProjectRoot } from "@/lib/api";

export async function GET(request: Request) {
  const { searchParams } = new URL(request.url);
  const configId = searchParams.get("configuration_id");
  const metric = searchParams.get("metric") || "pass_rate";
  const limit = parseInt(searchParams.get("limit") || "50", 10);

  const dbPath = path.join(getProjectRoot(), ".micro-eval", "index.db");

  let db: InstanceType<typeof Database>;
  try {
    db = new Database(dbPath, { readonly: true });
  } catch {
    return NextResponse.json(
      { error: "No trend data available. Run evaluations first." },
      { status: 404 },
    );
  }

  try {
    if (configId) {
      const series = queryTrend(db, configId, metric, limit);
      return NextResponse.json(series);
    }

    const rows = db
      .prepare(
        "SELECT DISTINCT configuration_id FROM run_configurations ORDER BY configuration_id",
      )
      .all() as Array<{ configuration_id: string }>;

    const trends: TrendSeries[] = rows.map((row) =>
      queryTrend(db, row.configuration_id, metric, limit),
    );
    return NextResponse.json(trends);
  } finally {
    db.close();
  }
}
