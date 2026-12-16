"use client";

import { useState } from "react";
import { setMemberName as persistMemberName } from "@/lib/member-identity";
import { MAX_REPETITIONS, type ConfigurationDraft, type ProjectDraft } from "@/lib/project-schema";
import { CUSTOM_HARNESS, isDerivedHarness, subjectFromEntry, subjectKey, type Role } from "@/lib/column-form";
import { useColumnForm, type ColumnFormText } from "@/lib/use-column-form";
import { EnvironmentSection, type EnvironmentLabels } from "./column-form/EnvironmentSection";
import { MountEditor, type MountLabels } from "./column-form/MountEditor";
import { ParamsEditor, type ParamsEditorLabels } from "./column-form/ParamsEditor";
import { PreviewPanel, type PreviewLabels } from "./column-form/PreviewPanel";
import { LEGACY_STYLES } from "./column-form/styles";

interface ConfigurationFormProps {
  workspaceId: string;
  /** The project as last read: supplies the other columns for the preview. */
  project: ProjectDraft;
  existing: ConfigurationDraft | null;
  /** Start a new column as a copy of this one. */
  duplicateOf?: ConfigurationDraft | null;
  onCancel: () => void;
  onSaved: (draft: ProjectDraft) => void;
  /** The project defaults were saved while the form stays open. */
  onProjectUpdated?: (draft: ProjectDraft) => void;
}

const TEXT: ColumnFormText = {
  setNameFirst: "Set your name first",
  saveFailed: "Failed to save configuration",
  previewFailed: "Preview unavailable",
  serverStatus: (status) => `HTTP ${status}`,
  copySuffix: " copy",
};

const PARAMS_LABELS: ParamsEditorLabels = {
  defaultOption: (value) => `Default (${value})`,
  defaultHint: (value) => `default ${value}`,
};

const ENVIRONMENT_LABELS: EnvironmentLabels = {
  title: "Environment",
  columnHeading: "This column",
  columnHint: "Leave a field on Inherit to use the project defaults, then the task, then the built-in value.",
  inherit: "Inherit",
  fields: {
    isolation_level: "isolation_level",
    trust_level: "trust_level",
    network_policy: "network_policy",
    memory_mb: "memory_mb",
    cpu_cores: "cpu_cores",
  },
  limitsPlaceholder: "inherit",
  effective: "Effective",
  source: {
    column: "from this column",
    defaults: "from project defaults",
    task: "from the task file",
    builtin: "built-in default",
  },
  variesByTask: "differs between tasks",
  notDeclared: "not declared (the provider decides)",
  noLimits: "no limits",
  defaultsHeading: "Project defaults",
  defaultsHint: "Apply to every column that does not set the field itself. Saved on their own, separately from this column.",
  defaultsUnsaved: "Unsaved. The preview already uses these values for every column.",
  saveDefaults: "Save project defaults",
  savingDefaults: "Saving…",
};

const MOUNT_LABELS: MountLabels = {
  title: "Mount",
  hint: "Where your program reads each kind of subject from. Leave a kind empty if the column does not use it.",
  skillTargetDir: "Skill directory (target_dir)",
  skillTargetDirPlaceholder: "e.g. .my-agent/skills",
  instructionsTargetFile: "Instructions file (target_file)",
  instructionsTargetFilePlaceholder: "e.g. AGENT.md",
  prompt: "Prompt file ({subject_file})",
  promptHint: "The prompt file path reaches the program as the argv line {subject_file}, on a line of its own.",
};

const PREVIEW_LABELS: PreviewLabels = {
  title: "Preview",
  updating: "Updating…",
  failed: "Preview failed",
  valid: "valid",
  invalid: "has errors",
  thisColumn: "this column",
  baseline: "baseline",
  comparedWith: (baselineId) => `Compared with ${baselineId}:`,
  differsIn: "differs in",
  noDifference: "no difference",
  differenceUnknown: "Dimensions unknown until the errors are fixed",
  customArgv: "Runs the argv written for this column",
  argvUnavailable: "No argv yet",
  projectProblems: "Project-level problems",
  warnings: "Warnings",
  dimension: {
    harness: "harness",
    agent: "agent (harness, model, params)",
    model: "model",
    params: "params",
    subject: "subject",
    environment: "environment",
  },
  noColumns: "Nothing to preview yet.",
};

