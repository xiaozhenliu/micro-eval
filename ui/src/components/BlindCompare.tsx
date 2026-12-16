"use client";

import { useEffect, useReducer, useState, type ReactNode } from "react";
import Link from "next/link";
import { RunSchema, type Run } from "@/lib/schema";
import {
  BlindPairwiseViewSchema,
  compareReducer,
  formatSideCost,
  initialCompareState,
  sideStatusLabel,
  votingInstruction,
  type BlindPair,
  type BlindPairwiseView,
  type BlindSide,
  type WinnerChoice,
} from "@/lib/pairwise";
import { CostPanel } from "@/components/CostPanel";
import { NOMINAL_COST_LABEL, NOMINAL_COST_TITLE, isNominalCostReporter } from "@/lib/cost";
import { DecisionSummary } from "@/components/DecisionSummary";
import { validateTagInput } from "@/lib/failure-tags";
import { MEMBER_NAME_RE } from "@/lib/member-identity";
import { columnTiersFromRun, toolPermissionCaveats, TOOL_TIER_INFO } from "@/lib/quick-compare";

interface BlindCompareProps {
  workspaceId: string;
  runId: string;
  /** Revealed-only slot for the "advanced" link (R20, filled by GRO-1066). */
  advancedSlot?: ReactNode;
}

const VOTE_LABELS: Record<WinnerChoice, string> = {
  left: "Left is better",
  right: "Right is better",
  same: "Same",
};

/**
 * Blind pairwise voting page (I9.1 step 5). Business rules live in
 * ui/src/lib/pairwise.ts and the Python backend; this component only
 * dispatches reducer events and renders. Before the reveal it renders no
 * identity, no navigation to the run/review/artifact pages, and it does not
 * call the run API (plan section 7).
 */
