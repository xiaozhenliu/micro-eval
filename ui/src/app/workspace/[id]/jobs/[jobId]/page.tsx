import Link from "next/link";
import { notFound } from "next/navigation";
import { isServerMode } from "@/lib/server-mode";
import { readWorkspaceMeta } from "@/lib/workspace-api";
import { safeJobId } from "@/lib/server-validation";
import { parseJobRedirect } from "@/lib/job-redirect";
import { JobStatus } from "@/components/JobStatus";

interface PageProps {
  params: Promise<{ id: string; jobId: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}

/**
 * Landing page after "Enqueue Run" (GRO-556). The job id is validated with
 * the same `safeJobId` rule the API uses; everything else is fetched by the
 * client component so the page reflects live queue state.
 *
 * GRO-1066 (R20): `?then=compare` — set only by the quick compare form —
 * makes the finished job land on the blind side-by-side page. The value is
 * whitelisted by `parseJobRedirect`; any other query value keeps the
 * default run-page behavior.
 */
export default async function WorkspaceJobPage({ params, searchParams }: PageProps) {
  if (!isServerMode()) notFound();

  const { id, jobId } = await params;
  const meta = readWorkspaceMeta(id);
  if (!meta) notFound();
  if (!safeJobId(jobId)) notFound();
  const query = await searchParams;
  const redirectTo = parseJobRedirect(query.then);

  return (
    <div className="space-y-6">
      <div>
        <Link href={`/workspace/${id}`} className="text-sm text-blue-400 hover:underline">
          ← {meta.name}
        </Link>
        <h2 className="mt-2 text-xl font-semibold">Run job</h2>
        <p className="mt-1 text-sm text-neutral-400">
          {redirectTo === "compare"
            ? "Waiting for the queue worker. You will be taken to the blind comparison when it finishes."
            : "Waiting for the queue worker. You will be taken to the run page when it finishes."}
        </p>
      </div>

      <JobStatus workspaceId={id} jobId={jobId} redirectTo={redirectTo} />
    </div>
  );
}