/** Small numeric stepper — used for repetitions and max turns (enum-like small integers). */
function Stepper({
  value,
  min,
  max = Number.POSITIVE_INFINITY,
  onChange,
  id,
}: {
  value: number;
  min: number;
  max?: number;
  onChange: (next: number) => void;
  id?: string;
}) {
  return (
    <div className="inline-flex items-center rounded border border-neutral-700 bg-neutral-900">
      <button
        type="button"
        onClick={() => onChange(Math.max(min, value - 1))}
        className="px-2.5 py-1.5 text-neutral-400 hover:text-neutral-100"
        aria-label="decrease"
      >
        −
      </button>
      <input
        id={id}
        type="number"
        min={min}
        max={Number.isFinite(max) ? max : undefined}
        value={value}
        onChange={(e) => {
          const next = parseInt(e.target.value, 10);
          onChange(Number.isNaN(next) ? min : Math.min(max, Math.max(min, next)));
        }}
        className="w-14 border-x border-neutral-700 bg-transparent px-2 py-1.5 text-center text-sm text-neutral-100 focus:outline-none [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
      />
      <button
        type="button"
        onClick={() => onChange(Math.min(max, value + 1))}
        className="px-2.5 py-1.5 text-neutral-400 hover:text-neutral-100"
        aria-label="increase"
      >
        +
      </button>
    </div>
  );
}

function SegmentedControl<T extends string>({
  options,
  value,
  onChange,
}: {
  options: { value: T; label: string }[];
  value: T;
  onChange: (next: T) => void;
}) {
  return (
    <div className="inline-flex rounded border border-neutral-700 bg-neutral-900 p-0.5">
      {options.map((opt) => (
        <button
          key={opt.value}
          type="button"
          aria-pressed={value === opt.value}
          onClick={() => onChange(opt.value)}
          className={`rounded px-3 py-1 text-sm transition-colors ${
            value === opt.value ? "bg-blue-600 text-white" : "text-neutral-400 hover:text-neutral-100"
          }`}
        >
          {opt.label}
        </button>
      ))}
    </div>
  );
}


const styles = LEGACY_STYLES;
const inputClass = styles.input;
const labelClass = styles.label;

