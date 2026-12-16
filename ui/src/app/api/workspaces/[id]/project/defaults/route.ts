import { NextResponse } from "next/server";
import { isServerMode } from "@/lib/server-mode";
import { resolveWritableWorkspace } from "@/lib/workspace-write";
import { validateWriteRequest, sanitizeErrorDetail } from "@/lib/server-validation";
import { DefaultsInputSchema } from "@/lib/project-schema";
import { setDefaultsEnvironment, ProjectApiError } from "@/lib/project-api";
import { MAX_PREVIEW_BYTES, readBoundedText } from "@/lib/preview-api";

interface RouteContext {
  params: Promise<{ id: string }>;
}

/**
 * Set or remove the project-level environment (`defaults.environment`,
 * GRO-1298). The body is `{environment: object | null}`; the validated JSON
 * goes to `micro-eval config set-defaults-environment` over stdin only. The
 * CLI validates it with the loader's own model, keeps every other key of
 * eval.yaml as it is, and answers with the project draft.
 */
export async function PUT(request: Request, context: RouteContext) {
  if (!isServerMode()) return NextResponse.json({ error: "not found" }, { status: 404 });

  const validation = validateWriteRequest(request);
  if (validation instanceof NextResponse) return validation;
  const { member } = validation;

  const { id } = await context.params;
  const writable = resolveWritableWorkspace(id);
  if ("error" in writable) return NextResponse.json({ error: writable.error }, { status: writable.status });
  const { wsPath } = writable;

  // Same 1 MiB bound as every eval.yaml edit, checked before parsing.
  const text = await readBoundedText(request, MAX_PREVIEW_BYTES);
  if (text === null) return NextResponse.json({ error: "request too large (max 1 MiB)" }, { status: 413 });
  let body: unknown;
  try {
    body = JSON.parse(text);
  } catch {
    return NextResponse.json({ error: "invalid JSON body" }, { status: 400 });
  }

  const parsed = DefaultsInputSchema.safeParse(body);
  if (!parsed.success) {
    return NextResponse.json(
      {
        error: "invalid defaults",
        // Path + message only, and never the unknown key names: a key may be
        // any text the client sent, including a secret value.
        detail: parsed.error.issues
          .map((issue) => {
            const message = issue.code === "unrecognized_keys" ? "unknown key" : issue.message;
            return `${issue.path.join(".") || "body"}: ${message}`;
          })
          .join("; "),
      },
      { status: 400 },
    );
  }

  try {
    const draft = setDefaultsEnvironment(wsPath, parsed.data, member);
    return NextResponse.json(draft);
  } catch (err) {
    if (err instanceof ProjectApiError) {
      return NextResponse.json({ error: err.message }, { status: err.status });
    }
    const detail = sanitizeErrorDetail(err instanceof Error ? err.message : String(err));
    return NextResponse.json({ error: "failed to save defaults", detail }, { status: 502 });
  }
}
