/**
 * POST /api/quick-compare (Team Server only, GRO-1064): create the
 * quick-compare workspace and enqueue it in one CLI call. The route sits
 * outside /api/workspaces so it never collides with the `[id]` dynamic
 * segment. It reads no files and accepts no path-ish input; subject ids are
 * re-validated against the server roots by the CLI. Blind identities stay
 * hidden in this step (GRO-1065 owns the pairing page): only
 * workspace_id/job_id/status/position are returned.
 */
import { NextResponse } from "next/server";
import { z } from "zod";
import { isServerMode } from "@/lib/server-mode";
import { validateWriteRequest } from "@/lib/server-validation";
import { QuickCompareApiError, runQuickCompare } from "@/lib/quick-compare-api";
import { hasFloatRepetitionsLiteral } from "@/lib/quick-compare";

export async function POST(request: Request) {
  if (!isServerMode()) return NextResponse.json({ error: "not found" }, { status: 404 });

  const validation = validateWriteRequest(request);
  if (validation instanceof NextResponse) return validation;
  const { member } = validation;

  // Read the raw text first: JSON.parse turns the number literal 3.0 into
  // the plain value 3, so the float spelling must be checked lexically
  // before parsing (adversarial review finding 1; plan §3.3 float refusal).
  let raw: string;
  try {
    raw = await request.text();
  } catch {
    return NextResponse.json({ error: "invalid JSON body" }, { status: 400 });
  }
  if (hasFloatRepetitionsLiteral(raw)) {
    return NextResponse.json(
      { error: "repetitions must be the integer 1 or 3" },
      { status: 400 },
    );
  }
  let body: unknown;
  try {
    body = JSON.parse(raw);
  } catch {
    return NextResponse.json({ error: "invalid JSON body" }, { status: 400 });
  }

  try {
    const result = runQuickCompare(member, body);
    return NextResponse.json(
      {
        workspace_id: result.workspace_id,
        job_id: result.job_id,
        status: result.status,
        position: result.position,
      },
      { status: 201 },
    );
  } catch (err) {
    if (err instanceof QuickCompareApiError) {
      const payload: Record<string, unknown> = { error: err.message };
      if (err.detail !== null) payload.detail = err.detail;
      if (err.workspaceId !== null) payload.workspace_id = err.workspaceId;
      return NextResponse.json(payload, { status: err.status });
    }
    if (err instanceof z.ZodError) {
      // The strict request schema (extra keys, repetitions outside 1|3,
      // project: ids, both-none) — surface the first issue without zod's
      // full dump.
      const first = err.issues[0];
      const message = first?.message ?? "invalid request body";
      return NextResponse.json({ error: message }, { status: 400 });
    }
    return NextResponse.json({ error: "quick compare failed" }, { status: 502 });
  }
}
