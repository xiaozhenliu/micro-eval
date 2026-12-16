"use client";

/**
 * Shared logic of the component configuration form (GRO-1297), used by both
 * form surfaces (the production form and the /proto form): form state, the
 * harness catalog and subject listing loads, the debounced preview call and
 * the save request. The surfaces only render what this hook returns.
 *
 * The browser never builds an argv and never validates a component field:
 * the derived argv, the errors and the differing dimensions all come from
 * the preview route (`micro-eval config preview`), and the save route's
 * answer is shown as it is.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { getMemberName } from "./member-identity";
import { useMemberName } from "./use-member-name";
import {
  ConfigurationInputSchema,
  DefaultsInputSchema,
  type ConfigurationDraft,
  type ProjectDraft,
} from "./project-schema";
import { HarnessCatalogSchema, type HarnessInfo } from "./harness-schema";
import { ColumnPreviewSchema, type ColumnPreview } from "./preview-schema";
import { SubjectListingSchema, type SubjectListing } from "./subject-schema";
import {
  columnToInput,
  envLineIssues,
  environmentFormFrom,
  environmentToInput,
  initialColumnState,
  issuesFor,
  mapPreviewErrors,
  pathUnder,
  previewColumnFor,
  resolveHarness,
  sameEnvironmentForm,
  slugifyId,
  unplacedIssues,
  withHarness,
  withParam,
  type ColumnFormState,
  type EnvironmentFormState,
  type FieldIssue,
  type MappedPreviewErrors,
} from "./column-form";
import type { HarnessParamInfo } from "./harness-schema";

/** Wait after the last edit before the preview is requested. */
export const PREVIEW_DEBOUNCE_MS = 500;

export interface ColumnFormText {
  setNameFirst: string;
  saveFailed: string;
  previewFailed: string;
  serverStatus: (status: number) => string;
  /** Appended to the name of a duplicated column. */
  copySuffix: string;
}

export type LoadState<T> =
  | { status: "loading" }
  | { status: "ready"; value: T }
  | { status: "error"; message: string };

interface PreviewState {
  /** Request body this state answers; compared with the current one to tell stale. */
  key: string | null;
  status: "idle" | "loading" | "ready" | "error";
  result: ColumnPreview | null;
  error: string | null;
}

const IDLE_PREVIEW: PreviewState = { key: null, status: "idle", result: null, error: null };

export interface PreviewView {
  /** `needs-member`: the route needs the member header and no name is stored yet. */
  status: "needs-member" | "idle" | "loading" | "ready" | "error";
  /** The shown result belongs to an earlier edit; a new one is on its way. */
  stale: boolean;
  result: ColumnPreview | null;
  error: string | null;
  errors: MappedPreviewErrors;
  /** The edited column's entry of the preview, when it lists it. */
  column: ColumnPreview["columns"][number] | null;
}

const NO_ERRORS: MappedPreviewErrors = { mine: [], others: [], project: [] };

async function readError(res: Response, fallback: (status: number) => string): Promise<string> {
  const body = (await res.json().catch(() => ({}))) as { detail?: string; error?: string };
  return body.detail || body.error || fallback(res.status);
}

function zodMessage(err: unknown, fallback: string): string {
  return err instanceof Error && err.name !== "ZodError" && !(err instanceof SyntaxError) ? err.message : fallback;
}

export interface UseColumnFormOptions {
  workspaceId: string;
  /** The project as last read; supplies the existing column ids a duplicate must not reuse. */
  project: ProjectDraft;
  /** The column being edited, or null when adding. */
  existing: ConfigurationDraft | null;
  /** The column a new one is a copy of. */
  duplicateOf?: ConfigurationDraft | null;
  text: ColumnFormText;
  onSaved: (draft: ProjectDraft) => void;
  /**
   * The project changed without the form closing (the project defaults were
   * saved); the parent should pass the new draft down as `project`.
   */
  onProjectUpdated?: (draft: ProjectDraft) => void;
}