export function BlindCompare({ workspaceId, runId, advancedSlot }: BlindCompareProps) {
  const [state, dispatch] = useReducer(compareReducer, undefined, initialCompareState);
  const pairwiseUrl = `/api/workspaces/${workspaceId}/runs/${runId}/pairwise`;

  useEffect(() => {
    if (state.phase !== "loading") return;
    let active = true;
    (async () => {
      const { getMemberName } = await import("@/lib/member-identity");
      const member = getMemberName();
      if (!member) {
        if (active) dispatch({ type: "NO_MEMBER" });
        return;
      }
      try {
        const response = await fetch(pairwiseUrl, {
          headers: { "X-Micro-Eval-Member": member },
        });
        if (!response.ok) {
          let reason: string | undefined;
          try {
            const body = (await response.json()) as { reason?: unknown };
            reason = typeof body.reason === "string" ? body.reason : undefined;
          } catch {
            // ignore malformed error bodies
          }
          if (active) dispatch({ type: "LOAD_FAIL", status: response.status, reason });
          return;
        }
        const parsed = BlindPairwiseViewSchema.safeParse(await response.json());
        if (!parsed.success || !active) {
          if (active) dispatch({ type: "LOAD_FAIL", status: 502 });
          return;
        }
        dispatch({ type: "LOAD_OK", view: parsed.data });
      } catch {
        if (active) dispatch({ type: "LOAD_FAIL", status: 0 });
      }
    })();
    return () => {
      active = false;
    };
  }, [state.phase, pairwiseUrl]);

  useEffect(() => {
    if (state.phase !== "submitting") return;
    const draft = state.draft;
    let active = true;
    (async () => {
      const { getMemberName } = await import("@/lib/member-identity");
      const member = getMemberName();
      const pair = draft.view.pairs[draft.index];
      if (!member || !pair || draft.winner === null) {
        if (active) dispatch({ type: "VOTE_FAIL" });
        return;
      }
      try {
        const response = await fetch(pairwiseUrl, {
          method: "POST",
          headers: {
            "content-type": "application/json",
            "X-Micro-Eval-Member": member,
          },
          body: JSON.stringify({
            pair_id: pair.pair_id,
            winner: draft.winner,
            comment: draft.comment,
            left_failure_tags: validateTagInput(draft.leftTags).tags,
            right_failure_tags: validateTagInput(draft.rightTags).tags,
          }),
        });
        if (!active) return;
        if (response.ok) {
          dispatch({ type: "VOTE_OK", response: { schema_version: "1.0", state: "blind", voted_pairs: 0, total_pairs: 0 } });
        } else if (response.status === 409) {
          dispatch({ type: "VOTE_CONFLICT" });
        } else {
          dispatch({ type: "VOTE_FAIL" });
        }
      } catch {
        if (active) dispatch({ type: "VOTE_FAIL" });
      }
    })();
    return () => {
      active = false;
    };
  }, [state, pairwiseUrl]);

  useEffect(() => {
    if (state.phase !== "revealed" || state.run !== null || state.runError !== null) return;
    let active = true;
    (async () => {
      try {
        const response = await fetch(`/api/workspaces/${workspaceId}/runs/${runId}`);
        if (!response.ok) throw new Error("run fetch failed");
        const parsed = RunSchema.safeParse(await response.json());
        if (!parsed.success) throw new Error("run parse failed");
        if (active) dispatch({ type: "RUN_OK", run: parsed.data });
      } catch {
        if (active) dispatch({ type: "RUN_FAIL" });
      }
    })();
    return () => {
      active = false;
    };
  }, [state, workspaceId, runId]);

  return (
    <div className="space-y-4">
      <div className="mb-2 flex items-center justify-between gap-4">
        <h2 className="text-xl font-semibold">Blind comparison</h2>
      </div>

      {state.phase === "loading" && <p className="text-sm text-neutral-400">Loading pairs…</p>}

      {state.phase === "needs_member" && (
        <MemberPrompt onSet={() => dispatch({ type: "MEMBER_SET" })} />
      )}

      {state.phase === "empty" && (
        <p className="text-sm text-neutral-400">
          This run has no comparable pairs. Both columns need a result for a task repetition.
        </p>
      )}

      {state.phase === "unavailable" && (
        <div className="space-y-2">
          <p className="text-sm text-neutral-400">{state.reason}</p>
          <Link href={`/workspace/${workspaceId}`} className="text-sm text-blue-400 hover:underline">
            ← Back to workspace
          </Link>
        </div>
      )}

      {state.phase === "error" && (
        <div className="space-y-2">
          <p className="text-sm text-neutral-400">Failed to load the blind comparison.</p>
          <div className="flex gap-3">
            <button
              onClick={() => dispatch({ type: "RETRY" })}
              className="px-4 py-2 bg-blue-600 hover:bg-blue-500 rounded text-sm font-medium"
            >
              Retry
            </button>
            <button
              onClick={() => dispatch({ type: "CHANGE_MEMBER" })}
              className="px-4 py-2 bg-neutral-800 hover:bg-neutral-700 rounded text-sm font-medium"
            >
              Change member name
            </button>
          </div>
        </div>
      )}

      {(state.phase === "voting" || state.phase === "submitting") && (
        <VotingView
          view={state.draft.view}
          index={state.draft.index}
          winner={state.draft.winner}
          comment={state.draft.comment}
          leftTags={state.draft.leftTags}
          rightTags={state.draft.rightTags}
          onTags={(slot, text) => dispatch({ type: "TAGS", slot, text })}
          error={state.phase === "voting" ? state.error : null}
          submitting={state.phase === "submitting"}
          onSelect={(choice) => dispatch({ type: "SELECT", winner: choice })}
          onComment={(text) => dispatch({ type: "COMMENT", text })}
          onSubmit={() => dispatch({ type: "SUBMIT" })}
        />
      )}

      {state.phase === "revealed" && (
        <RevealedView
          workspaceId={workspaceId}
          runId={runId}
          view={state.view}
          run={state.run instanceof Object ? (state.run as Run) : null}
          runError={state.runError}
          advancedSlot={advancedSlot}
        />
      )}
    </div>
  );
}