export function ConfigurationForm({
  workspaceId,
  project,
  existing,
  duplicateOf = null,
  onCancel,
  onSaved,
  onProjectUpdated,
}: ConfigurationFormProps) {
  const form = useColumnForm({ workspaceId, project, existing, duplicateOf, text: TEXT, onSaved, onProjectUpdated });
  const { state, update, catalog, subjects, harness, harnessInfo } = form;
  const [nameDraft, setNameDraft] = useState("");

  const derived = isDerivedHarness(harness);
  const shownHarness = harness ?? CUSTOM_HARNESS;
  const catalogHarnesses = catalog.status === "ready" ? catalog.value : [];
  const harnessKnown = catalogHarnesses.some((entry) => entry.id === shownHarness);

  const listing = subjects.status === "ready" ? subjects.value : null;
  const currentKey = state.subject ? subjectKey(state.subject) : "";
  const listedKeys = new Set((listing?.subjects ?? []).map((entry) => entry.id));
  const subjectGroups = new Map<string, NonNullable<typeof listing>["subjects"]>();
  for (const entry of listing?.subjects ?? []) {
    subjectGroups.set(entry.alias, [...(subjectGroups.get(entry.alias) ?? []), entry]);
  }

  function handleHarnessChange(next: string) {
    // An argv-only column already reads as "custom"; keep it undeclared.
    if (next === CUSTOM_HARNESS && state.harness === null) return;
    form.setHarness(next);
  }

  function handleSubjectChange(key: string) {
    if (key === "") {
      update({ subject: null });
      return;
    }
    if (state.subject && key === currentKey) return;
    const entry = listing?.subjects.find((candidate) => candidate.id === key);
    if (entry) update({ subject: subjectFromEntry(entry) });
  }

  function handleSubmit(e: React.SyntheticEvent<HTMLFormElement>) {
    e.preventDefault();
    form.submit();
  }

  // Not a nested <form>: browsers drop an inner form element, so the
  // fallback is a plain group whose button and Enter key call this
  // directly (round-12 review, 2026-09-13).
  function handleSaveName(e?: React.SyntheticEvent) {
    e?.preventDefault();
    const trimmed = nameDraft.trim();
    if (!trimmed) return;
    persistMemberName(trimmed);
    form.submitAfterName(trimmed);
  }

  const title = existing ? "Edit configuration" : duplicateOf ? "Duplicate configuration" : "Add configuration";
  const idError = form.issuesFor("id")[0]?.message;
  const nameError = form.issuesFor("name")[0]?.message;
  const timeoutError = form.issuesFor("agent.timeout_s")[0]?.message;
  const commandErrors = form.issuesFor("agent.command");
  const harnessErrors = form.issuesFor("harness");
  const modelErrors = form.issuesFor("model");
  const subjectErrors = form.issuesFor("subject");
  const envErrors = form.issuesFor("agent.env");
  const secretErrors = form.issuesFor("agent.required_secrets");
  const repetitionErrors = form.issuesFor("repetitions");

  return (
    <form onSubmit={handleSubmit} className="max-w-2xl space-y-5">
      <div className="flex items-center justify-between">
        <h3 className="text-base font-medium">{title}</h3>
        <button type="button" onClick={onCancel} className="text-sm text-neutral-400 hover:text-neutral-200">
          Cancel
        </button>
      </div>

      <div>
        <label htmlFor="config-name" className={labelClass}>
          Name <span className="text-red-400">*</span>
        </label>
        <input
          id="config-name"
          type="text"
          value={state.name}
          onChange={(e) => form.setName(e.target.value)}
          placeholder="e.g. Claude Code baseline"
          className={inputClass}
        />
        {nameError && <p className={styles.error}>{nameError}</p>}
      </div>

      <div>
        <label htmlFor="config-id" className={labelClass}>
          Id <span className="text-red-400">*</span>
        </label>
        <input
          id="config-id"
          type="text"
          value={state.id}
          onChange={(e) => form.setId(e.target.value)}
          placeholder="e.g. claude-baseline"
          readOnly={Boolean(existing)}
          aria-readonly={Boolean(existing)}
          className={`${inputClass} font-mono ${existing ? "cursor-not-allowed opacity-60" : ""}`}
        />
        {existing && (
          <p className={styles.hint}>Id cannot change while editing; create a new configuration instead.</p>
        )}
        {idError && <p className={styles.error}>{idError}</p>}
      </div>

      <div>
        <label className={labelClass}>Role</label>
        <SegmentedControl<Role>
          value={state.role}
          onChange={(role) => update({ role })}
          options={[
            { value: "none", label: "None" },
            { value: "baseline", label: "Baseline" },
            { value: "candidate", label: "Candidate" },
          ]}
        />
      </div>

      <div>
        <label htmlFor="config-repetitions" className={labelClass}>
          Repetitions
        </label>
        <Stepper
          id="config-repetitions"
          value={state.repetitions}
          min={1}
          max={MAX_REPETITIONS}
          onChange={(repetitions) => update({ repetitions })}
        />
        {repetitionErrors.map((issue, i) => (
          <p key={i} className={styles.error}>
            {issue.message}
          </p>
        ))}
      </div>

      <div>
        <label htmlFor="config-harness" className={labelClass}>
          Harness
        </label>
        <select
          id="config-harness"
          value={shownHarness}
          onChange={(e) => handleHarnessChange(e.target.value)}
          disabled={catalog.status !== "ready"}
          className={styles.select}
        >
          {catalog.status !== "ready" && <option value={shownHarness}>{shownHarness}</option>}
          {catalogHarnesses.map((entry) => (
            <option key={entry.id} value={entry.id}>
              {entry.display_name}
            </option>
          ))}
          {catalog.status === "ready" && !harnessKnown && <option value={shownHarness}>{shownHarness}</option>}
        </select>
        {catalog.status === "loading" && <p className={styles.hint}>Loading the harness catalog…</p>}
        {catalog.status === "error" && (
          <p className={styles.error}>
            Harness catalog unavailable: {catalog.message}{" "}
            <button type="button" onClick={() => void form.reloadCatalog()} className="underline">
              Retry
            </button>
          </p>
        )}
        {harnessErrors.map((issue, i) => (
          <p key={i} className={styles.error}>
            {issue.message}
          </p>
        ))}
      </div>

      <div>
        <label htmlFor="config-model" className={labelClass}>
          Model
        </label>
        <input
          id="config-model"
          type="text"
          list="config-model-suggestions"
          value={state.model}
          onChange={(e) => update({ model: e.target.value })}
          disabled={harnessInfo !== null && !harnessInfo.accepts_model}
          placeholder={
            harnessInfo !== null && !harnessInfo.accepts_model ? "this harness takes no model" : "leave empty for the CLI default"
          }
          className={inputClass}
        />
        <datalist id="config-model-suggestions">
          {(harnessInfo?.model_suggestions ?? []).map((suggestion) => (
            <option key={suggestion} value={suggestion} />
          ))}
        </datalist>
        {modelErrors.map((issue, i) => (
          <p key={i} className={styles.error}>
            {issue.message}
          </p>
        ))}
      </div>

      <div>
        <label htmlFor="config-subject" className={labelClass}>
          Subject
        </label>
        <select
          id="config-subject"
          value={currentKey}
          onChange={(e) => handleSubjectChange(e.target.value)}
          disabled={subjects.status === "loading"}
          className={styles.select}
        >
          <option value="">None</option>
          {state.subject && !listedKeys.has(currentKey) && (
            <option value={currentKey}>
              {currentKey} (current, kind {state.subject.kind})
            </option>
          )}
          {Array.from(subjectGroups.entries()).map(([alias, entries]) => (
            <optgroup key={alias} label={alias}>
              {entries.map((entry) => (
                <option key={entry.id} value={entry.id}>
                  {entry.name}
                  {entry.version ? ` (${entry.version})` : ""} — {entry.relative_path}
                </option>
              ))}
            </optgroup>
          ))}
        </select>
        {subjects.status === "loading" && <p className={styles.hint}>Loading the subject list…</p>}
        {subjects.status === "error" && (
          <p className={styles.error}>
            Subject list unavailable: {subjects.message}{" "}
            <button type="button" onClick={() => void form.reloadSubjects()} className="underline">
              Retry
            </button>
          </p>
        )}
        {state.subject && (
          <p data-testid="config-subject-current" className={`${styles.hint} font-mono break-all`}>
            {currentKey} (kind {state.subject.kind}
            {state.subject.version ? `, version ${state.subject.version}` : ""})
          </p>
        )}
        {subjectErrors.map((issue, i) => (
          <p key={i} className={styles.error}>
            {issue.message}
          </p>
        ))}
      </div>

      {derived && harnessInfo && (
        <ParamsEditor
          key={harnessInfo.id}
          harness={harnessInfo}
          params={state.params}
          onChange={form.setParam}
          issues={form.issuesFor("params")}
          styles={styles}
          labels={PARAMS_LABELS}
        />
      )}

      {!derived && (
        <>
          <div>
            <label htmlFor="config-argv" className={labelClass}>
              Argv <span className="text-red-400">*</span>
            </label>
            <textarea
              id="config-argv"
              value={state.argvLines}
              onChange={(e) => update({ argvLines: e.target.value })}
              rows={4}
              spellCheck={false}
              placeholder={"one argument per line, e.g.\npython\nagent.py"}
              className={`${inputClass} font-mono resize-y`}
            />
            {commandErrors.map((issue, i) => (
              <p key={i} className={styles.error}>
                {issue.message}
              </p>
            ))}
          </div>
          <div className="grid grid-cols-2 gap-4">
            <div>
              <label htmlFor="config-input-mode" className={labelClass}>
                Input mode
              </label>
              <select
                id="config-input-mode"
                value={state.inputMode}
                onChange={(e) => update({ inputMode: e.target.value as "stdin" | "file" })}
                className={inputClass}
              >
                <option value="stdin">stdin</option>
                <option value="file">file</option>
              </select>
            </div>
            <div>
              <label htmlFor="config-output-mode" className={labelClass}>
                Output mode
              </label>
              <select
                id="config-output-mode"
                value={state.outputMode}
                onChange={(e) => update({ outputMode: e.target.value as "stdout" | "file" | "directory" })}
                className={inputClass}
              >
                <option value="stdout">stdout</option>
                <option value="file">file</option>
                <option value="directory">directory</option>
              </select>
            </div>
          </div>
          <MountEditor form={form} styles={styles} labels={MOUNT_LABELS} />
        </>
      )}

      <div>
        <label htmlFor="config-timeout" className={labelClass}>
          Timeout (seconds)
        </label>
        <input
          id="config-timeout"
          type="number"
          min={1}
          value={state.timeoutS}
          onChange={(e) => {
            const next = Number(e.target.value);
            update({ timeoutS: Number.isNaN(next) ? state.timeoutS : next, timeoutTouched: true });
          }}
          className={inputClass}
        />
        {timeoutError && <p className={styles.error}>{timeoutError}</p>}
      </div>

      <div>
        <label htmlFor="config-env" className={labelClass}>
          Environment variables
        </label>
        <textarea
          id="config-env"
          value={state.envText}
          onChange={(e) => update({ envText: e.target.value })}
          rows={3}
          spellCheck={false}
          placeholder={"one KEY=VALUE per line"}
          className={`${inputClass} font-mono resize-y`}
        />
        {state.droppedSecretEnvKeys.length > 0 && (
          <p data-testid="config-env-dropped" className={styles.hint}>
            Not copied: {state.droppedSecretEnvKeys.join(", ")} held a secret value. Declare the secret under
            Required secrets instead.
          </p>
        )}
        {envErrors.map((issue, i) => (
          <p key={i} className={styles.error}>
            {issue.message}
          </p>
        ))}
      </div>

      <div>
        <label htmlFor="config-secrets" className={labelClass}>
          Required secrets
        </label>
        <textarea
          id="config-secrets"
          value={state.secretsText}
          onChange={(e) => update({ secretsText: e.target.value })}
          rows={2}
          spellCheck={false}
          placeholder={"one MICRO_EVAL_SECRET_* name per line"}
          className={`${inputClass} font-mono resize-y`}
        />
        <p className={styles.hint}>
          Only the secret name is sent — never the value. The value must already be set in the server&apos;s
          environment.
        </p>
        {secretErrors.map((issue, i) => (
          <p key={i} className={styles.error}>
            {issue.message}
          </p>
        ))}
      </div>

      <EnvironmentSection form={form} styles={styles} labels={ENVIRONMENT_LABELS} />

      <PreviewPanel
        view={form.preview}
        columnId={state.id}
        styles={styles}
        labels={PREVIEW_LABELS}
        needsMember={
          <p className={styles.hint}>
            Set your name (top-right, or on first save) to see the preview of the argv each column will run.
          </p>
        }
      />

      {form.unplaced.length > 0 && (
        <div className={styles.errorBar} data-testid="config-unplaced-errors">
          <ul className="list-disc space-y-0.5 pl-4">
            {form.unplaced.map((issue, i) => (
              <li key={i}>
                {issue.path ? `${issue.path}: ` : ""}
                {issue.message}
              </li>
            ))}
          </ul>
        </div>
      )}

      {form.submitError && <p className="text-sm text-red-400">{form.submitError}</p>}

      {form.showNameInput && (
        <div role="group" aria-label="Your name" className="flex items-center gap-2">
          <input
            type="text"
            autoFocus
            value={nameDraft}
            onChange={(e) => setNameDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") handleSaveName(e);
            }}
            placeholder="Your name"
            className="rounded border border-neutral-700 bg-neutral-900 px-2 py-1 text-sm text-neutral-100"
          />
          <button
            type="button"
            onClick={() => handleSaveName()}
            className="rounded bg-neutral-700 px-2 py-1 text-xs font-medium text-white hover:bg-neutral-600 transition-colors"
          >
            Save &amp; Submit
          </button>
        </div>
      )}

      <div className="flex items-center gap-3 pt-2">
        <button
          type="submit"
          disabled={form.saving}
          className="rounded bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-500 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {form.saving ? "Saving…" : "Save configuration"}
        </button>
        <button type="button" onClick={onCancel} className="text-sm text-neutral-400 hover:text-neutral-200 transition-colors">
          Cancel
        </button>
      </div>
    </form>
  );
}
