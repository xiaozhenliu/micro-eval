/**
 * GET /api/harnesses (GRO-1285): the read-only harness catalog, available in
 * local mode and server mode. The data comes from the Python CLI; the route
 * adds nothing and takes no input. The catalog holds only ids, display names,
 * parameter tables, supported subject kinds, model suggestions and capability
 * flags, and the strict schema rejects any other field.
 */
import { NextResponse } from "next/server";
import { listHarnesses } from "@/lib/harness-api";
import { extractCliError } from "@/lib/project-api";
import { redactDeclaredSecrets, sanitizeErrorDetail } from "@/lib/server-validation";
import type { HarnessCatalog } from "@/lib/harness-schema";

export async function GET() {
  let catalog: HarnessCatalog;
  try {
    catalog = listHarnesses();
  } catch (err) {
    // A payload that fails the strict schema (or JSON parsing) is an
    // engine/CLI contract break: a fixed message, never the parse detail.
    if (err instanceof Error && (err.name === "ZodError" || err instanceof SyntaxError)) {
      return NextResponse.json(
        { error: "harness catalog unavailable" },
        { status: 502, headers: { "Cache-Control": "no-store" } },
      );
    }
    const failure = err as { stderr?: string | Buffer; status?: number | null };
    const stderr =
      failure.stderr !== undefined
        ? String(failure.stderr)
        : err instanceof Error
          ? err.message
          : String(err);
    const { message } = extractCliError(stderr, failure.status ?? null);
    return NextResponse.json(
      { error: redactDeclaredSecrets(sanitizeErrorDetail(message)) },
      { status: 502, headers: { "Cache-Control": "no-store" } },
    );
  }
  return NextResponse.json(catalog, { status: 200, headers: { "Cache-Control": "no-store" } });
}
