/**
 * GET /api/quick-compare/limits (Team Server only, GRO-1237): the read-only
 * tool tier cap the server was started with. It exists so the form can
 * disable options above the cap; the cap itself is enforced server-side on
 * every POST. No request input is read, and the body carries only
 * {schema_version, max_tools}.
 */
import { NextResponse } from "next/server";
import { isServerMode } from "@/lib/server-mode";
import { readQuickCompareLimits } from "@/lib/quick-compare-api";

export async function GET() {
  if (!isServerMode()) {
    return NextResponse.json({ error: "not found" }, { status: 404 });
  }
  try {
    return NextResponse.json(readQuickCompareLimits(), {
      status: 200,
      headers: { "Cache-Control": "no-store" },
    });
  } catch {
    // Fixed message: CLI stderr and parse detail never leave the process.
    return NextResponse.json(
      { error: "quick compare limits unavailable" },
      { status: 502, headers: { "Cache-Control": "no-store" } },
    );
  }
}
