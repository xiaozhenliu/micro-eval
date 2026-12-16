"use client";

/**
 * Quick compare form (GRO-1064): pick a subject (or "none") for sides A and
 * B, write one prompt, press play. Pure state rules live in
 * lib/quick-compare.ts; this component only renders and issues the two
 * requests (GET /api/subjects, POST /api/quick-compare). All UI text is
 * English (R16); every listing-driven string renders as a React text node.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { SubjectListingSchema, type SubjectListing } from "@/lib/subject-schema";
import {
  canSubmit,
  needsUnsandboxedConfirmation,
  NO_SANDBOX_WARNING,
  QuickCompareLimitsSchema,
  reconcileSelection,
  sameSubjectNotice,
  tierRank,
  tiersElevated,
  TOOL_TIERS,
  TOOL_TIER_INFO,
  toRequestBody,
  twoDimensionsIssue,
  SUBJECT_LIST_CHANGED_MESSAGE,
  type QuickCompareLimits,
  type ToolTier,
} from "@/lib/quick-compare";
import { getMemberName, setMemberName as persistMemberName, MEMBER_NAME_RE } from "@/lib/member-identity";

interface SubmitFailure {
  message: string;
  workspaceId: string | null;
  detail: string | null;
}

const NONE_VALUE = "__none__";

function optionLabel(name: string, version: string | null, id: string): string {
  const base = version ? `${name} (v${version})` : name;
  return `${base} — ${id}`;
}

export function QuickCompareForm() {
  const router = useRouter();
  const [listing, setListing] = useState<SubjectListing | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [listLoading, setListLoading] = useState(true);
  const [listChanged, setListChanged] = useState(false);
  const [a, setA] = useState<string | null>(null);
  const [b, setB] = useState<string | null>(null);
  const [prompt, setPrompt] = useState("");
  const [runThrice, setRunThrice] = useState(false);
  // Tool tier per column (GRO-1239). The cap and the sandbox flag come from
  // the read-only limits endpoint; until it answers (or when it fails) the
  // cap is edit, so nothing above the default can be picked or sent.
  const [aTools, setATools] = useState<ToolTier>("edit");
  const [bTools, setBTools] = useState<ToolTier>("edit");
  const [limits, setLimits] = useState<QuickCompareLimits | null>(null);
  const [limitsError, setLimitsError] = useState(false);
  // A confirmation is bound to the exact tier pair it was given for; any
  // change of tiers makes it stale without needing an effect to clear it.
  const [confirmedFor, setConfirmedFor] = useState<string | null>(null);
  const [unsandboxedFor, setUnsandboxedFor] = useState<string | null>(null);
  const [showNameInput, setShowNameInput] = useState(false);
  const [nameDraft, setNameDraft] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [failure, setFailure] = useState<SubmitFailure | null>(null);
  // Live-read refs for values a request callback must not capture stale:
  // the prompt (submitted verbatim) and both selections (reconciled against
  // a refreshed listing at fetch-completion time). The selection refs are
  // ALSO updated synchronously inside the select change handlers (round-5
  // review finding 5): a refresh resolving between a selection and the next
  // effect flush must reconcile against the newest choice, or a freshly
  // picked id could be wrongly cleared.
  const promptRef = useRef(prompt);
  const aRef = useRef(a);
  const bRef = useRef(b);
  useEffect(() => {
    promptRef.current = prompt;
    aRef.current = a;
    bRef.current = b;
  }, [prompt, a, b]);

  const loadSubjects = useCallback(async () => {
    setListLoading(true);
    setListError(null);
    try {
      const res = await fetch("/api/subjects", { headers: { "Cache-Control": "no-store" } });
      if (!res.ok) {
        const body = (await res.json().catch(() => ({}))) as { error?: string };
        throw new Error(body.error || `HTTP ${res.status}`);
      }
      // Parse the full listing (R30) — never render unvalidated data; a
      // schema failure is an engine contract break, not an empty list.
      const parsed = SubjectListingSchema.parse(await res.json());
      setListing(parsed);
      // State machine: "list refresh resets vanished ids and flags subject
      // list changed". Reconciled here, at fetch completion, with the live
      // selections (refs) — so a selection made while the request was in
      // flight is validated against the listing that actually arrived, and
      // no effect has to call setState synchronously (lint
      // react-hooks/set-state-in-effect).
      const next = reconcileSelection(parsed, aRef.current, bRef.current);
      if (next.changed) {
        // Keep the refs in step with the reset values (same invariant the
        // change handlers maintain) so a later refresh reconciles correctly.
        aRef.current = next.a;
        bRef.current = next.b;
        setA(next.a);
        setB(next.b);
        setListChanged(true);
      }
    } catch (err) {
      setListing(null);
      setListError(err instanceof SyntaxError || (err instanceof Error && err.name === "ZodError")
        ? "subject list unavailable"
        : err instanceof Error
          ? err.message
          : "subject list unavailable");
    } finally {
      setListLoading(false);
    }
  }, []);

  const loadLimits = useCallback(async () => {
    try {
      const res = await fetch("/api/quick-compare/limits", { headers: { "Cache-Control": "no-store" } });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setLimits(QuickCompareLimitsSchema.parse(await res.json()));
      setLimitsError(false);
    } catch {
      setLimits(null);
      setLimitsError(true);
    }
  }, []);

  // Load on mount. Deferred to a microtask so the first, synchronous
  // setState of loadSubjects (the loading flag) does not run inside the
  // effect body (react-hooks/set-state-in-effect); manual Refresh calls go
  // through the click handler directly.
  useEffect(() => {
    queueMicrotask(() => {
      void loadSubjects();
      void loadLimits();
    });
  }, [loadSubjects, loadLimits]);

  const grouped = useMemo(() => {
    if (listing === null) return [];
    const groups = new Map<string, { id: string; name: string; version: string | null }[]>();
    for (const entry of listing.subjects) {
      const bucket = groups.get(entry.alias) ?? [];
      bucket.push({ id: entry.id, name: entry.name, version: entry.version });
      groups.set(entry.alias, bucket);
    }
    return Array.from(groups.entries());
  }, [listing]);

  const selectableIds = useMemo(
    () => new Set((listing?.subjects ?? []).map((entry) => entry.id)),
    [listing],
  );

  // An alternate-root hint is offered only when the same relative path is
  // genuinely selectable under another alias (plan §5.3).
  const skippedRows = useMemo(() => {
    if (listing === null) return [];
    return listing.skipped.map((skip) => {
      const alternate = listing.subjects.find(
        (entry) => entry.alias !== skip.alias && entry.relative_path === skip.relative_path,
      );
      return {
        key: `${skip.alias}:${skip.relative_path}`,
        line: `${skip.alias}:${skip.relative_path} — ${skip.reason}`,
        alternateId: alternate ? alternate.id : null,
      };
    });
  }, [listing]);

  const maxTools: ToolTier = limits?.max_tools ?? "edit";
  const tierKey = `${aTools}|${bTools}`;
  const elevated = tiersElevated(aTools, bTools);
  const confirmTools = elevated && confirmedFor === tierKey;
  const noSandbox = needsUnsandboxedConfirmation(
    aTools,
    bTools,
    limits === null ? null : limits.sandbox_available,
  );
  const confirmUnsandboxed = noSandbox && unsandboxedFor === tierKey;
  const elevatedSides = (
    [["A", aTools], ["B", bTools]] as const
  ).filter(([, tier]) => tier !== "edit");

  const submitGate = canSubmit({
    // While a (re)load is in flight the previous listing may still be on
    // screen, but submitting against it could send ids the refreshed list
    // no longer offers — the gate treats any in-flight load as "loading"
    // (review finding 5).
    subjects: listLoading
      ? { status: "loading" }
      : listing !== null
        ? { status: "ready", listing }
        : listError !== null
          ? { status: "error", message: listError }
          : { status: "loading" },
    a,
    b,
    prompt,
    submit: submitting ? "submitting" : "idle",
    aTools,
    bTools,
    maxTools,
    sandboxAvailable: limits === null ? null : limits.sandbox_available,
    confirmTools,
    confirmUnsandboxed,
  });
  // Run-to-run variation notice only when nothing differs, tier included.
  const sameNotice = aTools === bTools ? sameSubjectNotice(a, b) : null;
  const twoDimNotice = twoDimensionsIssue(a, b, aTools, bTools);
  const tierOnlyNotice =
    a === b && aTools !== bTools
      ? "Only the tool tier differs: this compares tool permissions, not a skill."
      : null;

  async function submit(name: string) {
    setSubmitting(true);
    setFailure(null);
    try {
      const res = await fetch("/api/quick-compare", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Micro-Eval-Member": name,
        },
        body: JSON.stringify(
          toRequestBody({
            a,
            b,
            prompt: promptRef.current,
            repetitions: runThrice ? 3 : 1,
            aTools,
            bTools,
            confirmTools,
            confirmUnsandboxed,
          }),
        ),
      });
      const body = (await res.json().catch(() => ({}))) as {
        error?: string;
        detail?: string;
        workspace_id?: string;
        job_id?: string;
      };
      if (res.status === 429) {
        const workspaceId = typeof body.workspace_id === "string" ? body.workspace_id : null;
        setFailure({
          message: "Queue is full",
          workspaceId,
          detail: null,
        });
        setSubmitting(false);
        return;
      }
      if (!res.ok) {
        // The refusal may come from a changed cap or sandbox state; re-read
        // the limits so the form shows the warnings the server now expects.
        void loadLimits();
        const parts = [body.error, body.detail].filter((part): part is string => typeof part === "string");
        setFailure({
          message: parts.length > 0 ? parts.join("\n") : `HTTP ${res.status}`,
          workspaceId: null,
          detail: null,
        });
        setSubmitting(false);
        return;
      }
      if (typeof body.workspace_id === "string" && typeof body.job_id === "string") {
        // R20: quick compare jobs carry ?then=compare so the job page lands
        // on the blind side-by-side page instead of the run matrix.
        router.push(`/workspace/${body.workspace_id}/jobs/${body.job_id}?then=compare`);
        return; // stay disabled while navigating
      }
      setFailure({ message: "unexpected response", workspaceId: null, detail: null });
      setSubmitting(false);
    } catch {
      setFailure({ message: "Request failed", workspaceId: null, detail: null });
      setSubmitting(false);
    }
  }

  function handlePlay() {
    setFailure(null);
    // Live read (codex round-3 review, finding 2): the nav's MemberIdentity
    // widget can change the stored name after this form mounted; reading it
    // at click time keeps workspace/audit/job attribution correct.
    const stored = getMemberName().trim();
    if (!stored) {
      setShowNameInput(true);
      return;
    }
    void submit(stored);
  }

  function handleSaveName(e: React.SyntheticEvent<HTMLFormElement>) {
    e.preventDefault();
    const trimmed = nameDraft.trim();
    if (!trimmed || !MEMBER_NAME_RE.test(trimmed)) return;
    persistMemberName(trimmed);
    setShowNameInput(false);
    // Same gate as the play button (codex round-3 review, finding 3):
    // saving a name while a listing refresh is still in flight must not
    // submit against the stale listing.
    if (!submitGate.ok) return;
    void submit(trimmed);
  }

  // The selects are inlined (not built by a render-invoked helper): the
  // react-hooks/refs rule treats any ref-writing closure defined inside a
  // function that runs during render as render-time ref access. Inlined
  // change handlers are ordinary event handlers.
  const selectField = (side: "a" | "b") => {
    const value = side === "a" ? a : b;
    const ref = side === "a" ? aRef : bRef;
    const setValue = side === "a" ? setA : setB;
    const tier = side === "a" ? aTools : bTools;
    const setTier = side === "a" ? setATools : setBTools;
    return (
      <div className="flex flex-col gap-2">
      <label className="flex flex-col gap-1 text-sm">
        <span className="font-medium">Side {side.toUpperCase()}</span>
        <select
          aria-label={`Subject for side ${side.toUpperCase()}`}
          value={value ?? NONE_VALUE}
          onChange={(e) => {
            const id = e.target.value === NONE_VALUE ? null : e.target.value;
            // Round-5 review finding 5: keep the selection ref in step
            // synchronously, so a refresh resolving before the next effect
            // flush reconciles against the newest choice.
            ref.current = id;
            setValue(id);
          }}
          disabled={listing === null}
          className="rounded border border-neutral-700 bg-neutral-900 px-2 py-1.5 text-sm text-neutral-100 disabled:opacity-50"
        >
          <option value={NONE_VALUE}>None (no subject)</option>
          {grouped.map(([alias, entries]) => (
            <optgroup key={alias} label={alias}>
              {entries.map((entry) => (
                <option key={entry.id} value={entry.id}>
                  {optionLabel(entry.name, entry.version, entry.id)}
                </option>
              ))}
            </optgroup>
          ))}
        </select>
      </label>
      <label className="flex flex-col gap-1 text-sm">
        <span className="font-medium">Tools for side {side.toUpperCase()}</span>
        <select
          aria-label={`Tool tier for side ${side.toUpperCase()}`}
          value={tier}
          onChange={(e) => {
            setTier(e.target.value as ToolTier);
            // Any tier change drops both confirmations: a warning is only
            // confirmed for the exact tier pair it was shown for, so
            // switching away and back must ask again.
            setConfirmedFor(null);
            setUnsandboxedFor(null);
          }}
          className="rounded border border-neutral-700 bg-neutral-900 px-2 py-1.5 text-sm text-neutral-100"
        >
          {TOOL_TIERS.map((option) => {
            const aboveCap = tierRank(option) > tierRank(maxTools);
            return (
              <option key={option} value={option} disabled={aboveCap}>
                {TOOL_TIER_INFO[option].label}
                {aboveCap ? ` — above the server limit (${maxTools})` : ""}
              </option>
            );
          })}
        </select>
        <span className="text-xs text-neutral-500">{TOOL_TIER_INFO[tier].summary}</span>
      </label>
      </div>
    );
  };

  return (
    <div className="flex flex-col gap-4" data-testid="quick-compare-form">
      <div className="flex flex-wrap items-start gap-4">
        {selectField("a")}
        {selectField("b")}
        {listing !== null && (
          <button
            type="button"
            onClick={() => void loadSubjects()}
            className="rounded border border-neutral-700 px-2 py-1 text-xs text-neutral-300 hover:text-neutral-100"
          >
            Refresh
          </button>
        )}
      </div>

      {limitsError && (
        <p className="text-xs text-amber-400" data-testid="limits-unavailable">
          Tool limits unavailable: only the edit tier can be used.
        </p>
      )}
      {!limitsError && limits !== null && maxTools === "edit" && (
        <p className="text-xs text-neutral-500">
          This server only allows the edit tier. The operator can raise it with
          --quick-compare-max-tools.
        </p>
      )}
      {twoDimNotice !== null && (
        <p className="text-xs text-amber-400" role="alert" data-testid="two-dimensions-notice">
          {twoDimNotice}
        </p>
      )}
      {tierOnlyNotice !== null && (
        <p className="text-xs text-amber-400" data-testid="tier-only-notice">
          {tierOnlyNotice}
        </p>
      )}
      {elevated && (
        <div
          className="flex flex-col gap-2 rounded border border-amber-700 p-3 text-sm"
          data-testid="tool-warning"
        >
          {elevatedSides.map(([side, tier]) => (
            <p key={side} className="text-amber-300">
              Side {side} ({tier}): {TOOL_TIER_INFO[tier].warning}
            </p>
          ))}
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={confirmTools}
              onChange={(e) => setConfirmedFor(e.target.checked ? tierKey : null)}
              className="h-4 w-4"
            />
            <span>I understand and allow these tools for this run</span>
          </label>
          {noSandbox && (
            <div className="flex flex-col gap-2" data-testid="no-sandbox-warning">
              <p className="text-red-400">{NO_SANDBOX_WARNING}</p>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={confirmUnsandboxed}
                  onChange={(e) => setUnsandboxedFor(e.target.checked ? tierKey : null)}
                  className="h-4 w-4"
                />
                <span>Run without a sandbox anyway</span>
              </label>
            </div>
          )}
        </div>
      )}

      <label className="flex flex-col gap-1 text-sm">
        <span className="font-medium">Prompt</span>
        <textarea
          aria-label="Prompt"
          value={prompt}
          onChange={(e) => {
            setPrompt(e.target.value);
            if (failure !== null) setFailure(null);
          }}
          rows={4}
          placeholder="One prompt sent to both sides"
          className="rounded border border-neutral-700 bg-neutral-900 px-2 py-1.5 text-sm text-neutral-100"
        />
      </label>

      <label className="flex flex-col gap-1 text-sm">
        <span className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={runThrice}
            onChange={(e) => setRunThrice(e.target.checked)}
            className="h-4 w-4"
          />
          <span className="font-medium">Run 3 times</span>
        </span>
        <span className="text-xs text-neutral-500">
          Runs 6 cells (3 per side), uses more quota, and asks you to vote on 3
          pairs before the reveal. Wall-clock time depends on queueing and model
          variance; it is not guaranteed to be 3× a single run.
        </span>
      </label>

      {listLoading && <p className="text-xs text-neutral-400">loading subjects…</p>}
      {listError !== null && (
        <div className="flex items-center gap-2 text-xs text-red-400">
          <span>{listError}</span>
          <button
            type="button"
            onClick={() => void loadSubjects()}
            className="rounded border border-neutral-700 px-2 py-0.5 text-neutral-300 hover:text-neutral-100"
          >
            Retry
          </button>
        </div>
      )}
      {listChanged && listing !== null && (
        <p className="text-xs text-amber-400">{SUBJECT_LIST_CHANGED_MESSAGE}</p>
      )}
      {listing !== null && listing.subjects.length === 0 && (
        <p className="text-xs text-neutral-400">
          No selectable subjects. Ask the server operator to adjust the subject roots, then retry.
        </p>
      )}

      {listing !== null && (
        <details className="text-xs text-neutral-400">
          <summary className="cursor-pointer text-neutral-300">Skipped subjects</summary>
          {skippedRows.length === 0 ? (
            <p className="mt-1">None.</p>
          ) : (
            <ul className="mt-1 space-y-0.5">
              {skippedRows.map((row) => (
                <li key={row.key}>
                  {row.line}
                  {row.alternateId !== null && selectableIds.has(row.alternateId) && (
                    <span> · pick it from {row.alternateId.split(":")[0]}</span>
                  )}
                </li>
              ))}
            </ul>
          )}
          {listing.skipped_truncated && <p className="mt-1">Some skipped subjects are not shown.</p>}
          {listing.truncated && <p className="mt-1">Subject list is incomplete.</p>}
        </details>
      )}

      {sameNotice !== null && <p className="text-xs text-amber-400">{sameNotice}</p>}
      {failure !== null && (
        <div className="text-xs text-red-400 whitespace-pre-line" role="alert">
          <p>{failure.message}</p>
          {failure.workspaceId !== null && (
            <p>
              The workspace was created:{" "}
              <Link className="underline" href={`/workspace/${failure.workspaceId}`}>
                open it
              </Link>{" "}
              and enqueue later.
            </p>
          )}
        </div>
      )}

      <div className="flex items-center gap-3">
        <button
          type="button"
          onClick={handlePlay}
          disabled={!submitGate.ok}
          aria-label="Run quick compare"
          title={submitGate.reason ?? "Run the quick compare"}
          className="inline-flex items-center gap-2 rounded bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-500 disabled:cursor-not-allowed disabled:opacity-50 transition-colors"
        >
          {submitting ? (
            <span className="h-4 w-4 animate-spin rounded-full border-2 border-white/30 border-t-white" />
          ) : (
            <span aria-hidden="true">▶</span>
          )}
          {submitting ? "Running…" : "Run"}
        </button>
        {submitGate.reason !== null && !submitting && (
          <p className="text-xs text-neutral-400">{submitGate.reason}</p>
        )}
      </div>

      {showNameInput && (
        <form onSubmit={handleSaveName} className="flex items-center gap-2">
          <input
            type="text"
            autoFocus
            value={nameDraft}
            onChange={(e) => setNameDraft(e.target.value)}
            placeholder="Your name"
            className="rounded border border-neutral-700 bg-neutral-900 px-2 py-1 text-sm text-neutral-100"
          />
          <button
            type="submit"
            className="rounded bg-neutral-700 px-3 py-1 text-xs font-medium text-white hover:bg-neutral-600 transition-colors"
          >
            Save &amp; Run
          </button>
        </form>
      )}
    </div>
  );
}