export function useColumnForm({
  workspaceId,
  project,
  existing,
  duplicateOf = null,
  text,
  onSaved,
  onProjectUpdated,
}: UseColumnFormOptions) {
  const base = existing ?? duplicateOf;
  const member = useMemberName();

  const [state, setState] = useState<ColumnFormState>(() =>
    initialColumnState(
      base,
      existing === null && duplicateOf !== null
        ? { duplicate: { nameSuffix: text.copySuffix, takenIds: project.configurations.map((c) => c.id) } }
        : {},
    ),
  );
  const [catalog, setCatalog] = useState<LoadState<HarnessInfo[]>>({ status: "loading" });
  const [subjects, setSubjects] = useState<LoadState<SubjectListing>>({ status: "loading" });
  const [clientIssues, setClientIssues] = useState<FieldIssue[]>([]);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [showNameInput, setShowNameInput] = useState(false);
  const [previewState, setPreviewState] = useState<PreviewState>(IDLE_PREVIEW);
  // Project-level environment (defaults.environment): edited here, saved by its
  // own request, and previewed while unsaved so every column's inherited
  // values follow it.
  const storedDefaults = project.defaults.environment;
  const [defaultsState, setDefaultsState] = useState<EnvironmentFormState>(() => environmentFormFrom(storedDefaults));
  const [defaultsSaving, setDefaultsSaving] = useState(false);
  const [defaultsError, setDefaultsError] = useState<string | null>(null);
  const [defaultsClientIssues, setDefaultsClientIssues] = useState<FieldIssue[]>([]);

  const loadCatalog = useCallback(async () => {
    setCatalog({ status: "loading" });
    try {
      const res = await fetch("/api/harnesses", { headers: { "Cache-Control": "no-store" } });
      if (!res.ok) throw new Error(await readError(res, (status) => `HTTP ${status}`));
      const parsed = HarnessCatalogSchema.parse(await res.json());
      setCatalog({ status: "ready", value: parsed.harnesses });
    } catch (err) {
      setCatalog({ status: "error", message: zodMessage(err, "harness catalog unavailable") });
    }
  }, []);

  const loadSubjects = useCallback(async () => {
    setSubjects({ status: "loading" });
    try {
      const res = await fetch("/api/subjects", { headers: { "Cache-Control": "no-store" } });
      if (!res.ok) throw new Error(await readError(res, (status) => `HTTP ${status}`));
      setSubjects({ status: "ready", value: SubjectListingSchema.parse(await res.json()) });
    } catch (err) {
      setSubjects({ status: "error", message: zodMessage(err, "subject list unavailable") });
    }
  }, []);

  // Deferred to a microtask so the first, synchronous setState of the loaders
  // does not run inside the effect body.
  useEffect(() => {
    queueMicrotask(() => {
      void loadCatalog();
      void loadSubjects();
    });
  }, [loadCatalog, loadSubjects]);

  const harnesses = catalog.status === "ready" ? catalog.value : null;
  const harness = resolveHarness(state, harnesses);
  const harnessInfo = harnesses?.find((entry) => entry.id === harness) ?? null;

  const input = useMemo(() => columnToInput(state, base, harness), [state, base, harness]);
  const defaultsDirty = !sameEnvironmentForm(defaultsState, environmentFormFrom(storedDefaults));
  const defaultsInput = useMemo(() => environmentToInput(defaultsState, storedDefaults), [defaultsState, storedDefaults]);
  // Only the edited column (and, while unsaved, the project environment) goes
  // to the server, which builds the would-be eval.yaml from the stored file
  // (other project settings and stored secrets stay there).
  const previewBody = useMemo(
    () =>
      JSON.stringify({
        editing_id: existing ? existing.id : null,
        configuration: input,
        ...(defaultsDirty ? { defaults_environment: defaultsInput } : {}),
      }),
    [existing, input, defaultsDirty, defaultsInput],
  );
  // Wait for the catalog while a new column has no harness yet (a draft
  // without one would only report a missing command), and for an id: a blank
  // new form would otherwise open with errors about the empty fields.
  const previewEnabled = (state.harness !== undefined || catalog.status === "ready") && state.id.trim() !== "";

  useEffect(() => {
    if (!member || !previewEnabled) return;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      setPreviewState((prev) => ({ ...prev, key: previewBody, status: "loading" }));
      try {
        const res = await fetch(`/api/workspaces/${workspaceId}/project/preview-column`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Micro-Eval-Member": member },
          body: previewBody,
          signal: controller.signal,
        });
        if (!res.ok) throw new Error(await readError(res, text.serverStatus));
        const result = ColumnPreviewSchema.parse(await res.json());
        setPreviewState({ key: previewBody, status: "ready", result, error: null });
      } catch (err) {
        if (controller.signal.aborted) return;
        setPreviewState({
          key: previewBody,
          status: "error",
          result: null,
          error: zodMessage(err, text.previewFailed),
        });
      }
    }, PREVIEW_DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
    // `text` holds only constant strings per surface and language.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [member, previewEnabled, previewBody, workspaceId]);

  const mappedErrors = useMemo(
    () =>
      previewState.result
        ? mapPreviewErrors(previewState.result.errors, previewState.result.edited_index, previewState.result.configuration_ids)
        : NO_ERRORS,
    [previewState],
  );
  // While the project environment has unsaved edits, its problems belong to
  // the editor of those edits; otherwise they stay in the project list.
  const defaultsPreviewIssues = useMemo(
    () => (defaultsDirty ? mappedErrors.project.filter((issue) => pathUnder(issue.path, "defaults")) : []),
    [defaultsDirty, mappedErrors],
  );
  const previewErrors = useMemo(
    () =>
      defaultsDirty
        ? { ...mappedErrors, project: mappedErrors.project.filter((issue) => !pathUnder(issue.path, "defaults")) }
        : mappedErrors,
    [defaultsDirty, mappedErrors],
  );

  const preview: PreviewView = {
    status: !member ? "needs-member" : previewState.status,
    stale: previewState.key !== previewBody,
    result: previewState.result,
    error: previewState.error,
    errors: previewErrors,
    column: previewColumnFor(previewState.result, state.id),
  };

  // Problems of the edited column: what the last save attempt found plus what
  // the preview reports, without repeating the same message twice.
  const issues = useMemo(() => {
    const seen = new Set<string>();
    return [...clientIssues, ...previewErrors.mine].filter((issue) => {
      const key = `${issue.path}\u0000${issue.message}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  }, [clientIssues, previewErrors]);

  const update = useCallback((patch: Partial<ColumnFormState>) => setState((prev) => ({ ...prev, ...patch })), []);

  const updateEnvironment = useCallback(
    (patch: Partial<EnvironmentFormState>) =>
      setState((prev) => ({ ...prev, environment: { ...prev.environment, ...patch } })),
    [],
  );

  const updateMount = useCallback(
    (patch: Partial<ColumnFormState["mount"]>) => setState((prev) => ({ ...prev, mount: { ...prev.mount, ...patch } })),
    [],
  );

  const updateDefaults = useCallback(
    (patch: Partial<EnvironmentFormState>) => setDefaultsState((prev) => ({ ...prev, ...patch })),
    [],
  );

  async function saveDefaults() {
    const memberName = getMemberName();
    if (!memberName) {
      setDefaultsError(text.setNameFirst);
      return;
    }
    const parsed = DefaultsInputSchema.safeParse({ environment: defaultsInput });
    if (!parsed.success) {
      setDefaultsClientIssues(
        parsed.error.issues.map((issue) => ({ path: issue.path.join("."), message: issue.message })),
      );
      return;
    }
    setDefaultsClientIssues([]);
    setDefaultsSaving(true);
    setDefaultsError(null);
    try {
      const res = await fetch(`/api/workspaces/${workspaceId}/project/defaults`, {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-Micro-Eval-Member": memberName },
        body: JSON.stringify(parsed.data),
      });
      if (!res.ok) throw new Error(await readError(res, text.serverStatus));
      const draft: ProjectDraft = await res.json();
      // What the file holds now is what the editor shows (a value the server
      // normalised, or a placeholder it kept, replaces what was typed).
      setDefaultsState(environmentFormFrom(draft.defaults.environment));
      onProjectUpdated?.(draft);
    } catch (err) {
      setDefaultsError(err instanceof Error ? err.message : text.saveFailed);
    } finally {
      setDefaultsSaving(false);
    }
  }

  const setName = useCallback((next: string) => {
    setState((prev) => ({ ...prev, name: next, id: prev.idTouched ? prev.id : slugifyId(next) }));
  }, []);

  const setId = useCallback((next: string) => setState((prev) => ({ ...prev, id: next, idTouched: true })), []);

  const setHarness = useCallback(
    (next: string) => setState((prev) => withHarness(prev, next, harnesses?.find((entry) => entry.id === next))),
    [harnesses],
  );

  const setParam = useCallback(
    (info: HarnessParamInfo, value: unknown) =>
      setState((prev) => ({ ...prev, params: withParam(prev.params, info, value) })),
    [],
  );

  function buildPayload(): { issues: FieldIssue[] } | { data: ReturnType<typeof ConfigurationInputSchema.parse> } {
    const envIssues = envLineIssues(state.envText);
    if (envIssues.length > 0) return { issues: envIssues };
    const parsed = ConfigurationInputSchema.safeParse(input);
    if (!parsed.success) {
      return {
        issues: parsed.error.issues.map((issue) => ({ path: issue.path.join(".") || "form", message: issue.message })),
      };
    }
    return { data: parsed.data };
  }

  async function submitWithMember(memberName: string) {
    const result = buildPayload();
    if ("issues" in result) {
      setClientIssues(result.issues);
      return;
    }
    setClientIssues([]);
    setSaving(true);
    setSubmitError(null);
    try {
      const res = await fetch(`/api/workspaces/${workspaceId}/project/configurations`, {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-Micro-Eval-Member": memberName },
        body: JSON.stringify(result.data),
      });
      if (!res.ok) throw new Error(await readError(res, text.serverStatus));
      const draft: ProjectDraft = await res.json();
      onSaved(draft);
    } catch (err) {
      setSubmitError(err instanceof Error ? err.message : text.saveFailed);
    } finally {
      setSaving(false);
    }
  }

  function submit() {
    const result = buildPayload();
    if ("issues" in result) {
      setClientIssues(result.issues);
      return;
    }
    setClientIssues([]);
    const stored = getMemberName();
    if (!stored) {
      setShowNameInput(true);
      setSubmitError(text.setNameFirst);
      return;
    }
    void submitWithMember(stored);
  }

  function submitAfterName(memberName: string) {
    setShowNameInput(false);
    setSubmitError(null);
    void submitWithMember(memberName);
  }

  return {
    state,
    update,
    updateEnvironment,
    updateMount,
    defaults: {
      state: defaultsState,
      update: updateDefaults,
      dirty: defaultsDirty,
      saving: defaultsSaving,
      error: defaultsError,
      issues: [...defaultsClientIssues, ...defaultsPreviewIssues].map((issue) => ({
        ...issue,
        path: issue.path.replace(/^defaults\.environment\.?/, "").replace(/^environment\.?/, ""),
      })),
      save: saveDefaults,
    },
    setName,
    setId,
    setHarness,
    setParam,
    harness,
    harnessInfo,
    catalog,
    subjects,
    reloadCatalog: loadCatalog,
    reloadSubjects: loadSubjects,
    preview,
    issues,
    issuesFor: (field: string) => issuesFor(issues, field),
    unplaced: unplacedIssues(issues, harness),
    isEdit: existing !== null,
    saving,
    submitError,
    showNameInput,
    submit,
    submitAfterName,
  };
}

export type ColumnForm = ReturnType<typeof useColumnForm>;
