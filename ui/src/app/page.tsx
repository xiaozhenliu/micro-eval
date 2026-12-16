import Link from "next/link";
import { listRuns } from "@/lib/api";
import { RunList } from "@/components/RunList";
import { QuickCompareForm } from "@/components/QuickCompareForm";
import { isServerMode } from "@/lib/server-mode";

export default async function HomePage() {
  if (isServerMode()) {
    // Server mode: the home page is the quick compare form (GRO-1064) —
    // pick A/B subjects, write one prompt, press play. Harness is Claude
    // Code with its default model; the job page takes over after submit.
    return (
      <div className="flex flex-col gap-4">
        <h2 className="text-xl font-semibold">Quick compare</h2>
        <p className="text-sm text-neutral-400">
          Pick a skill (or &quot;none&quot;) for each side, write one prompt, and press Run.
          Both columns use Claude Code with its default model; they differ in only one
          thing: the mounted skill, or the tool tier of a side.
        </p>
        <QuickCompareForm />
        <Link href="/workspaces" className="text-sm text-neutral-400 underline hover:text-neutral-200">
          All workspaces
        </Link>
      </div>
    );
  }

  const runs = await listRuns();

  return (
    <div>
      <h2 className="text-xl font-semibold mb-6">Runs</h2>
      <RunList runs={runs} />
    </div>
  );
}
