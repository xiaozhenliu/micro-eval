# eval.yaml Schema Reference

Every micro-eval project is driven by a single `eval.yaml` file. This file declares what to evaluate (tasks), how to evaluate it (configurations), and under what conditions results are trustworthy (guardrails, evaluation contract).

::: tip File location
By convention, `eval.yaml` lives at the project root alongside your tasks directory. Run `micro-eval init` to generate a commented starter file.
:::

## Minimal example

```yaml
project_name: my-agent-eval
description: Compare v1 vs v2 of my coding agent

configurations:
  - id: v1-baseline
    name: "Agent v1 (baseline)"
    role: baseline
    agent:
      command: ["python", "agent_v1.py"]

  - id: v2-candidate
    name: "Agent v2 (candidate)"
    role: candidate
    agent:
      command: ["python", "agent_v2.py"]

tasks_dir: tasks
```

## Full annotated example

```yaml
project_name: coding-agent-eval
description: "Phase 3 evaluation: tool-use improvements"

configurations:
  - id: gpt4o-baseline
    name: "GPT-4o (baseline)"
    role: baseline
    repetitions: 3
    agent:
      name: coding-agent
      command: ["uv", "run", "agent.py", "--model", "gpt-4o"]
      input_mode: stdin
      output_mode: stdout
      timeout_s: 120.0
      env:
        LOG_LEVEL: "info"
      required_secrets:
        - MICRO_EVAL_SECRET_OPENAI_KEY
    parameters:
      temperature: 0.0

  - id: sonnet-candidate
    name: "Claude Sonnet (candidate)"
    role: candidate
    repetitions: 3
    agent:
      name: coding-agent
      command: ["uv", "run", "agent.py", "--model", "claude-sonnet-4-5"]
      input_mode: stdin
      output_mode: stdout
      timeout_s: 120.0
      required_secrets:
        - MICRO_EVAL_SECRET_ANTHROPIC_KEY
    # The only experimental variable for this column: a skill directory
    # mounted into each cell workspace at .claude/skills/my-skill/.
    subject:
      kind: skill
      root: project
      path: skills/my-skill
      version: "1.2"

tasks_dir: tasks
output_dir: .micro-eval/runs

guardrails:
  max_concurrency: 4
  timeout_s: 300.0
  output_cap_bytes: 10485760
  artifact_cap_bytes: 52428800
  stop_on_cell_error: false
  randomize_execution_order: false

evaluation:
  comparison_subject: "tool-use accuracy on file tasks"
  task_set_version: "v1.2"
  success_criteria:
    - "exit code 0 on all tasks"
    - "no regressions vs baseline"
  decision_threshold: 0.05
  inconclusive_policy: warn
  min_repetitions: 3
  required_evaluators:
    - validator
    - judge
  denominator_policy: include_failed

trace:
  enabled: true
  provider: langfuse

judge:
  enabled: true
  provider: deepeval
  model: gpt-4o
  temperature: 0.0
  pass_threshold: 0.7
  required_secrets:
    - MICRO_EVAL_SECRET_OPENAI_KEY
```

---

## Top-level fields

