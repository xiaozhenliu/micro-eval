"use client";

/**
 * Preview of the project's columns next to the form (GRO-1297). It shows what
 * `micro-eval config preview` returned and nothing else: the derived argv of
 * every column, the dimensions in which each column differs from the
 * baseline, the warnings and the errors that are not attached to a field of
 * the edited column. The browser derives and validates nothing.
 */
import type { PreviewView } from "@/lib/use-column-form";
import { formatArgv } from "@/lib/form-helpers";
import type { ColumnFormStyles } from "./styles";

export interface PreviewLabels {
  title: string;
  updating: string;
  failed: string;
  valid: string;
  invalid: string;
  thisColumn: string;
  baseline: string;
  /** Column compared with this baseline id. */
  comparedWith: (baselineId: string) => string;
  differsIn: string;
  noDifference: string;
  differenceUnknown: string;
  customArgv: string;
  argvUnavailable: string;
  projectProblems: string;
  warnings: string;
  /** Dimension name as shown for the preview's `differing_dimensions` values. */
  dimension: Record<string, string>;
  noColumns: string;
}

export function PreviewPanel({
  view,
  columnId,
  styles,
  labels,
  needsMember,
}: {
  view: PreviewView;
  /** Id of the column being edited. */
  columnId: string;
  styles: ColumnFormStyles;
  labels: PreviewLabels;
  /** Shown when the route cannot be called yet because no member name is stored. */
  needsMember: React.ReactNode;
}) {
  if (view.status === "needs-member") return <div data-testid="preview-needs-member">{needsMember}</div>;

  const result = view.result;
  return (
    <div className="space-y-3" data-testid="preview-panel" aria-live="polite">
      <div className="flex flex-wrap items-center gap-2">
        <span className={styles.label}>{labels.title}</span>
        {(view.status === "loading" || (view.stale && view.status !== "idle")) && (
          <span className={styles.hint} data-testid="preview-updating">
            {labels.updating}
          </span>
        )}
        {result && !view.stale && (
          <span className={result.valid ? styles.chip : styles.chipDiff}>
            {result.valid ? labels.valid : labels.invalid}
          </span>
        )}
      </div>

      {view.status === "error" && (
        <p className={styles.errorBar} data-testid="preview-failed">
          {labels.failed}: {view.error}
        </p>
      )}

      {result && result.columns.length === 0 && <p className={styles.hint}>{labels.noColumns}</p>}

      {result?.columns.map((column) => {
        const mine = column.id === columnId;
        const isBaseline = column.id === result.baseline_id;
        return (
          <div
            key={column.id}
            className={mine ? styles.boxActive : styles.box}
            data-testid={`preview-column-${column.id}`}
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono text-sm">{column.id}</span>
              <span className={styles.chip}>{column.harness}</span>
              {column.model && <span className={styles.chip}>{column.model}</span>}
              {isBaseline && <span className={styles.chip}>{labels.baseline}</span>}
              {mine && <span className={styles.chip}>{labels.thisColumn}</span>}
            </div>
            {column.argv ? (
              <pre className={styles.code} data-testid={`preview-argv-${column.id}`}>
                {formatArgv(column.argv)}
              </pre>
            ) : (
              <p className={styles.hint}>{labels.customArgv}</p>
            )}
            {!isBaseline && (
              <div className="flex flex-wrap items-center gap-1.5" data-testid={`preview-diff-${column.id}`}>
                {column.differing_dimensions === null ? (
                  <span className={styles.hint}>{labels.differenceUnknown}</span>
                ) : column.differing_dimensions.length === 0 ? (
                  <span className={styles.hint}>
                    {result.baseline_id ? labels.comparedWith(result.baseline_id) : ""} {labels.noDifference}
                  </span>
                ) : (
                  <>
                    <span className={styles.hint}>
                      {result.baseline_id ? labels.comparedWith(result.baseline_id) : ""} {labels.differsIn}
                    </span>
                    {column.differing_dimensions.map((dimension) => (
                      <span key={dimension} className={styles.chipDiff}>
                        {labels.dimension[dimension] ?? dimension}
                      </span>
                    ))}
                  </>
                )}
              </div>
            )}
          </div>
        );
      })}

      {view.errors.project.length > 0 && (
        <div className={styles.errorBar} data-testid="preview-project-errors">
          <p className="font-medium">{labels.projectProblems}</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-4">
            {view.errors.project.map((issue, i) => (
              <li key={i}>
                {issue.path ? <span className="font-mono">{issue.path}: </span> : null}
                {issue.message}
              </li>
            ))}
          </ul>
        </div>
      )}

      {view.errors.others.length > 0 && (
        <div className={styles.errorBar} data-testid="preview-other-errors">
          <ul className="list-disc space-y-0.5 pl-4">
            {view.errors.others.map((issue, i) => (
              <li key={i}>
                <span className="font-mono">{issue.columnId ?? "?"}</span>
                {issue.path ? <span className="font-mono">.{issue.path}</span> : null}: {issue.message}
              </li>
            ))}
          </ul>
        </div>
      )}

      {result && result.warnings.length > 0 && (
        <div className={styles.warnBar} data-testid="preview-warnings">
          <p className="font-medium">{labels.warnings}</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-4">
            {result.warnings.map((warning, i) => (
              <li key={i}>{warning}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