function MemberPrompt({ onSet }: { onSet: () => void }) {
  const [name, setName] = useState("");
  const [invalid, setInvalid] = useState(false);
  const valid = MEMBER_NAME_RE.test(name.trim());
  return (
    <section className="border border-neutral-800 rounded-lg p-6 space-y-3">
      <p className="text-sm text-neutral-300">Set your member name before voting.</p>
      <div className="flex gap-2">
        <input
          aria-label="Member name"
          value={name}
          onChange={(event) => {
            setName(event.target.value);
            setInvalid(false);
          }}
          placeholder="your-name"
          className="bg-neutral-900 border border-neutral-700 rounded px-3 py-2 text-sm"
        />
        <button
          onClick={async () => {
            if (!valid) {
              // Reject locally with the same pattern the server header check
              // uses, so an invalid name can never strand the page (round 3, #7).
              setInvalid(true);
              return;
            }
            const { setMemberName } = await import("@/lib/member-identity");
            setMemberName(name.trim());
            onSet();
          }}
          className="px-4 py-2 bg-blue-600 hover:bg-blue-500 rounded text-sm font-medium"
        >
          Save
        </button>
      </div>
      {invalid && (
        <p className="text-xs text-red-400">
          Use 1-64 characters: letters, digits, dot, underscore or hyphen.
        </p>
      )}
    </section>
  );
}

interface VotingViewProps {
  view: BlindPairwiseView;
  index: number;
  winner: WinnerChoice | null;
  comment: string;
  leftTags: string;
  rightTags: string;
  onTags: (slot: "left" | "right", text: string) => void;
  error: string | null;
  submitting: boolean;
  onSelect: (choice: WinnerChoice) => void;
  onComment: (text: string) => void;
  onSubmit: () => void;
}

function VotingView(props: VotingViewProps) {
  const pair: BlindPair | undefined = props.view.pairs[props.index];
  if (!pair) {
    return <p className="text-sm text-neutral-400">All pairs voted. Reloading…</p>;
  }
  return (
    <section className="space-y-4" data-testid="blind-voting">
      <p className="text-sm font-medium text-neutral-100" data-testid="blind-instructions">
        {votingInstruction(pair)}
      </p>
      <p className="text-sm text-neutral-400">
        Pair {pair.index} of {props.view.total_pairs} · task {pair.task_id} · rep {pair.repetition}
        {" · "}
        {props.view.voted_pairs}/{props.view.total_pairs} voted
        {props.view.skipped_pairs > 0 && ` · ${props.view.skipped_pairs} skipped (missing one side)`}
      </p>

      <div className="grid gap-4 md:grid-cols-2">
        <SideView label="Left" side={pair.left} />
        <SideView label="Right" side={pair.right} />
      </div>

      {!pair.blocked && (
        <div className="grid gap-4 md:grid-cols-2">
          {(["left", "right"] as const).map((slot) => (
            <label key={slot} className="block text-xs text-neutral-400">
              {slot === "left" ? "Left" : "Right"} failure tags (optional)
              <input
                aria-label={`${slot === "left" ? "Left" : "Right"} failure tags`}
                value={slot === "left" ? props.leftTags : props.rightTags}
                onChange={(event) => props.onTags(slot, event.target.value)}
                disabled={props.submitting}
                placeholder="e.g. wrong-format, hallucination"
                autoComplete="off"
                className="mt-1 w-full bg-neutral-900 border border-neutral-700 rounded px-3 py-2 text-sm"
              />
            </label>
          ))}
        </div>
      )}

      <p className="text-xs text-neutral-500">
        Columns, subjects and commands are hidden until every pair is voted. Output text can still
        reveal identity through its own content.
      </p>

      {!pair.blocked && (
        <div className="flex flex-wrap gap-3">
          {(Object.keys(VOTE_LABELS) as WinnerChoice[]).map((choice) => (
            <button
              key={choice}
              onClick={() => props.onSelect(choice)}
              disabled={props.submitting}
              className={`px-4 py-2 rounded text-sm font-medium transition-colors ${
                props.winner === choice
                  ? "bg-blue-600 text-white"
                  : "bg-neutral-800 text-neutral-200 hover:bg-neutral-700"
              } disabled:opacity-50`}
            >
              {VOTE_LABELS[choice]}
            </button>
          ))}
        </div>
      )}

      <textarea
        aria-label="Vote comment"
        value={props.comment}
        onChange={(event) => props.onComment(clampCommentToCodePoints(event.target.value))}
        rows={2}
        placeholder="Optional comment (shared by both records)"
        className="w-full bg-neutral-900 border border-neutral-700 rounded px-3 py-2 text-sm resize-none"
      />

      {props.error && <p className="text-sm text-red-400">{props.error}</p>}

      {pair.blocked ? (
        <p className="text-sm text-amber-300" data-testid="blocked-pair">
          Existing vote records for this pair are damaged. Voting is disabled for this
          pair; ask an operator to repair the run record.
        </p>
      ) : (
        <button
          onClick={props.onSubmit}
          disabled={props.winner === null || props.submitting}
          className="px-4 py-2 bg-blue-600 hover:bg-blue-500 disabled:opacity-50 rounded text-sm font-medium"
        >
          {props.submitting ? "Recording…" : "Submit vote"}
        </button>
      )}
    </section>
  );
}

