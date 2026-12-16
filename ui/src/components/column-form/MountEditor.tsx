"use client";

/**
 * Mount rules of a custom column (GRO-1298): where the user's own program
 * reads each kind of subject from. Three forms: a skill directory
 * (`target_dir`), an instructions file (`target_file`) and the prompt file
 * that reaches the program as the `{subject_file}` argv element.
 *
 * Only the declaration is edited here. Whether a path is acceptable, and
 * whether `{subject_file}` stands alone in the argv, is decided by Python and
 * comes back from the preview as errors on `mount.skill.target_dir`,
 * `mount.instructions.target_file` and `mount.prompt`.
 */
import type { FieldIssue } from "@/lib/column-form";
import type { ColumnForm } from "@/lib/use-column-form";
import type { ColumnFormStyles } from "./styles";

export interface MountLabels {
  title: string;
  hint: string;
  skillTargetDir: string;
  skillTargetDirPlaceholder: string;
  instructionsTargetFile: string;
  instructionsTargetFilePlaceholder: string;
  prompt: string;
  promptHint: string;
}

export function MountEditor({
  form,
  styles,
  labels,
}: {
  form: ColumnForm;
  styles: ColumnFormStyles;
  labels: MountLabels;
}) {
  const { mount } = form.state;
  const lines = (issues: FieldIssue[]) =>
    issues.map((issue, i) => (
      <p key={i} className={styles.error}>
        {issue.message}
      </p>
    ));
  const whole = form.issuesFor("mount").filter((issue) => issue.path === "mount");
  return (
    <fieldset className="space-y-4" data-testid="mount-editor">
      <legend className={styles.label}>{labels.title}</legend>
      <p className={styles.hint}>{labels.hint}</p>
      <div className={styles.field}>
        <label htmlFor="config-mount-skill" className={styles.label}>
          {labels.skillTargetDir}
        </label>
        <input
          id="config-mount-skill"
          type="text"
          value={mount.skillTargetDir}
          onChange={(e) => form.updateMount({ skillTargetDir: e.target.value })}
          placeholder={labels.skillTargetDirPlaceholder}
          spellCheck={false}
          className={`${styles.input} font-mono`}
        />
        {lines(form.issuesFor("mount.skill"))}
      </div>
      <div className={styles.field}>
        <label htmlFor="config-mount-instructions" className={styles.label}>
          {labels.instructionsTargetFile}
        </label>
        <input
          id="config-mount-instructions"
          type="text"
          value={mount.instructionsTargetFile}
          onChange={(e) => form.updateMount({ instructionsTargetFile: e.target.value })}
          placeholder={labels.instructionsTargetFilePlaceholder}
          spellCheck={false}
          className={`${styles.input} font-mono`}
        />
        {lines(form.issuesFor("mount.instructions"))}
      </div>
      <div className={styles.field}>
        <label className="inline-flex items-center gap-2 text-sm">
          <input
            id="config-mount-prompt"
            type="checkbox"
            checked={mount.prompt}
            onChange={(e) => form.updateMount({ prompt: e.target.checked })}
            className={styles.checkbox}
          />
          <span>{labels.prompt}</span>
        </label>
        <p className={styles.hint}>{labels.promptHint}</p>
        {lines(form.issuesFor("mount.prompt"))}
      </div>
      {lines(whole)}
    </fieldset>
  );
}
