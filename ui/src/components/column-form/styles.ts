/**
 * Class strings a form surface hands to the shared column-form pieces, so
 * the same parameter editor and preview panel render in each surface's own
 * visual style.
 */
export interface ColumnFormStyles {
  field: string;
  label: string;
  input: string;
  select: string;
  checkbox: string;
  /** Small dim helper text. */
  hint: string;
  /** One-line validation message under a control. */
  error: string;
  /** Monospace block for an argv. */
  code: string;
  /** Bordered box around one preview column. */
  box: string;
  /** Box of the column being edited. */
  boxActive: string;
  /** Small pill (a differing dimension, a marker). */
  chip: string;
  /** Pill of a differing dimension. */
  chipDiff: string;
  /** Error bar for form-level or project-level problems. */
  errorBar: string;
  /** Warning bar. */
  warnBar: string;
  /** Secondary action button (for example "Save project defaults"). */
  secondaryButton: string;
}

/** Look of the production (dark neutral) form. */
export const LEGACY_STYLES: ColumnFormStyles = {
  field: "",
  label: "block text-sm font-medium text-neutral-300 mb-1.5",
  input:
    "w-full rounded border border-neutral-700 bg-neutral-900 px-3 py-2 text-sm text-neutral-100 placeholder-neutral-600 focus:border-blue-500 focus:outline-none",
  select:
    "w-full rounded border border-neutral-700 bg-neutral-900 px-3 py-2 text-sm text-neutral-100 focus:border-blue-500 focus:outline-none",
  checkbox: "h-4 w-4 shrink-0 rounded accent-blue-500",
  hint: "mt-1 text-xs text-neutral-500",
  error: "mt-1 text-xs text-red-400",
  code: "rounded border border-neutral-800 bg-neutral-950 px-3 py-2 font-mono text-xs text-neutral-300 break-all whitespace-pre-wrap",
  box: "rounded border border-neutral-800 bg-neutral-950/50 px-3 py-2 space-y-1.5",
  boxActive: "rounded border border-blue-700/70 bg-neutral-950/50 px-3 py-2 space-y-1.5",
  chip: "rounded-full bg-neutral-800 px-2 py-0.5 text-xs text-neutral-300",
  chipDiff: "rounded-full bg-amber-900/40 px-2 py-0.5 text-xs text-amber-300",
  errorBar: "rounded border border-red-900/60 bg-red-950/30 px-3 py-2 text-sm text-red-300",
  warnBar: "rounded border border-amber-900/60 bg-amber-950/30 px-3 py-2 text-sm text-amber-300",
  secondaryButton:
    "rounded bg-neutral-700 px-3 py-1.5 text-sm font-medium text-white hover:bg-neutral-600 transition-colors disabled:cursor-not-allowed disabled:opacity-50",
};