/** Clamp to the shared 5000-code-point comment limit (round 5, #6). */
function clampCommentToCodePoints(value: string): string {
  const chars = [...value];
  return chars.length > 5000 ? chars.slice(0, 5000).join("") : value;
}

function SideView({ label, side }: { label: string; side: BlindSide }) {
  const statusLabel = sideStatusLabel(side.status);
  return (
    <div className="border border-neutral-800 rounded-lg bg-neutral-950 p-3">
      <div className="mb-2 flex items-center justify-between text-xs text-neutral-400">
        <span className="font-semibold uppercase tracking-wide">{label}</span>
        <span>
          {statusLabel && (
            <>
              <span
                className={`font-semibold ${statusLabel.tone === "error" ? "text-red-400" : "text-amber-300"}`}
                data-testid="side-status"
              >
                {statusLabel.text}
              </span>
              {" · "}
            </>
          )}
          {formatSideCost(side.cost)}
          {side.cost && isNominalCostReporter(side.cost.reporter) && (
            <span className="ml-2 text-neutral-400" title={NOMINAL_COST_TITLE} data-testid="nominal-cost-note">
              {NOMINAL_COST_LABEL}
            </span>
          )}
        </span>
      </div>
      <pre className="whitespace-pre-wrap break-words text-xs text-neutral-200 max-h-96 overflow-auto">{side.text}</pre>
      {side.truncated && (
        <p className="mt-2 text-xs text-amber-300">
          Output truncated; open the run page after reveal for the full artifact.
        </p>
      )}
    </div>
  );
}

interface RevealedViewProps {
  workspaceId: string;
  runId: string;
  view: BlindPairwiseView;
  run: Run | null;
  runError: string | null;
  advancedSlot?: ReactNode;
}

