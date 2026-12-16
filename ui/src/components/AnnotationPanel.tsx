"use client";

import { useState, useTransition } from "react";
import type { CellResult } from "@/lib/schema";
import { validateTagInput } from "@/lib/failure-tags";

interface AnnotationPanelProps {
  runId: string;
  cells: CellResult[];
  workspaceId?: string;
  /** Failure tags already used in this project, offered as suggestions. */
  knownTags?: string[];
}

export function AnnotationPanel({ runId, cells, workspaceId, knownTags = [] }: AnnotationPanelProps) {
  if (cells.length === 0) return null;
  return (
    <section className="mt-8 border border-neutral-800 rounded-lg p-6">
      <h3 className="text-base font-semibold mb-4">Human Evaluation</h3>
      <div className="space-y-4">
        {cells.map((cell) => (
          <EvaluationForm key={cell.cell_id} runId={runId} cell={cell} workspaceId={workspaceId} knownTags={knownTags} />
        ))}
      </div>
    </section>
  );
}

function EvaluationForm({
  runId,
  cell,
  workspaceId,
  knownTags,
}: {
  runId: string;
  cell: CellResult;
  workspaceId?: string;
  knownTags: string[];
}) {
  const [passFail, setPassFail] = useState<"pass" | "fail">(cell.pass_fail ?? "pass");
  const [score, setScore] = useState(cell.score ?? 1);
  const [comment, setComment] = useState("");
  const [tagText, setTagText] = useState("");
  const [status, setStatus] = useState<string | null>(null);
  const [isPending, startTransition] = useTransition();

  function submit() {
    const parsedTags = validateTagInput(tagText);
    if (parsedTags.error) {
      setStatus(parsedTags.error);
      return;
    }
    startTransition(async () => {
      setStatus(null);
      const cellParam = encodeURIComponent(cell.cell_id);
      const url = workspaceId
        ? `/api/workspaces/${workspaceId}/runs/${runId}/cells/${cellParam}/evaluate`
        : `/api/runs/${runId}/cells/${cellParam}/evaluate`;
      const headers: Record<string, string> = { "content-type": "application/json" };
      if (workspaceId) {
        const { getMemberName } = await import("@/lib/member-identity");
        const member = getMemberName();
        if (!member) {
          setStatus("Set your member name first (top-right)");
          return;
        }
        headers["X-Micro-Eval-Member"] = member;
      }
      const response = await fetch(url, {
        method: "POST",
        headers,
        body: JSON.stringify({ pass_fail: passFail, score, scores: {}, comment, evaluator: "human", failure_tags: parsedTags.tags }),
      });
      if (!response.ok) {
        setStatus("Failed to save evaluation");
        return;
      }
      setStatus("Saved. Refresh to see recomputed decision.");
    });
  }

  // Suggestions complete the token being typed (text after the last separator).
  const currentToken = tagText.split(/[\s,]+/).pop() ?? "";
  const usedTags = new Set(validateTagInput(tagText.slice(0, tagText.length - currentToken.length)).tags);
  const suggestions = currentToken
    ? knownTags.filter((tag) => tag.startsWith(currentToken) && tag !== currentToken && !usedTags.has(tag)).slice(0, 8)
    : [];

  function pickSuggestion(tag: string) {
    setTagText(`${tagText.slice(0, tagText.length - currentToken.length)}${tag}, `);
  }

  return (
    <div className="border-b border-neutral-800/50 pb-4">
      <div className="font-mono text-xs text-neutral-400 mb-3">
        {cell.task_id} / {cell.configuration_id} / rep {cell.repetition}
      </div>
      <div className="grid gap-3 md:grid-cols-[120px_1fr]">
        <label className="text-sm text-neutral-400" htmlFor={`${cell.cell_id}-pass-fail`}>Pass/fail</label>
        <select
          id={`${cell.cell_id}-pass-fail`}
          value={passFail}
          onChange={(event) => setPassFail(event.target.value as "pass" | "fail")}
          className="bg-neutral-900 border border-neutral-700 rounded px-3 py-2 text-sm"
        >
          <option value="pass">pass</option>
          <option value="fail">fail</option>
        </select>

        <label className="text-sm text-neutral-400" htmlFor={`${cell.cell_id}-score`}>Score</label>
        <input
          id={`${cell.cell_id}-score`}
          type="number"
          min={0}
          max={1}
          step={0.1}
          value={score}
          onChange={(event) => setScore(Number(event.target.value))}
          className="bg-neutral-900 border border-neutral-700 rounded px-3 py-2 text-sm"
        />

        <label className="text-sm text-neutral-400" htmlFor={`${cell.cell_id}-comment`}>Comment</label>
        <textarea
          id={`${cell.cell_id}-comment`}
          value={comment}
          onChange={(event) => setComment(event.target.value)}
          rows={2}
          className="bg-neutral-900 border border-neutral-700 rounded px-3 py-2 text-sm resize-none"
          placeholder="Why should this cell pass/fail?"
        />

        <label className="text-sm text-neutral-400" htmlFor={`${cell.cell_id}-failure-tags`}>Failure tags</label>
        <div>
          <input
            id={`${cell.cell_id}-failure-tags`}
            value={tagText}
            onChange={(event) => setTagText(event.target.value)}
            autoComplete="off"
            className="w-full bg-neutral-900 border border-neutral-700 rounded px-3 py-2 text-sm"
            placeholder="Optional, comma separated, e.g. wrong-format, hallucination"
          />
          {suggestions.length > 0 && (
            <ul role="listbox" aria-label="Failure tag suggestions" className="mt-1 flex flex-wrap gap-2">
              {suggestions.map((tag) => (
                <li key={tag} role="option" aria-selected={false}>
                  <button
                    type="button"
                    onClick={() => pickSuggestion(tag)}
                    className="px-2 py-1 text-xs rounded bg-neutral-800 hover:bg-neutral-700"
                  >
                    {tag}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
      <div className="mt-3 flex items-center gap-3">
        <button
          onClick={submit}
          disabled={isPending}
          className="px-4 py-2 bg-blue-600 hover:bg-blue-500 disabled:opacity-50 rounded text-sm font-medium transition-colors"
        >
          {isPending ? "Saving..." : "Append evaluation"}
        </button>
        {status && <span className="text-xs text-neutral-400">{status}</span>}
      </div>
    </div>
  );
}
