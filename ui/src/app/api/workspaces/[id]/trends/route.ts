import path from "node:path";
import { NextResponse } from "next/server";
import Database from "better-sqlite3";
import { queryTrend, type TrendSeries } from "@/lib/trends";
import { isServerMode } from "@/lib/server-mode";
import { resolveWorkspacePath } from "@/lib/workspace-api";

interface RouteContext {
  params: Promise<{ id: string }>;
}

export async function GET(request: Request, context: RouteContext) {
  if (!isServerMode()) return NextResponse.json({ error: "not found" }, { status: 404 });

  const { id } = await context.params;
  const wsPath = resolveWorkspacePath(id);
  if (!wsPath) return NextResponse.json({ error: "workspace not found" }, { status: 404 });

  const { searchParams } = new URL(request.url);
  const configId = searchParams.get("configuration_id");
  const metric = searchParams.get("metric") || "pass_rate";
  const limit = Math.min(parseInt(searchParams.get("limit") || "50", 10), 200);

  const dbPath = path.join(wsPath, ".micro-eval", "index.db");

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
