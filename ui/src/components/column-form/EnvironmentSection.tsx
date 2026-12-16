"use client";

/**
 * Environment section of the component form (GRO-1298): this column's own
 * isolation_level / trust_level / network_policy / resource_limits, each with
 * the effective value and the layer it comes from, and the project-level
 * defaults every column inherits.
 *
 * The effective values and their source layer come from the preview (the
 * planner's own lookup); this component only displays them. Whether a value
 * is acceptable is decided by Python, so the limit inputs are plain text.
 */
import type { FieldIssue, EnvironmentEnumField, EnvironmentFormState } from "@/lib/column-form";
import { ENVIRONMENT_CHOICES, ENVIRONMENT_ENUM_FIELDS } from "@/lib/column-form";
import type { EnvironmentPreview, EnvironmentSource } from "@/lib/preview-schema";
import type { ColumnForm } from "@/lib/use-column-form";
import type { ColumnFormStyles } from "./styles";

type FieldName = EnvironmentEnumField | "memory_mb" | "cpu_cores";

export interface EnvironmentLabels {
  title: string;
  /** Group of the column's own settings. */
  columnHeading: string;
  columnHint: string;
  /** First option of every enum select: no override on this layer. */
  inherit: string;
  fields: Record<FieldName, string>;
  limitsPlaceholder: string;
  effective: string;
  source: Record<EnvironmentSource, string>;
  variesByTask: string;
  notDeclared: string;
  noLimits: string;
  defaultsHeading: string;
  defaultsHint: string;
  defaultsUnsaved: string;
  saveDefaults: string;
  savingDefaults: string;
}

function effectiveText(field: keyof EnvironmentPreview, preview: EnvironmentPreview, labels: EnvironmentLabels): string {
  const entry = preview[field];
  if (entry.varies_by_task) return labels.variesByTask;
  if (field === "resource_limits") {
    const limits = entry.value !== null && typeof entry.value === "object" ? Object.entries(entry.value) : [];
    return limits.length === 0 ? labels.noLimits : limits.map(([key, value]) => `${key}=${value}`).join(", ");
  }
  return entry.value === null ? labels.notDeclared : String(entry.value);
}

function Effective({
  field,
  preview,
  labels,
  styles,
}: {
  field: keyof EnvironmentPreview;
  preview: EnvironmentPreview | null;
  labels: EnvironmentLabels;
  styles: ColumnFormStyles;
}) {
  if (preview === null) return null;
  return (
    <p className={styles.hint} data-testid={`env-effective-${field}`}>
      {labels.effective}: <span className="font-mono">{effectiveText(field, preview, labels)}</span>
      {" · "}
      <span data-testid={`env-source-${field}`} data-source={preview[field].source}>
        {labels.source[preview[field].source]}
      </span>
    </p>
  );
}

function IssueLines({ issues, styles }: { issues: FieldIssue[]; styles: ColumnFormStyles }) {
  return (
    <>
      {issues.map((issue, i) => (
        <p key={i} className={styles.error}>
          {issue.message}
        </p>
      ))}
    </>
  );
}

