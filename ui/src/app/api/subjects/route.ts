/**
 * GET /api/subjects (Team Server only, GRO-1063): the read-only selectable
 * subject list. Non-server mode answers 404 like every other server-only GET
 * route. No request input exists — the CLI argv is fixed in subject-api.ts —
 * and every string field passes declared-secret redaction once more as
 * defense in depth before it leaves the process.
 */
import { NextResponse } from "next/server";
import { isServerMode } from "@/lib/server-mode";
import { listSubjects } from "@/lib/subject-api";
import { extractCliError } from "@/lib/project-api";
import { redactDeclaredSecrets, sanitizeErrorDetail } from "@/lib/server-validation";
import type { SubjectListing } from "@/lib/subject-schema";

function redactListing(listing: SubjectListing): SubjectListing {
  // Every string field passes declared-secret redaction (the CLI already
  // redacts them; this is the defense-in-depth pass), with id rebuilt from
  // the redacted parts so the id === alias:relative_path invariant survives.
  return {
    ...listing,
    roots: listing.roots.map((status) => ({
      ...status,
      alias: redactDeclaredSecrets(status.alias),
    })),
    subjects: listing.subjects.map((entry) => {
      const relativePath = redactDeclaredSecrets(entry.relative_path);
      const alias = redactDeclaredSecrets(entry.alias);
      return {
        ...entry,
        alias,
        relative_path: relativePath,
        id: `${alias}:${relativePath}`,
        name: redactDeclaredSecrets(entry.name),
        version: entry.version === null ? null : redactDeclaredSecrets(entry.version),
      };
    }),
    skipped: listing.skipped.map((skip) => ({
      ...skip,
      alias: redactDeclaredSecrets(skip.alias),
      relative_path: redactDeclaredSecrets(skip.relative_path),
    })),
  };
}

export async function GET() {
  if (!isServerMode()) {
    return NextResponse.json({ error: "not found" }, { status: 404 });
  }
  let listing: SubjectListing;
  try {
    listing = listSubjects();
  } catch (err) {
    // A stdout payload that fails the strict schema (or JSON parsing) is an
    // engine/CLI contract break: a fixed message, never the parse detail.
    if (err instanceof Error && (err.name === "ZodError" || err instanceof SyntaxError)) {
      return NextResponse.json(
        { error: "subject list unavailable" },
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
    // Every CLI refusal (validation or internal) maps to 502: the browser
    // sent nothing that could fix it, and a raw traceback never leaves the
    // process (extractCliError falls back to a fixed message).
    return NextResponse.json(
      { error: redactDeclaredSecrets(sanitizeErrorDetail(message)) },
      { status: 502, headers: { "Cache-Control": "no-store" } },
    );
  }
  return NextResponse.json(redactListing(listing), {
    status: 200,
    headers: { "Cache-Control": "no-store" },
  });
}
