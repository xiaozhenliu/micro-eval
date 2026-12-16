import Link from "next/link";
import { BlindCompare } from "@/components/BlindCompare";

interface PageProps {
  params: Promise<{ id: string; runId: string }>;
}

/**
 * Server component shell for the blind compare page (I9.1 step 5). It reads
 * nothing from disk: only the ids travel through the RSC payload and the
 * client component talks to the pairwise API (plan section 7).
 *
 * GRO-1066 (R20): the "advanced" link renders only after the reveal (the
 * BlindCompare slot), and it opens the generated workspace's existing
 * configuration form — not the "Advanced" YAML tab — so a quick compare
 * project can be edited like any other project. It deliberately targets
 * `?tab=configurations` because the config page's "Advanced" tab is the raw
 * YAML editor.
 */
export default async function WorkspaceRunComparePage({ params }: PageProps) {
  const { id, runId } = await params;
  return (
    <BlindCompare
      workspaceId={id}
      runId={runId}
      advancedSlot={
        <div className="space-y-1">
          <Link
            href={`/workspace/${id}/config?tab=configurations`}
            className="text-blue-400 hover:underline"
          >
            Edit as full project
          </Link>
          <p className="text-xs text-neutral-500">
            Opens the generated eval.yaml in the configuration form.
          </p>
        </div>
      }
    />
  );
}
