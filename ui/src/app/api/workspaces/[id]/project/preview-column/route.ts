/**
 * POST /api/workspaces/[id]/project/preview-column (GRO-1297): previews the
 * stored eval.yaml with one column replaced or appended. The body is
 * `{editing_id: string | null, configuration?: object, defaults_environment?:
 * object | null}` (GRO-1298 added the optional project environment, previewed
 * while unsaved); the CLI builds the
 * would-be document from the stored file (project settings and stored secret
 * values never reach the browser), validates it and returns the preview plus
 * `edited_index` and `configuration_ids` (zod validated). Server mode only.
 * A document with errors is still a successful preview: 200 with `valid: false`.
 */
import { NextResponse } from "next/server";
import { isServerMode } from "@/lib/server-mode";
import { resolveWorkspacePath } from "@/lib/workspace-api";
import { sanitizeErrorDetail, validateWriteRequest } from "@/lib/server-validation";
import { MAX_PREVIEW_BYTES, PreviewApiError, readBoundedText, runColumnPreview } from "@/lib/preview-api";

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
    return NextResponse.json({ error: "request too large (max 1 MiB)" }, { status: 413, headers: NO_STORE });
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
    const preview = await runColumnPreview(wsPath, text);
    return NextResponse.json(preview, { status: 200, headers: NO_STORE });
  } catch (err) {
    if (err instanceof PreviewApiError) {
      return NextResponse.json({ error: err.message }, { status: err.status, headers: NO_STORE });
    }
    const detail = sanitizeErrorDetail(err instanceof Error ? err.message : String(err));
    return NextResponse.json({ error: "failed to preview config", detail }, { status: 502, headers: NO_STORE });
  }
}