function RevealedView(props: RevealedViewProps) {
  const reveal = props.view.reveal;
  return (
    <section className="space-y-6" data-testid="blind-revealed">
      <p className="text-sm text-neutral-400">
        All {props.view.total_pairs} pairs voted. Identities are now revealed.
      </p>
      <div className="space-y-2">
        {props.view.pairs.map((pair) => {
          const entry = reveal?.pairs.find((item) => item.pair_id === pair.pair_id);
          if (!entry) return null;
          return (
            <div key={pair.pair_id} className="rounded border border-neutral-800 p-3 text-sm">
              <span className="font-mono text-xs text-neutral-400">
                Pair {pair.index} · task {pair.task_id} · rep {pair.repetition}
              </span>
              <div className="mt-1">
                Left = <span className="font-mono">{entry.left.configuration_id}</span>
                {entry.left.configuration_name ? ` (${entry.left.configuration_name}` : ""}
                {entry.left.role ? ` · ${entry.left.role}` : ""}
                {entry.left.configuration_name ? ")" : ""} · Right ={" "}
                <span className="font-mono">{entry.right.configuration_id}</span>
                {entry.right.configuration_name ? ` (${entry.right.configuration_name}` : ""}
                {entry.right.role ? ` · ${entry.right.role}` : ""}
                {entry.right.configuration_name ? ")" : ""} · your vote:{" "}
                {pair.my_vote ? VOTE_LABELS[pair.my_vote] : "—"}
              </div>
            </div>
          );
        })}
      </div>

      {props.run ? (
        <>
          <ToolPermissionsPanel run={props.run} view={props.view} />
          <DecisionSummary run={props.run} />
          <CostPanel decision={props.run.decision} />
        </>
      ) : (
        <p className="text-sm text-neutral-400">{props.runError ?? "Loading run summary…"}</p>
      )}

      <div className="flex flex-wrap gap-4 text-sm">
        <Link
          href={`/workspace/${props.workspaceId}/run/${props.runId}`}
          className="text-blue-400 hover:underline"
        >
          Open run details
        </Link>
        <Link
          href={`/workspace/${props.workspaceId}/run/${props.runId}/review`}
          className="text-blue-400 hover:underline"
        >
          Open review
        </Link>
      </div>

      {props.advancedSlot}
    </section>
  );
}

/**
 * Per-column tool tier and the tier caveats, shown only after the reveal
 * (before it the tiers would say which column is which). A run without tool
 * permission evidence, i.e. every edit/edit comparison, gets a one-line note.
 */
function ToolPermissionsPanel({ run, view }: { run: Run; view: BlindPairwiseView }) {
  const tiers = columnTiersFromRun(run);
  if (tiers.length === 0 || tiers.every((entry) => entry.tier === "edit")) {
    // The engine writes tier evidence only for argv it recognises as a quick
    // compare tier (above edit, or a confirmed run). Absence therefore cannot
    // prove "edit": an edited project may use any command. The note states
    // only what is known: nothing above edit was recorded.
    return (
      <p className="text-sm text-neutral-400" data-testid="tool-permissions-default">
        No tool tier above edit was recorded for this run (edit is the default).
      </p>
    );
  }
  const names = new Map<string, { name: string; role: string | null }>();
  for (const pair of view.reveal?.pairs ?? []) {
    for (const side of [pair.left, pair.right]) {
      names.set(side.configuration_id, { name: side.configuration_name, role: side.role });
    }
  }
  const caveats = toolPermissionCaveats(run.decision?.caveats ?? []);
  return (
    <section
      className="space-y-2 rounded border border-amber-700 p-3 text-sm"
      data-testid="tool-permissions"
    >
      <h3 className="font-medium">Tool permissions</h3>
      <ul className="space-y-1">
        {tiers.map((entry) => {
          const info = names.get(entry.configurationId);
          return (
            <li key={entry.configurationId} data-testid="column-tier">
              <span className="font-mono">{entry.configurationId}</span>
              {info?.role ? ` · ${info.role}` : ""}: {TOOL_TIER_INFO[entry.tier].label.replace(" (default)", "")}
              <span className="text-neutral-400"> — {TOOL_TIER_INFO[entry.tier].summary}</span>
            </li>
          );
        })}
      </ul>
      {caveats.length > 0 && (
        <ul className="list-disc space-y-1 pl-5 text-amber-300" data-testid="tool-caveats">
          {caveats.map((caveat) => (
            <li key={caveat}>{caveat}</li>
          ))}
        </ul>
      )}
    </section>
  );
}