/** The four editable fields of one environment layer. */
function EnvironmentFields({
  idPrefix,
  value,
  onChange,
  preview,
  issuesFor,
  styles,
  labels,
}: {
  idPrefix: string;
  value: EnvironmentFormState;
  onChange: (patch: Partial<EnvironmentFormState>) => void;
  /** Effective values to show under each field; null on a layer that has no preview of its own. */
  preview: EnvironmentPreview | null;
  /** Issues of one field name below `environment` (path relative to the environment). */
  issuesFor: (field: string) => FieldIssue[];
  styles: ColumnFormStyles;
  labels: EnvironmentLabels;
}) {
  return (
    <div className="space-y-4">
      {ENVIRONMENT_ENUM_FIELDS.map((field) => {
        const id = `${idPrefix}-${field}`;
        const current = value[field];
        const choices = ENVIRONMENT_CHOICES[field];
        return (
          <div key={field} className={styles.field}>
            <label htmlFor={id} className={styles.label}>
              {labels.fields[field]}
            </label>
            <select id={id} value={current} onChange={(e) => onChange({ [field]: e.target.value })} className={styles.select}>
              <option value="">{labels.inherit}</option>
              {choices.map((choice) => (
                <option key={choice} value={choice}>
                  {choice}
                </option>
              ))}
              {current !== "" && !choices.includes(current) && <option value={current}>{current}</option>}
            </select>
            <Effective field={field} preview={preview} labels={labels} styles={styles} />
            <IssueLines issues={issuesFor(field)} styles={styles} />
          </div>
        );
      })}
      <div className={styles.field}>
        <span className={styles.label}>{labels.fields.memory_mb} / {labels.fields.cpu_cores}</span>
        <div className="grid grid-cols-2 gap-4">
          {(["memory_mb", "cpu_cores"] as const).map((field) => (
            <div key={field}>
              <label htmlFor={`${idPrefix}-${field}`} className={styles.hint}>
                {labels.fields[field]}
              </label>
              <input
                id={`${idPrefix}-${field}`}
                type="text"
                inputMode="decimal"
                value={value[field]}
                onChange={(e) => onChange({ [field]: e.target.value })}
                placeholder={labels.limitsPlaceholder}
                className={`${styles.input} font-mono tabular-nums`}
              />
            </div>
          ))}
        </div>
        <Effective field="resource_limits" preview={preview} labels={labels} styles={styles} />
        <IssueLines issues={issuesFor("resource_limits")} styles={styles} />
      </div>
    </div>
  );
}

export function EnvironmentSection({
  form,
  styles,
  labels,
}: {
  form: ColumnForm;
  styles: ColumnFormStyles;
  labels: EnvironmentLabels;
}) {
  const effective = form.preview.column?.environment ?? null;
  const columnIssues = (field: string) => form.issuesFor(`environment.${field}`);
  const defaultsIssues = (field: string) =>
    form.defaults.issues.filter((issue) => issue.path === field || issue.path.startsWith(`${field}.`));
  const wholeIssues = form.issuesFor("environment").filter((issue) => issue.path === "environment");

  return (
    <fieldset className="space-y-4" data-testid="environment-section">
      <legend className={styles.label}>{labels.title}</legend>
      <div className="space-y-3" data-testid="environment-column">
        <p className={styles.hint}>
          <span className="font-medium">{labels.columnHeading}.</span> {labels.columnHint}
        </p>
        <EnvironmentFields
          idPrefix="config-env"
          value={form.state.environment}
          onChange={form.updateEnvironment}
          preview={effective}
          issuesFor={columnIssues}
          styles={styles}
          labels={labels}
        />
        <IssueLines issues={wholeIssues} styles={styles} />
      </div>

      <details className={styles.box} data-testid="environment-defaults" open={form.defaults.dirty || undefined}>
        <summary className={`${styles.label} cursor-pointer`}>{labels.defaultsHeading}</summary>
        <div className="space-y-3 pt-2">
          <p className={styles.hint}>{labels.defaultsHint}</p>
          <EnvironmentFields
            idPrefix="defaults-env"
            value={form.defaults.state}
            onChange={form.defaults.update}
            preview={null}
            issuesFor={defaultsIssues}
            styles={styles}
            labels={labels}
          />
          <IssueLines issues={defaultsIssues("")} styles={styles} />
          {form.defaults.dirty && <p className={styles.hint}>{labels.defaultsUnsaved}</p>}
          {form.defaults.error && <p className={styles.error}>{form.defaults.error}</p>}
          <button
            type="button"
            data-testid="defaults-save"
            disabled={!form.defaults.dirty || form.defaults.saving}
            onClick={() => void form.defaults.save()}
            className={styles.secondaryButton}
          >
            {form.defaults.saving ? labels.savingDefaults : labels.saveDefaults}
          </button>
        </div>
      </details>
    </fieldset>
  );
}
