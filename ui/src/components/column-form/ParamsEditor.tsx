"use client";

/**
 * Parameter form of one harness, generated from the harness catalog's
 * parameter table (GRO-1297). The catalog gives the control kind, the
 * default and the choices; this component only edits values. Whether a value
 * is acceptable is decided by Python (the preview), so the min / max of an
 * integer parameter are control hints and nothing is rejected here.
 */
import { useState } from "react";
import type { HarnessInfo, HarnessParamInfo } from "@/lib/harness-schema";
import { paramEffectiveValue } from "@/lib/column-form";
import type { FieldIssue } from "@/lib/column-form";
import type { ColumnFormStyles } from "./styles";

export interface ParamsEditorLabels {
  /** First option of an enum select: the harness default. */
  defaultOption: (value: string) => string;
  /** Hint under an integer input: the harness default. */
  defaultHint: (value: string) => string;
}

function displayValue(value: unknown): string {
  return Array.isArray(value) ? (value.length === 0 ? "∅" : value.join(", ")) : String(value);
}

function IntegerParam({
  info,
  params,
  onChange,
  styles,
  labels,
  id,
}: {
  info: HarnessParamInfo;
  params: Record<string, unknown>;
  onChange: (info: HarnessParamInfo, value: unknown) => void;
  styles: ColumnFormStyles;
  labels: ParamsEditorLabels;
  id: string;
}) {
  // The text is local so a half-typed or cleared number is not replaced by
  // the default while the user is typing.
  const [text, setText] = useState(() =>
    Object.prototype.hasOwnProperty.call(params, info.name) ? String(params[info.name]) : "",
  );
  return (
    <input
      id={id}
      type="number"
      step={1}
      min={info.minimum ?? undefined}
      max={info.maximum ?? undefined}
      value={text}
      placeholder={labels.defaultHint(String(info.default))}
      onChange={(e) => {
        const next = e.target.value;
        setText(next);
        if (next.trim() === "") onChange(info, undefined);
        else {
          const numeric = Number(next);
          onChange(info, Number.isFinite(numeric) ? numeric : next);
        }
      }}
      className={`${styles.input} tabular-nums`}
    />
  );
}

export function ParamsEditor({
  harness,
  params,
  onChange,
  issues,
  styles,
  labels,
}: {
  harness: HarnessInfo;
  params: Record<string, unknown>;
  onChange: (info: HarnessParamInfo, value: unknown) => void;
  /** Issues under `params`, shown under the group. */
  issues: FieldIssue[];
  styles: ColumnFormStyles;
  labels: ParamsEditorLabels;
}) {
  if (harness.params.length === 0) return null;
  return (
    <div className="space-y-4" data-testid="params-editor">
      {harness.params.map((info) => {
        const id = `config-param-${info.name}`;
        const effective = paramEffectiveValue(info, params);
        return (
          <div key={info.name} className={styles.field}>
            <label htmlFor={id} className={styles.label} title={info.description}>
              {info.name}
            </label>
            {info.type === "integer" && (
              <IntegerParam
                key={`${harness.id}:${info.name}`}
                info={info}
                params={params}
                onChange={onChange}
                styles={styles}
                labels={labels}
                id={id}
              />
            )}
            {info.type === "enum" && (
              <select
                id={id}
                value={Object.prototype.hasOwnProperty.call(params, info.name) ? String(params[info.name]) : ""}
                onChange={(e) => onChange(info, e.target.value === "" ? undefined : e.target.value)}
                className={styles.select}
              >
                <option value="">{labels.defaultOption(displayValue(info.default))}</option>
                {info.choices.map((choice) => (
                  <option key={choice} value={choice}>
                    {choice}
                  </option>
                ))}
                {Object.prototype.hasOwnProperty.call(params, info.name) &&
                  !info.choices.includes(String(params[info.name])) && (
                    <option value={String(params[info.name])}>{String(params[info.name])}</option>
                  )}
              </select>
            )}
            {info.type === "enum_list" && (
              <div id={id} role="group" aria-label={info.name} className="flex flex-wrap gap-x-4 gap-y-1.5">
                {info.choices.map((choice) => {
                  const selected = Array.isArray(effective) ? (effective as unknown[]).includes(choice) : false;
                  return (
                    <label key={choice} className="inline-flex items-center gap-2 text-sm">
                      <input
                        type="checkbox"
                        checked={selected}
                        onChange={(e) => {
                          const current = Array.isArray(effective) ? (effective as unknown[]) : [];
                          const next = e.target.checked
                            ? [...current.filter((item) => item !== choice), choice]
                            : current.filter((item) => item !== choice);
                          // Catalog order keeps the saved list stable.
                          const ordered = [
                            ...info.choices.filter((item) => next.includes(item)),
                            ...next.filter((item) => !info.choices.includes(String(item))),
                          ];
                          onChange(info, ordered);
                        }}
                        className={styles.checkbox}
                      />
                      <span className="font-mono">{choice}</span>
                    </label>
                  );
                })}
              </div>
            )}
          </div>
        );
      })}
      {issues.map((issue, i) => (
        <p key={i} className={styles.error}>
          {issue.message}
        </p>
      ))}
    </div>
  );
}