| Field | Type | Default | Required | Description |
|---|---|---|---|---|
| `project_name` | `string` | `"unnamed"` | No | Human-readable project label, used in reports and UI. |
| `description` | `string` | `""` | No | Free-text description shown in the run summary and report header. |
| `configurations` | `ConfigurationSpec[]` | — | **Yes** | One or more agent configurations to evaluate. At least one entry required. |
| `defaults` | [`ProjectDefaults`](#environment-per-column-isolation) | `null` | No | Project-wide defaults. Currently only `defaults.environment`, the fallback for every column that does not declare its own `environment`. |
| `tasks` | `string[]` | `[]` | No | Explicit list of task YAML file paths. Takes precedence over `tasks_dir` when both are set. |
| `tasks_dir` | `string` | `"tasks"` | No | Directory scanned for `*.yaml` task files. Ignored when `tasks` is non-empty. |
| `output_dir` | `string` | `".micro-eval/runs"` | No | Where run results are written. Must be a relative path with no `..` segments. |
| `guardrails` | [`Guardrails`](#guardrails) | *(see below)* | No | Resource and safety limits applied to every cell in the run matrix. |
| `evaluation` | [`EvaluationContract`](#evaluationcontract) | *(see below)* | No | How results are compared and what constitutes a decision. |
| `trace` | [`TraceConfig`](#traceconfig) | *(see below)* | No | Observability settings for capturing execution traces. |
| `judge` | [`JudgeConfig`](#judgeconfig) | *(see below)* | No | LLM-as-judge configuration for automatic scoring. |

---

## ConfigurationSpec

A configuration is one column in the result matrix — it fully specifies the agent program, its parameters, and how many times each task should be repeated.

```yaml{4,9-11,13-17}
configurations:
  - id: my-agent-v2          # required, path-safe identifier
    name: "My Agent v2"      # required, display name
    role: candidate          # baseline or candidate
    repetitions: 3           # run each task 3 times
    agent:
      command: ["python", "agent.py"]
    parameters:
      temperature: 0.2       # passed to your agent via env or stdin metadata
      max_tokens: 1024
    subject:                 # the experimental variable: what gets mounted
      kind: skill
      root: project          # subject root alias; default "project"
      path: skills/my-skill  # relative path inside that root
      version: "1.2"         # informational; SKILL.md frontmatter wins
```

| Field | Type | Default | Required | Description |
|---|---|---|---|---|
| `id` | `string` | — | **Yes** | Unique identifier for this configuration. Allowed characters: `A-Z a-z 0-9 _ . : -`. Used in file paths and report keys. |
| `name` | `string` | — | **Yes** | Display name shown in the UI and reports. |
| `role` | `string \| null` | `null` | No | Declares this configuration as `baseline` or `candidate`. Used by decision logic to compute regression/improvement. |
| `repetitions` | `integer` | `1` | No | Number of times each task is run for this configuration. Range: `1` to `100`. Higher values reduce variance. A run may also have at most 2000 cells in total (tasks × repetitions, summed over all columns); over the limit is a validation error. |
| `harness` | `string \| null` | `null` | No | Component catalog entry: `claude-code`, `codex-cli`, `echo`, or `custom`. Omitted means an argv-style column, read as `custom`. See [Harness components](#harness-components). |
| `model` | `string \| null` | `null` | No | Free-text model name for `claude-code` and `codex-cli` (1-200 characters, no control characters). Not accepted for `echo` or `custom`. |
| `params` | `dict` | `{}` | No | Harness parameters, validated against the harness's table. For `claude-code` and `codex-cli` (`echo` and `custom` take none). |
| `agent` | [`AgentSpec`](#agentspec) | — | **Yes** for `custom` | The agent program specification. For `claude-code`, `codex-cli` and `echo` it is derived; only `env`, `timeout_s`, `required_secrets`, and `name` may be set. |
| `subject` | [`SubjectSpec`](#subjectspec) | `null` | No | The subject under test: a skill directory mounted into the cell workspace before the agent starts. Omit it (or set `null`) to mount nothing. |
| `environment` | [`EnvironmentSpec`](#environment-per-column-isolation) | `null` | No | This column's own isolation, trust, network policy and resource limits. Unset fields inherit from `defaults.environment`, then from the old task `workspace` fields. |
| `mount` | [`MountSpec`](#custom-columns-mount-rules) | `null` | No | Only for `harness: custom` (or an argv-style column): where your own program reads each kind of subject from. Any other harness fails validation (`mount is only allowed for harness: custom`). |
| `skills_profile` | `dict` | `{}` | No | **Deprecated.** Informational key-value pairs that were never delivered to the agent. Non-empty values produce a validation warning; declare a `subject` instead. |
| `parameters` | `dict` | `{}` | No | Arbitrary key-value parameters for this configuration. Stored in run metadata; your agent receives them via stdin task metadata or environment. |

### Harness components

```yaml
configurations:
  - id: sonnet-plan
    harness: claude-code
    model: sonnet
    params:
      max_turns: 20
      permission_mode: plan
      allowed_tools: [WebSearch]
```

| Harness | Argv (derived, never a shell string) | Params |
|---|---|---|
| `claude-code` | `claude -p --setting-sources project --output-format json`, then `--model=<model>`, `--permission-mode <mode>`, `--max-turns <n>`, `--allowedTools <a,b>` | `max_turns` (integer 1-200, default 10), `permission_mode` (`acceptEdits` default, `default`, `plan`), `allowed_tools` (subset of `WebSearch`, `WebFetch`, `Bash`) |
| `codex-cli` | `codex exec -c approval_policy="never" -s <sandbox>`, then `--model=<model>`, `--skip-git-repo-check --ephemeral --color never -o {output_file} -` (the prompt is read from stdin) | `sandbox` (`workspace-write` default, `read-only`) |
| `echo` | `{python} -m micro_eval.harness.echo_agent` (prints the task prompt back; deterministic) | none |
| `custom` | your `agent.command` | none |

- `agent.command`, `input_mode`, and `output_mode` are only allowed with `harness: custom`; on other harnesses they fail validation (`agent.command is only allowed for harness: custom`), even when the value equals the derived one. `params` must be a mapping (omitted or `null` means defaults). Unknown params and unknown harness ids are errors; an unknown param name is never shown; the error names its position and lists the allowed params.
- The model is passed as one `--model=<value>` element, so a value such as `--dangerously-skip-permissions` stays a model name and is never parsed as an option.
- For `claude-code`, the cell output is the `result` field of the JSON on stdout; the redacted raw JSON is stored (compact) as the `harness-output.json` artifact, or left empty with `warning=skipped_oversized` when it exceeds `artifact_cap_bytes`. If stdout is not a JSON object with a string `result` (or the run timed out), stdout is shown unchanged.
- For `codex-cli` (verified with `codex-cli 0.160.0`), the cell output is the file Codex writes through `-o`; what Codex prints on stdout and stderr is kept as `stdout.txt` / `stderr.txt` evidence only, and a missing file is an `output_file_missing` error. Cost is reported as unavailable. `danger-full-access` is not offered; use a `custom` column if you accept that risk. A `codex-cli` column can mount a `skill` or `instructions` subject and runs with an isolated Codex home; see [Codex CLI: isolated homes and subjects](#codex-cli-isolated-homes-and-subjects).
- A model or param value that equals a declared secret fails planning (`declared_secret_in_component`). With `Bash` in `allowed_tools` and a `logical`-isolation task, validation prints a warning.
- `micro-eval validate` prints each column's derived argv; the same argv (secrets redacted) is written to the plan and to `manifest.json` as `derived_argv`.
- Run `micro-eval harness list --format json` to see the catalog.
- Run `micro-eval config preview --project <dir>` with a draft as JSON on stdin to see each column's derived argv, field-path errors, and the dimensions that differ from the baseline column, without saving anything.

#### Codex CLI: isolated homes and subjects

Mount locations on a `codex-cli` column:

| Subject kind | Mounted at | Notes |
|---|---|---|
| `skill` | `.agents/skills/<name>/` in the cell workspace | The location Codex reads project skills from (measured with `codex-cli 0.160.0`). |
| `instructions` | `AGENTS.md` in the cell workspace | Replaces an existing `AGENTS.md`, like `CLAUDE.md` on Claude Code: `subject_mount` records `replaced` and `replaced_sha256`, the replacement is not an agent change, and a symlinked `AGENTS.md` makes the cell fail without being followed. |
| `prompt` | not supported | `codex exec` has no system-prompt option; validation fails with `harness codex-cli does not support subject kind 'prompt'`. |

Only the skill's own target directory `.agents/skills/<name>/` may be written
under the protected `.agents` name; files the agent writes, the subject's own
content, and the remote-transfer skip rules still treat `.agents` and `.codex`
as protected.

Every `codex-cli` cell runs with an isolated Codex home so that no column can see
your user-level skills:

1. `CODEX_HOME` points to a private per-cell directory (mode 0700) that holds only a copy of your Codex login file `auth.json` (mode 0600), and `HOME` points to a private empty directory. Both live in the cell's private output staging area, are deleted when the cell ends, and never appear in any artifact, manifest, evidence, log or stderr summary (their paths, and every long string value in the login file copy, including a token Codex refreshes during the cell, are redacted from captured output, workspace diffs, results and error messages). The login file is read from `$CODEX_HOME/auth.json` when your environment sets `CODEX_HOME`, otherwise from `~/.codex/auth.json`; it is read once, with a size limit, and a symlink is not followed. Your `config.toml` and global `~/.codex/AGENTS.md` are not copied either, so set `model` on the column. User-level skills (`~/.codex/skills`, `~/.agents/skills`) are therefore not visible to any column; Codex's built-in system skills are, and they are the same in every column.
2. Side effect: tools the agent runs cannot see `~/.gitconfig`, package-manager caches or other home-directory config. A task that depends on them may fail; the effect is the same for every column. Validation and every cell state this:

   > codex-cli runs with an isolated CODEX_HOME (only a copy of auth.json) and an empty HOME: user-level skills are not visible to any column, and tools the agent runs cannot read ~/.gitconfig, package-manager caches or other home-directory config

3. If Codex refreshes its login token during a cell, micro-eval does **not** write the new token back to `~/.codex/auth.json` and never touches that file. It adds this warning to the cell's snapshot gate caveats instead:

   > codex-cli: Codex changed its login file during this cell; the new token was not written back to your original login file, so you may need to run `codex login` again

   If a later `codex` command reports an expired login, run `codex login` again.
4. If no login file exists, the cell runs without one (an API key from the environment can still authenticate) and the cell carries this warning:

   > codex-cli: no Codex login file was found; the cell runs without one (an API key from the environment can still authenticate)

   A login file that is a symlink, not a regular file, too large or unreadable is not copied either, with this warning:

   > codex-cli: the Codex login file could not be read safely; the cell runs without it

`codex-cli` columns work with `isolation_level: os_policy` on macOS (Seatbelt): the sandbox can read and write the cell's isolated homes (they sit inside the cell's output staging area, which is already writable) and nothing broader; the profile adds two read-only permissions for the macOS preferences service that Codex needs to start. Remote providers (Modal, E2B) do not support Codex subjects: the remote transfer skips `.agents`, so a `codex-cli` column with a `subject` fails at mount time with `subject <root>:<path>: the harness of this column cannot mount subjects on remote providers`. A `codex-cli` column without a subject on a remote provider runs in the fresh remote sandbox, which has none of your user-level skills, so no isolated homes are created there.

### `matrix:` (generate columns)

Instead of writing each column by hand, declare `matrix:` and the loader expands it into `configurations:`. The expanded file is identical to the hand-written one (same digests, plan and manifest). `matrix:` and `configurations:` in one file is an error.

```yaml
matrix:
  harnesses: [claude-code]
  models: [null, claude-sonnet-5-5]       # null = harness default
  subjects:
    - null                                # mount nothing
    - {kind: skill, root: project, path: skills/frontend-design}
    - {kind: skill, root: project, path: skills/frontend-design-v2}
  params: [{id: turns10, max_turns: 10}]
  repetitions: 3
```

| Key | Meaning |
|---|---|
| `harnesses` | Required. Harness ids (`claude-code`, `codex-cli`, `echo`). `custom` is not allowed here; declare custom columns under `configurations:`. |
| `models` | Model strings or `null`. |
| `subjects` | `null` or a [`SubjectSpec`](#subjectspec) mapping; an optional `id` key names the value. |
| `params` | Param mappings; an optional `id` key names the value. With more than one entry each needs an `id`. |
| `environments` | Recognized but **not supported yet**: any non-empty value is a validation error. |
| `repetitions` | One integer from 1 to 100 applied to every column (default 1). |

- One column per combination of the listed values; an omitted key has one default value. The first combination is the `baseline`, the others are `candidate`.
- Column id: the value ids of harness, model, subject, params in that order, joined with `-`. Keys with a single value are left out; if every key has a single value the id is the harness id. A model's id is the model text with unsafe characters replaced by `-` (`null` is `default`); a subject's id is its directory name (`null` is `none`); an `id` you write wins.
- Ids must be path-safe and unique. A collision (for example two subjects in different folders with the same name) is an error that names both combinations; give those values an explicit `id`.
- At most 100 columns. Unknown keys are errors (the error names the key's position, not its text).
- `micro-eval validate` and `micro-eval config preview` show the expanded columns and their argv. The web forms do not edit a file that uses `matrix:`; edit it in the Advanced tab.

### Environment (per-column isolation)

`environment` on a column, and `defaults.environment` for the whole project, take the same four optional fields:

```yaml
defaults:
  environment: {network_policy: none}
configurations:
  - id: local
    harness: claude-code
  - id: sandboxed
    harness: claude-code
    environment: {isolation_level: os_policy, network_policy: full}
```

| Field | Values | Description |
|---|---|---|
| `isolation_level` | `logical`, `os_policy`, `container`, `vm` | Same values as the task `workspace` field. |
| `trust_level` | `trusted`, `semi_trusted`, `untrusted`, `adversarial` | Same values as the task `workspace` field. |
| `network_policy` | `full`, `allowlist`, `none` | Same values as the task `workspace` field. |
| `resource_limits` | `{memory_mb, cpu_cores}` | Only the `container` provider (Modal) enforces them. A limit on `logical`, `os_policy` or `vm` is a validation error, not silently ignored. |

Each field is looked up on its own: the column, then `defaults.environment`, then the old isolation fields on the task `workspace`, then `logical`. Old task files keep working. When a column or `defaults.environment` replaces a different value the task file declares, `validate` says so.

- The task `setup` runs in the column's own environment. A setup that fails there is a separate failure, `setup_failed`, shown apart from agent failures in the matrix and the decision. The agent never ran in that cell, so it is left out of the pass rate (and the sample count) under both denominator policies; a column whose cells all failed setup gets no verdict.
- `run.json` (`same_start_snapshot.environments`) and `manifest.json` (`environments`) record the effective environment per column and task.
- Two columns that differ only in `environment` report the `environment` comparability dimension.
- A conversational task needs `logical`; a column that resolves to anything else is a validation error.
- `matrix.environments` is not supported yet; declare `environment` on each column.

### SubjectSpec

Declares the directory mounted into each cell workspace at
`.claude/skills/<name>/` (Claude Code's project-level skill location; `.agents/skills/<name>/`
on a `codex-cli` column), where
`<name>` is the subject directory's basename. The mount happens after
workspace setup and before the agent starts; mounting never overwrites an
existing path. Subjects may only come from a registered [subject
root](/guide/team-server#subject-roots); everything is validated at plan
time, before any cell runs — unknown root aliases, absolute or traversal
paths, any symlink below the root, and entries the transfer would silently
skip are refused.

| Field | Type | Default | Required | Description |
|---|---|---|---|---|
| `kind` | `"skill" \| "prompt" \| "instructions"` | — | **Yes** | `skill` mounts a skill directory into `.claude/skills/<name>/`. `prompt` copies one UTF-8 file into the cell's private output staging area and passes it to `--append-system-prompt-file` (never in the workspace or the agent diff). `instructions` writes one UTF-8 file to `<workspace>/CLAUDE.md` (`AGENTS.md` on `codex-cli`), replacing an existing file. `prompt` needs `harness: claude-code` (or a custom column with a `mount.prompt` rule); `instructions` needs `claude-code` or `codex-cli` (or a custom column with a `mount.instructions` rule); on any other harness they are a validation error. A custom column mounts the kinds its own [`mount`](#custom-columns-mount-rules) declares. On `codex-cli`, `skill` mounts to `.agents/skills/<name>/`; see [Codex CLI: isolated homes and subjects](#codex-cli-isolated-homes-and-subjects). |
| `root` | `string` | `"project"` | No | Subject root alias the path resolves inside. `project` (the eval project's directory) always exists; other aliases come from `--subject-root` or the server's registered roots. |
| `path` | `string` | — | **Yes** | POSIX relative path inside the root. No leading `/`, no `..` segments, no Windows drive prefixes, no control characters, and no `.micro-eval`/`.git` segments; the resolved path must stay inside the root and may not traverse a symlink. |
| `version` | `string \| null` | `null` | No | Informational only. For a skill, the `version` in `SKILL.md` frontmatter wins and a mismatch produces a validation warning; `prompt` and `instructions` have no frontmatter, so only the declared value is recorded. |

Run records store the mounted subject as evidence — kind, root alias,
relative path, name, version, content digest, file count, and byte count —
in `same_start_snapshot.subjects` per configuration, on each cell result as
`subject_mount` (with the cell-relative `mount_path`), and as one
`kind=subject_mount` manifest evidence item per cell. Evidence never
contains file contents or host paths. A subject whose content changes
between plan and cell start downgrades that cell's snapshot gate and the
decision to `not_comparable`.

For `prompt` and `instructions` the subject must be a single regular UTF-8
file no larger than `guardrails.artifact_cap_bytes`, reached through the same
root and path rules as a skill; a symlink, a directory, an oversized file or
non-UTF-8 content is refused at validation time (error messages never echo file
content). The content digest includes the kind, so the same text used as a
prompt and as instructions counts as two different variables. When
`instructions` replaces an existing `CLAUDE.md` (common in a `git_repo` task),
the cell's `subject_mount` records `replaced: true` and `replaced_sha256` (the
digest of the old content, never the content). The replacement itself is not
shown in the agent diff; later agent edits to the file are. If `CLAUDE.md` is a
symlink or a parent is not a real directory, that cell errors and nothing is
followed. The derived argv recorded in the plan shows the placeholder
`{subject_file}`, never the host path.

::: warning Transitional harness rule
A column without `harness` (the older argv-only form) and without `mount`
still mounts every `kind: skill` subject to the Claude Code skill location,
whatever the agent command is; `prompt` and `instructions` are a validation
error there (`subject kind '<kind>' is not supported on a custom column; only
'skill' is supported there`). If `agent.command[0]` is not `claude` (an agent
that may not read `.claude/skills/`), validation emits a warning, not an
error, so existing argv-only configurations stay valid. The same warning
appears when a custom column declares `mount: {skill: {target_dir:
.claude/skills}}` explicitly, which behaves exactly like the implicit rule.
The deterministic echo fixture suppresses the warning by setting
`agent.env.MICRO_EVAL_TEST_HARNESS: echo-subject`; that key is a test
marker only and changes nothing about mounting or evidence.
:::

### Custom columns: mount rules

A catalog harness knows where it reads a subject from. A `harness: custom`
column runs your own program, so you declare the location with `mount`; there
is one optional rule per subject kind:

```yaml
configurations:
  - id: wrapper
    harness: custom
    agent:
      command: ["python", "/abs/path/run-agent.py", "--prompt-file", "{subject_file}"]
    subject: {kind: prompt, path: subjects/tone.md}
    mount:
      skill: {target_dir: .agent/skills}       # skill copied to <workspace>/<target_dir>/<name>/
      instructions: {target_file: AGENT.md}    # file written to <workspace>/<target_file>
      prompt: {}                               # staged file passed through {subject_file}
```

| Rule | Field | What happens |
|---|---|---|
| `skill` | `target_dir` | The skill directory is copied to `<workspace>/<target_dir>/<name>/`. A missing `target_dir` is created; an existing `<name>` directory is never overwritten (cell error). |
| `instructions` | `target_file` | The file is written to `<workspace>/<target_file>`, replacing an existing regular file, with the same `replaced` / `replaced_sha256` evidence and diff baseline as `CLAUDE.md` on Claude Code. Its parent directories must already exist in the workspace; otherwise the cell errors. |
| `prompt` | none (`{}`) | The file is copied to the cell's private output staging area (never the workspace or the agent diff). The path reaches your program only through an `agent.command` element that is exactly `{subject_file}`; it is replaced at execution time, so plan, manifest and evidence show the placeholder, never the host path. |

Rules:

- `mount` is only allowed on `harness: custom` and on argv-only columns without `harness` (the form that always read as custom). On a catalog harness it fails with `configuration '<id>': mount is only allowed for harness: custom`. Unknown keys fail with `mount has an unknown field (allowed: skill, instructions, prompt)` (and the same for `mount.skill` / `mount.instructions` / `mount.prompt`); the key is never echoed. An empty `mount: {}` is the same as no `mount`.
- `target_dir` and `target_file` must be relative POSIX paths: no leading `/` or `~`, no backslash, no `..`, `.` or empty segment, at most 512 characters, every segment made only of the POSIX portable filename characters `A-Z a-z 0-9 . _ -` (so no `:`, space, control character or non-ASCII character), and no segment named `.git`, `.micro-eval`, `.scratch`, `.codex` or `.agents` in any letter case (the engine's protected names, compared case-insensitively because `.GIT` is the same directory as `.git` on macOS and Windows; `.claude/skills` is fine). The offending value is not echoed; the messages are `mount.skill.target_dir must be a non-empty relative POSIX path`, `... must be a relative path (no leading '/', no '~', no backslash)`, `... must not contain empty, '.', or '..' segments`, `... may only use the characters A-Z, a-z, 0-9, '.', '_' and '-' in each segment`, `... must be at most 512 characters` and `... must not use a protected directory name (.git, .micro-eval, .scratch, .codex, .agents)` (with `mount.instructions.target_file` for the file rule). The engine checks the same boundary again when it writes (a protected name in any letter case fails the cell with `mount target uses a protected directory name`): every existing parent is opened without following symlinks, and a symlinked parent or target makes that cell fail with `mount target '<path>' is unsafe` and writes nothing outside the cell workspace.
- A custom column that declares a `subject` needs the rule for its kind, otherwise validation fails with `configuration <id>: subject kind '<kind>' needs a mount rule; declare mount.<kind> on this custom column`. A rule for another kind does not count; rules the column does not use are accepted.
- `{subject_file}` must be a whole `agent.command` element. An element that merely contains it (`--prompt={subject_file}`) fails with `agent.command may use {subject_file} only as a whole argument, not inside a longer argument`. A `mount.prompt` rule without that element fails with `mount.prompt requires agent.command to contain {subject_file} as a separate argument`. On a `harness: custom` column, `{subject_file}` without a `prompt` subject and `mount.prompt` fails with `agent.command uses {subject_file} but the column does not declare a prompt subject with a mount.prompt rule`; a baseline column without a prompt therefore needs its own `agent.command` without the element, and the two columns then also differ in the `harness` dimension of the comparability check.
- `prompt` and `instructions` subjects are local-only: on Modal and E2B providers they fail the cell with `kind '<kind>' is not supported on remote providers` and the agent never starts. A `skill` rule works remotely like `.claude/skills` does, because none of the allowed target names is skipped by the remote transfer.
- The declared `mount` enters the `harness` dimension digest of a custom column and its replay digest, so changing a target directory is a visible difference. An argv-only column that only spells out its implicit rule (`mount: {skill: {target_dir: .claude/skills}}`) keeps every digest it had.

### AgentSpec

Defines the agent executable and how micro-eval communicates with it.

::: warning argv-only execution
`command` is always passed as an argv list to `subprocess` — never interpolated into a shell string. Do not use shell features (pipes, redirects, globs) inside `command`. This is a security requirement, not a convenience limitation.
:::

```yaml
agent:
  name: my-agent
  command: ["uv", "run", "src/agent.py", "--json-output"]
  input_mode: stdin          # or: file
  output_mode: stdout        # or: file, directory
  timeout_s: 120.0
  env:
    LOG_LEVEL: debug
  required_secrets:
    - MICRO_EVAL_SECRET_OPENAI_KEY
```

| Field | Type | Default | Required | Description |
|---|---|---|---|---|
| `name` | `string` | — | No | Human-readable agent name for display purposes. |
| `command` | `string[]` | — | **Yes** | Argv list for launching the agent. Must be non-empty. The first element must be the executable. |
| `input_mode` | `"stdin" \| "file"` | `"stdin"` | No | How the task prompt is delivered. `stdin`: written to the process stdin. `file`: written to a temp file; path passed as the last argv element. |
| `output_mode` | `"stdout" \| "file" \| "directory"` | `"stdout"` | No | Where the agent writes its result. `stdout`: captured from stdout. `file`: agent writes to a known file path. `directory`: agent writes multiple artifacts to a directory. |
| `timeout_s` | `float` | `300.0` | No | Agent execution timeout in seconds. Must be greater than `0`; this is the timeout applied by the current executor. |
| `env` | `dict` | `{}` | No | Additional environment variables injected into the agent subprocess. Values must be strings. Do not put secrets here — use `required_secrets` instead. |
| `required_secrets` | `string[]` | `[]` | No | Names of secrets this agent needs. Each name must begin with `MICRO_EVAL_SECRET_`. micro-eval reads them from the host environment and injects them into the subprocess; they are never logged or stored in output files. |

#### input_mode in detail

::: code-group

```yaml [stdin (default)]
agent:
  command: ["python", "agent.py"]
  input_mode: stdin
# Task prompt is written to agent's stdin as plain text.
# Agent reads sys.stdin and writes result to stdout.
```

```yaml [file]
agent:
  command: ["python", "agent.py"]
  input_mode: file
# Task prompt is written to a temp file.
# The file path is appended as the last argv element.
# e.g. python agent.py /tmp/micro-eval-task-abc123.txt
```

:::

#### output_mode in detail

::: code-group

```yaml [stdout (default)]
agent:
  output_mode: stdout
# Agent result is captured from stdout.
# Stderr is captured separately for diagnostics but not scored.
```

```yaml [file]
agent:
  output_mode: file
# Agent writes its output to a file path provided via
# the MICRO_EVAL_OUTPUT_FILE environment variable.
```

```yaml [directory]
agent:
  output_mode: directory
# Agent writes multiple artifacts to the directory at
# MICRO_EVAL_OUTPUT_DIR. All files are collected as artifacts.
```

:::

---

## Guardrails

Guardrails cap resource usage and control execution safety for every cell in the `Tasks × Configurations × Repetitions` matrix.

```yaml
guardrails:
  max_concurrency: 4
  timeout_s: 300.0
  output_cap_bytes: 10485760    # 10 MB
  artifact_cap_bytes: 52428800  # 50 MB
  stop_on_cell_error: false
  randomize_execution_order: false
```

| Field | Type | Default | Required | Description |
|---|---|---|---|---|
| `max_concurrency` | `integer` | `4` | No | Maximum number of cells executing in parallel. Minimum: `1`. Controls asyncio bounded concurrency. |
| `timeout_s` | `float` | `300.0` | No | Recorded guardrail value. Current execution applies `agent.timeout_s`, not this global value. |
| `output_cap_bytes` | `integer` | `10485760` | No | Maximum bytes captured from stdout/stderr per cell (10 MB). Output beyond this limit is truncated. |
| `artifact_cap_bytes` | `integer` | `52428800` | No | Artifact persistence cap (50 MiB); output-mode and provider-transfer limits can be lower. |
| `stop_on_cell_error` | `boolean` | `false` | No | Recorded policy intent. Current dispatch continues after cell errors; this flag does not stop the run. |
| `randomize_execution_order` | `boolean` | `false` | No | When `true`, cells are executed in random order. Useful for detecting order-dependent flakiness. |

::: tip Tuning concurrency
Set `max_concurrency` to the number of CPU cores available for local agents, or lower if your agents make external API calls and you want to avoid rate limits.
:::

---

## EvaluationContract

The evaluation contract declares the conditions under which a run produces a trustworthy decision. It is checked after all cells complete.

```yaml{6-8}
evaluation:
  comparison_subject: "file editing accuracy"
  task_set_version: "v2.0"
  success_criteria:
    - "exit code 0 on all tasks"
    - "no regressions vs baseline"
  decision_threshold: 0.05
  inconclusive_policy: warn
  min_repetitions: 3
  required_evaluators:
    - validator
    - judge
  denominator_policy: include_failed
```

| Field | Type | Default | Required | Description |
|---|---|---|---|---|
| `comparison_subject` | `string \| null` | `null` | No | Human-readable description of what is being compared. Shown in reports. |
| `task_set_version` | `string` | — | No | Version tag for the task set. Stored in run metadata; used to detect non-comparable runs in trend analysis. |
| `success_criteria` | `string[]` | `[]` | No | Human-readable criteria for what constitutes a successful evaluation. Stored as documentation in the run record. |
| `budget` | `{budget_usd: number} \| null` | `null` | No | Optional cost cap for one run. `budget_usd` must be a finite number greater than 0; `null` or absent means no limit. Other keys in an older file are ignored with a migration warning. See [Cost budget](/guide/execution#cost-budget). |
| `decision_threshold` | `float \| null` | `null` | No | Task-level candidate-minus-baseline pass-rate delta threshold; must be in `(0, 1]`. `null` disables automatic winner decisions. |
| `inconclusive_policy` | `"warn" \| "block"` | `"warn"` | No | Recorded policy intent (`warn` or `block`). It currently does not change the guarded verdict or the CLI exit status. |
| `min_repetitions` | `integer` | `1` | No | Minimum denominator samples required on each side of every task. Insufficient samples make the decision inconclusive. |
| `required_evaluators` | `string[]` | `["validator"]` | No | Required evaluator IDs. Automatic comparison currently supports only `["validator"]`; other contracts produce `needs_human_review`. |
| `denominator_policy` | `"include_failed" \| "exclude_failed"` | `"include_failed"` | No | Whether failed cells (timeout, error) count in the denominator when computing pass rates. `include_failed` is more conservative. |
| `tested_dimensions` | `string[]` | `[]` | No | Dimensions you intend to vary together (`harness`, `model`, `params`, `agent`, `subject`, `environment`). When baseline and candidate differ in more than one dimension, the run is `not_comparable` unless all of them are listed here. See [Decision](/guide/decision#which-dimensions-differ). |

### Decision statuses

After a run completes, micro-eval computes one of these decision statuses:

| Status | Meaning |
|---|---|
| `improved` | Candidate significantly outperforms baseline (delta ≥ threshold). |
| `regressed` | Candidate significantly underperforms baseline (delta ≤ −threshold). |
| `mixed` | Some tasks improved, some regressed — no clear winner. |
| `inconclusive` | Delta is within the threshold; more data needed. |
| `not_comparable` | Run conditions differ (different task set version, workspace, etc.). |
| `needs_human_review` | Automatic scoring was insufficient; human annotation required. |

---

## TraceConfig

Controls execution tracing for observability. When `provider: langfuse`, configure your Langfuse credentials as `MICRO_EVAL_SECRET_*` environment variables.

```yaml
trace:
  enabled: true
  provider: langfuse   # or: process
```

| Field | Type | Default | Required | Description |
|---|---|---|---|---|
| `enabled` | `boolean` | `false` | No | Enable trace collection. When `false`, no trace data is emitted. |
| `provider` | `"process" \| "langfuse"` | `"process"` | No | Trace backend. `process`: captures timing and I/O locally. `langfuse`: streams traces to a Langfuse instance (requires `LANGFUSE_*` env vars). |

::: tip Langfuse credentials
Set these in your shell environment before running:
```bash
export LANGFUSE_PUBLIC_KEY=pk-lf-...
export LANGFUSE_SECRET_KEY=sk-lf-...
export LANGFUSE_HOST=https://cloud.langfuse.com
```
micro-eval reads and injects them automatically; they are never written to output files.
:::

---

## JudgeConfig

Configures an LLM-as-judge for automatic scoring. The judge runs after the deterministic validator and produces a `pass_score` between 0 and 1 for each cell.

::: warning Judge is opt-in
The judge adds latency and cost. Enable it only when deterministic validation (`exit_code`, `contains`, `file_exists`, `command`) is insufficient for your task rubrics.
:::

```yaml
judge:
  enabled: true
  provider: deepeval
  model: gpt-4o
  temperature: 0.0
  pass_threshold: 0.7
  required_secrets:
    - MICRO_EVAL_SECRET_OPENAI_KEY
```

| Field | Type | Default | Required | Description |
|---|---|---|---|---|
| `enabled` | `boolean` | `false` | No | Enable the LLM judge. When `false`, only deterministic validation runs. |
| `provider` | `"deepeval" \| "deepeval_conversational"` | `"deepeval"` | No | Scoring library to use. `deepeval` runs the single-turn GEval judge described below. `deepeval_conversational` runs multi-turn conversation simulation and scoring instead — see [Conversational evaluation](/guide/conversational-evaluation). |
| `model` | `string` | — | No | Model identifier passed to the judge provider (e.g. `"gpt-4o"`, `"claude-sonnet-4-5"`). |
| `temperature` | `float` | `0.0` | No | Sampling temperature for the judge model. `0.0` is recommended for deterministic scoring. |
| `pass_threshold` | `float` | `0.5` | No | Minimum score (0–1) for the judge to consider a cell passing. Cells below this threshold count as judge-fail. |
| `required_secrets` | `string[]` | `[]` | No | Secrets the judge needs (e.g. the API key for the judge model). Each name must begin with `MICRO_EVAL_SECRET_`. |

### Evaluation pipeline

Evaluation runs in three stages, each building on the previous:

```
┌─────────────────────────────────────────┐
│  Stage 1: Deterministic Validator       │
│  exit_code · contains · file_exists     │
│  command                                │
│  → pass / fail (binary, fast, free)     │
└──────────────────┬──────────────────────┘
                   │
                   ▼
┌─────────────────────────────────────────┐
│  Stage 2: LLM Judge (optional)          │
│  deepeval custom metric                 │
│  → pass_score ∈ [0, 1]                  │
└──────────────────┬──────────────────────┘
                   │
                   ▼
┌─────────────────────────────────────────┐
│  Stage 3: Human Annotation (optional)   │
│  via Web UI annotation interface        │
│  → overrides or supplements judge score │
└─────────────────────────────────────────┘
```

---

## Workspace types

Workspace configuration lives in individual task files, but the isolation level is a property of how micro-eval launches each cell. The four isolation levels are:

| Level | Value | Description |
|---|---|---|
| Logical | `logical` | Git worktree per cell. Fast, no OS-level isolation. Default. |
| OS policy | `os_policy` | Seatbelt (macOS) or Bubblewrap (Linux). Degrades to `logical` with a caveat when unavailable. |
| Container | `container` | Modal remote container. Requires SDK and credentials; no local fallback. |
| VM | `vm` | E2B remote VM. Requires SDK and credentials; no local fallback. |

The three task workspace types are:

| Type | Description |
|---|---|
| `blank` | Empty directory. Agent starts with no files. |
| `files` | A set of files copied into the workspace before execution. |
| `git_repo` | A git repository checked out at a specific commit. Supports multi-source fixtures and toolchain fingerprinting. |

---

## Secrets handling

::: danger Never put secrets in eval.yaml
Do not write secret values in `eval.yaml`. The file is checked into version control. Use `required_secrets` to declare what secrets are needed, and set them as environment variables before running.
:::

All secret environment variables must use the `MICRO_EVAL_SECRET_` prefix:

```bash
# Set before running micro-eval
export MICRO_EVAL_SECRET_OPENAI_KEY=sk-...
export MICRO_EVAL_SECRET_ANTHROPIC_KEY=sk-ant-...
export LANGFUSE_SECRET_KEY=sk-lf-...
```

micro-eval:
1. Reads declared secrets from the host environment at startup.
2. Validates that all `required_secrets` are present before launching any cell.
3. Injects them into subprocess environments directly — never via shell interpolation.
4. Redacts secret values from captured stdout, stderr, and text artifacts before persistence. Binary artifacts are retained without text redaction and carry a warning.

---

## Validation

Run `micro-eval validate` to check your `eval.yaml` against the Pydantic schema before launching a run:

```bash
micro-eval validate
# or point to a specific file:
micro-eval validate --config path/to/eval.yaml
```

Common validation errors:

| Error | Fix |
|---|---|
| `configurations: field required` | Add at least one entry under `configurations`. |
| `id: string does not match pattern` | Configuration `id` must use only `A-Za-z0-9_.:- ` characters. |
| `command: must be non-empty` | `agent.command` must be a list with at least one element. |
| `required_secrets: must use MICRO_EVAL_SECRET_* prefix` | Rename your secret to start with `MICRO_EVAL_SECRET_`. |
| `output_dir: must be relative with no .. segments` | Change `output_dir` to a relative path without `..`. |
| `timeout_s: must be > 0` | Set `timeout_s` to a positive number. |
