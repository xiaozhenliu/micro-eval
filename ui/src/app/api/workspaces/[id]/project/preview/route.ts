/**
 * POST /api/workspaces/[id]/project/preview (GRO-1293): previews a
 * configuration draft (an eval.yaml document as JSON) without saving it. The
 * CLI derives each column's argv, validates the draft and reports the
 * dimensions that differ from the baseline column; this route only
 * forwards the draft over stdin and returns the CLI result as-is (zod
 * validated). Server mode only, like the other project routes. A draft with
 * errors is still a successful preview: 200 with `valid: false`.
 */
import { NextResponse } from "next/server";
import { isServerMode } from "@/lib/server-mode";
import { resolveWorkspacePath } from "@/lib/workspace-api";
import { sanitizeErrorDetail, validateWriteRequest } from "@/lib/server-validation";
import { MAX_PREVIEW_BYTES, PreviewApiError, readBoundedText, runConfigPreview } from "@/lib/preview-api";

interface RouteContext {
  params: Promise<{ id: string }>;
}

const NO_STORE = { "Cache-Control": "no-store" };

export async function POST(request: Request, context: RouteContext) {
  if (!isServerMode()) return NextResponse.json({ error: "not found" }, { status: 404 });

  // The preview writes nothing, but it takes the same header gate as the
  // write routes: a custom header makes a cross-site form post impossible.
  const validation = validateWriteRequest(request);
  if (validation instanceof NextResponse) return validation;

  const { id } = await context.params;
  const wsPath = resolveWorkspacePath(id);
  if (!wsPath) return NextResponse.json({ error: "workspace not found" }, { status: 404 });

  const text = await readBoundedText(request, MAX_PREVIEW_BYTES);
  if (text === null) {
    return NextResponse.json({ error: "draft too large (max 1 MiB)" }, { status: 413, headers: NO_STORE });
  }
  let body: unknown;
  try {
    body = JSON.parse(text);
  } catch {
    return NextResponse.json({ error: "invalid JSON body" }, { status: 400, headers: NO_STORE });
  }
  if (body === null || typeof body !== "object" || Array.isArray(body)) {
    return NextResponse.json({ error: "body must be a JSON object" }, { status: 400, headers: NO_STORE });
  }

  try {
    const preview = await runConfigPreview(wsPath, text);
    return NextResponse.json(preview, { status: 200, headers: NO_STORE });
  } catch (err) {
    if (err instanceof PreviewApiError) {
      return NextResponse.json({ error: err.message }, { status: err.status, headers: NO_STORE });
    }
    const detail = sanitizeErrorDetail(err instanceof Error ? err.message : String(err));
    return NextResponse.json({ error: "failed to preview config", detail }, { status: 502, headers: NO_STORE });
  }
}
