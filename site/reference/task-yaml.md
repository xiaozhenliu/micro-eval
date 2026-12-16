# task.yaml Schema

A **task** is the atomic unit of evaluation in micro-eval. Every task describes one prompt, its expected outcomes, and the workspace that must exist when the agent runs. Tasks are stored as YAML files and loaded at run-time by the engine.

::: tip Quick start
Run `micro-eval init` to generate a starter `task.yaml` in your project, then extend it using the field reference below.
:::

## File structure overview

```yaml
# task.yaml
id: summarize-pr-diff
name: Summarize a pull-request diff
description: Agent must produce a concise summary of a git diff.

input_payload: |
  Summarize the following git diff in 3 bullet points.
  Focus on what changed and why it matters.
  {{diff}}

expected_output: "- "
rubric:
  text: Evaluate the summary for accuracy, brevity, and actionability.
  dimensions:
    - accuracy
    - brevity
    - { name: actionability, weight: 0.5 }

workspace:
  type: git_repo
  path: ./fixtures/sample-repo
  ref: HEAD
  isolation_level: logical

expectations:
  - type: exit_code
    value: 0
  - type: contains
    value: "- "
    stream: output

business_impact_tier: 2
tags: [code-review, summarization]
revision_id: v1
```

---

## TaskSpec

The root object of a `task.yaml` file.

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `id` | `string` | yes | — | Unique task identifier. Only `A-Za-z0-9_.:‑` characters allowed. Used in file paths and result keys. |
| `name` | `string` | yes | — | Human-readable display name shown in the UI and reports. |
| `description` | `string` | no | `""` | Optional longer description. Shown in run summaries. |
| `input_payload` | `string` | yes | — | The prompt text delivered to the agent via stdin or file. Supports `{{variable}}` placeholders resolved at run-time. |
| `expected_output` | `string \| null` | no | `null` | Reference string used by deterministic validators and as context for LLM judge scoring. |
| `rubric` | `string \| RubricSpec \| null` | no | `null` | Scoring criteria. A plain string is treated as `rubric.text`. |
| `expectations` | `ExpectationSpec[]` | no | `[]` | Ordered list of deterministic checks applied after the agent exits. All must pass for the task to be marked `passed`. |
| `workspace` | `WorkspaceSpec` | no | `{type: blank}` | Describes the filesystem environment and isolation policy for agent execution. |
| `business_impact_tier` | `int` | no | `3` | Priority tier (`1` = highest). Used to weight aggregate scores in the ResultMatrix. |
| `tags` | `string[]` | no | `[]` | Arbitrary labels for filtering runs (`micro-eval run --tag code-review`). |
| `revision_id` | `string` | no | `""` | Tracks the version of this task definition. Stored in run results for comparability checks. |
| `scenario` | `string \| null` | no | `null` | Conversational evaluation only: describes the scenario the simulated user acts out across multiple turns. |
| `expected_outcome` | `string \| null` | no | `null` | Conversational evaluation only: the outcome the conversation should reach by its end. |
| `user_description` | `string \| null` | no | `null` | Conversational evaluation only: describes the simulated user's persona and goals. |

::: tip Conversational evaluation fields
`scenario`, `expected_outcome`, and `user_description` are optional and only used for multi-turn conversational evaluation. When all three are empty, the task runs through the standard single-turn path. Set `scenario` (and typically the other two) to opt a task into multi-turn simulation — see [Conversational evaluation](/guide/conversational-evaluation).
:::

::: warning id format
The `id` field must be path-safe. Avoid spaces, slashes, and special characters. A good pattern is `kebab-case` or `snake_case`. The engine uses this value to construct output paths like `.micro-eval/runs/<run-id>/tasks/<task-id>/`.
:::

---

## ExpectationSpec

Expectations are deterministic checks executed after the agent subprocess exits. They run in order.

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `type` | `string` | yes | — | One of `exit_code`, `contains`, `file_exists`, `command`, `file_scope`, `file_changed`, `change_limit`. |
| `value` | `string \| int \| null` | no | `null` | Expected value. For `exit_code`: integer. For `contains`: substring string. |
| `path` | `string \| null` | no | `null` | File path relative to the workspace root. Used by `file_exists`. |
| `stream` | `string` | no | `"output"` | Which stream to check for `contains`. One of `stdout`, `stderr`, `output` (stdout + stderr combined). |
| `command` | `string[] \| null` | no | `null` | Argv array for the `command` type. Never use shell strings — pass arguments as a list. |
| `cwd` | `string \| null` | no | `null` | Working directory for `command` execution. Supports `{output_dir}` as a placeholder. |
| `timeout_s` | `float` | no | `30.0` | Seconds before the expectation command is killed. |

### Expectation type: `exit_code`

Checks that the agent process exited with a specific code.

```yaml{3-4}
expectations:
  - type: exit_code
    value: 0          # pass if agent exits cleanly
```

```yaml
expectations:
  - type: exit_code
    value: 1          # expect intentional failure (e.g. a linting task)
```

### Expectation type: `contains`

Checks that a specific substring is present in the agent's output.

```yaml{3-5}
expectations:
  - type: contains
    value: "LGTM"
    stream: output    # stdout + stderr merged
```

```yaml
expectations:
  - type: contains
    value: "ERROR"
    stream: stderr    # only check stderr
```

::: tip Multiple substrings
Add multiple `contains` expectations to assert several strings are all present. Each is checked independently.
:::

### Expectation type: `file_exists`

Checks that the agent created (or preserved) a file at a given path within the workspace.

```yaml{3-4}
expectations:
  - type: file_exists
    path: output/report.md     # relative to workspace root
```

```yaml
expectations:
  - type: file_exists
    path: dist/bundle.js
  - type: file_exists
    path: dist/bundle.css
```

### Expectation type: `command`

Runs an arbitrary command and checks its exit code is `0`. Use this for test runners, linters, or custom validators.

```yaml{3-6}
expectations:
  - type: command
    command: [python, -m, pytest, tests/]
    cwd: "{output_dir}"        # run inside the agent's output directory
    timeout_s: 60.0
```

```yaml
expectations:
  - type: command
    command: [npx, tsc, --noEmit]
    cwd: "{output_dir}"
```

::: danger Never use shell strings in command
Always pass `command` as a YAML list of strings (argv). The engine passes these directly to the subprocess — no shell interpolation occurs. Shell strings create injection risk and break on filenames with spaces.

```yaml
# WRONG — shell string
command: "pytest tests/ && echo done"

# CORRECT — argv list
command: [pytest, tests/]
```
:::

### Expectation types: `file_scope`, `file_changed`, `change_limit`

These three types judge **which files the agent changed**. They compare a file manifest taken just before the agent runs with one taken right after it exits (before any validator command), so they do not depend on git or on diff text. They work with `blank`, `files` and `git_repo` workspaces on the local provider.

| Type | Fields | Passes when |
|---|---|---|
| `file_scope` | `allowed_files: string[]`, `readonly_files: string[]` (give at least one) | No changed path violates either list. |
| `file_changed` | `path` (glob; `value` is accepted as an alias), `change`: `any` \| `added` \| `modified` \| `deleted` (default `any`) | At least one changed path matches `path` with that kind of change. |
| `change_limit` | `max_files: int` (>= 0) | The number of changed files is at most `max_files`. |

```yaml
expectations:
  - type: file_scope
    allowed_files: ["page-bounds/page_bounds.py"]   # allow-list
    readonly_files: ["page-bounds/tests/**"]        # deny-list, wins over allowed_files
  - type: file_changed
    path: "page-bounds/page_bounds.py"
    change: modified
  - type: change_limit
    max_files: 2
```

**Matching rules**

- Globs are POSIX-style, relative to the workspace root (the agent's working directory), and case-sensitive. For a `files` workspace the source is copied under its own name, so write `page-bounds/tests/**`, the same way you write `cwd: "page-bounds"`.
- `*` does not cross `/`; `**` matches zero or more directories (as a whole path segment only); `?` matches one character; `[abc]` and `[!abc]` are character sets. `dir/` means `dir/**`, and a trailing `**` needs at least one more segment (`dir/**` matches `dir/a` but not `dir`). Brace expansion (`{a,b}`), `!` negation and regular expressions are not supported.
- Absolute paths, `..`, backslashes, drive prefixes, empty strings and a `**` inside a segment (`a**b`) are rejected when the task is loaded.
- `allowed_files` is an allow-list: any changed path that matches none of its globs is a violation. Leave it out to disable the allow-list.
- `readonly_files` is a deny-list: any change to a matching path (added, modified, deleted, mode change or type change) is a violation. If a path matches both lists, `readonly_files` wins.
- A rename counts as a delete plus an add, and both paths are checked.
- A symbolic link that is added or modified and points outside the workspace (absolute target, or `..` escaping the root) is always a violation (`symlink_escape`), even if a glob allows it. Links are never followed. This applies only when the task has a `file_scope` expectation.
- If the manifest cannot be built (too many entries, scan error, remote provider, workspace not ready), the expectation **fails** with `unavailable: <reason>`. It never passes partially or silently.
- A violation fails the validator, so the cell is `failed`. There is no new cell status. Scope checks still run when the agent times out, because writes before the timeout happened.

**Evidence and artifact**

Each expectation produces its own validation evidence item, for example `file_scope: 2 violation(s): tests/test_x.py (modified), src/new.py (added, not in allowed_files)`. The summary is redacted and cut to 500 characters; the structured violation list holds at most 50 entries (`rule` is `readonly`, `not_allowed` or `symlink_escape`).

Tasks with at least one of these expectations also persist a `workspace-changes.json` artifact (kind `file_changes`): for every change its `path`, `change`, `size_before` and `size_after`, plus `entries_scanned` and `truncated`. It never contains file contents or hashes, paths are redacted, and it counts against `artifact_cap_bytes`. Tasks without these expectations behave exactly as before: no scan, no extra artifact.

**Known limitations (v1)**

- Detection only. Nothing blocks the write; with `logical` isolation an agent can still write anywhere, and the cell simply fails.
- The manifest is taken after the agent exits and before validator commands. Writes made later by leftover background processes, or while a validator command runs, are not seen. `verify_protected` still covers the validator window, so keep it for protected tests.
- Bytecode caches (`**/__pycache__/**`, `*.pyc`, `*.pyo`) are ignored. An agent can therefore plant a forged `.pyc` under a read-only directory without `file_scope` noticing, and Python may load it. For Python test checks, keep `verify_protected`, which copies the tests without caches and runs them with `PYTHONDONTWRITEBYTECODE=1`. Setting that variable alone is not enough, because Python still loads `.pyc` files that already exist; the alternative is to run the tests from a clean copy that contains no cache files.
- Empty directories (creating or deleting them) and anything under the workspace-root `.git` are not detected (a `.git` nested in a subdirectory is scanned like any other path).
- Remote providers are not supported (the check fails as unavailable). Line-level or content-level patch assertions are not supported.

---

## WorkspaceSpec

Describes the filesystem state the agent sees at startup and the isolation policy applied during execution.

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `type` | `string` | no | `"blank"` | Workspace type. One of `blank`, `files`, `git_repo`. |
| `path` | `string \| null` | no | `null` | Source repository path. Required when `type: git_repo`. |
| `ref` | `string \| null` | no | `null` | Git ref (branch, tag, or SHA) to check out. Defaults to the current HEAD. |
| `files` | `string[]` | no | `[]` | List of file or directory paths to copy into the workspace. Used with `type: files`. |
| `setup` | `string[][]` | no | `[]` | Argv command lists run **before** the agent starts, inside the workspace. Use to install dependencies or seed data. |
| `isolation_level` | `string` | no | `"logical"` | One of `logical`, `os_policy`, `container`, `vm`. |
| `trust_level` | `string` | no | `"trusted"` | One of `trusted`, `semi_trusted`, `untrusted`, `adversarial`. Informs the sandbox policy. |
| `network_policy` | `string \| null` | no | `null` | One of `full`, `allowlist`, `none`, or `null` (inherit from configuration). |

`isolation_level`, `trust_level` and `network_policy` are the last default: a configuration's `environment` and `defaults.environment` in `eval.yaml` take precedence for each field ([column environment](/reference/eval-yaml#environment-per-column-isolation)).
| `fixtures` | `FixtureSource[]` | no | `[]` | Additional files injected into the workspace with optional digest verification. |
| `toolchain` | `ToolchainSpec \| null` | no | `null` | Runtime and lockfile fingerprint for comparability tracking. |

### Workspace type: `blank`

An empty temporary directory. The agent starts with no pre-existing files.

```yaml
workspace:
  type: blank
  isolation_level: logical
```

Use `blank` for tasks where the agent must create all output from scratch, such as generating a file from a prompt.

### Workspace type: `files`

Copies a set of files or directories into the workspace before the agent runs.

```yaml{2-7}
workspace:
  type: files
  files:
    - ./fixtures/input.csv
    - ./fixtures/schema.json
  setup:
    - [pip, install, -r, requirements.txt]
  isolation_level: logical
```

::: tip Relative paths
Paths in `files` are resolved relative to the `task.yaml` file. Use project-relative paths for reproducibility.
:::

### Workspace type: `git_repo`

Checks out a git repository at a specific ref using a git worktree. This is the recommended type for code-editing and agentic coding tasks.

```yaml{2-6}
workspace:
  type: git_repo
  path: ./fixtures/sample-repo    # path to a git repo on disk
  ref: main                       # branch, tag, or full SHA
  isolation_level: logical        # git worktree per run
```

```yaml
# Pin to an exact commit for maximum reproducibility
workspace:
  type: git_repo
  path: /abs/path/to/repo
  ref: a3f9c12e
  isolation_level: os_policy
```

::: warning git_repo requires a git repository
The path must point to a directory that is itself a git repository (contains a `.git` directory). The engine uses `git worktree add` to create an isolated copy for each run.
:::

### Isolation levels

| Level | Backend | Description |
|---|---|---|
| `logical` | git worktree | Each run gets its own worktree. Fast, no OS-level sandboxing. Default. |
| `os_policy` | Seatbelt (macOS) / Bubblewrap (Linux) | Applies to setup, the single-turn agent, and command validators. Limits host writes to the cell workspace/output staging and supports `full`/`none` networking. Falls back to `logical` with a caveat only when unavailable before selection. |
| `container` | Modal | One remote container per cell, shared by setup, the single-turn agent, and command validators. Requires SDK and provider credentials; no local fallback. |
| `vm` | E2B | One remote VM per cell, shared by setup, the single-turn agent, and command validators. Requires SDK and provider credentials; no local fallback. |

OS and remote providers reject `network_policy: allowlist`; explicit allowlist rules are not implemented. `logical` does not enforce network restrictions. Multi-turn conversations require `logical`. See [Workspace Isolation](/guide/workspace-isolation) for read access, cleanup, and remote observation limitations.

::: code-group

```yaml [Development (logical)]
workspace:
  type: git_repo
  path: ./fixtures/repo
  ref: HEAD
  isolation_level: logical
```

```yaml [CI (os_policy)]
workspace:
  type: git_repo
  path: ./fixtures/repo
  ref: HEAD
  isolation_level: os_policy
  trust_level: semi_trusted
  network_policy: none
```

```yaml [Remote (vm)]
workspace:
  type: git_repo
  path: ./fixtures/repo
  ref: HEAD
  isolation_level: vm
  trust_level: untrusted
  network_policy: none
```

:::

### Setup commands

Setup commands run inside the workspace before the agent starts. Pass them as a list of argv lists — never shell strings.

```yaml{4-7}
workspace:
  type: git_repo
  path: ./fixtures/python-project
  setup:
    - [python, -m, pip, install, -r, requirements.txt]
    - [python, scripts/seed_db.py]
  isolation_level: logical
```

---

## FixtureSource

Additional files injected into the workspace alongside the primary workspace type. Supports digest verification to detect fixture drift between runs.

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `path` | `string` | yes | — | Path to the fixture file, resolved relative to `task.yaml`. |
| `digest` | `string \| null` | no | `null` | Expected SHA-256 hex digest. If provided, the engine verifies the file before injection and records the digest in the run result for comparability checks. |

```yaml{8-13}
workspace:
  type: git_repo
  path: ./fixtures/repo
  ref: HEAD
  isolation_level: logical
  fixtures:
    - path: ./fixtures/data/users.csv
      digest: "e3b0c44298fc1c149afb..."    # SHA-256 of the file
    - path: ./fixtures/data/config.json
      digest: null                           # no verification
```

::: tip Why digest matters
micro-eval uses fixture digests as part of `SameStartSnapshot` comparability checks. Two runs are only considered comparable if their fixture digests match. Without a digest, fixture changes go undetected and can silently invalidate trend analysis.
:::

---

## ToolchainSpec

Records the runtime and lockfile used by the agent's environment. The engine hashes these files and stores the fingerprint in the run result. Trend analysis uses this fingerprint to mark runs as `not_comparable` when the toolchain changes.

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `runtime` | `string \| null` | no | `null` | Runtime identifier string, e.g. `python3`, `node`. Informational only. |
| `lockfile` | `string \| null` | no | `null` | Path to a lockfile (e.g. `requirements.txt`, `package-lock.json`). The engine SHA-256 hashes this file and records the fingerprint. |

```yaml{10-12}
workspace:
  type: git_repo
  path: ./fixtures/python-project
  ref: HEAD
  isolation_level: logical
  setup:
    - [pip, install, -r, requirements.txt]
  toolchain:
    runtime: python3
    lockfile: ./fixtures/python-project/requirements.txt
```

---

## RubricSpec

Defines criteria for LLM-judge scoring. A rubric is evaluated only when deterministic expectations pass (or are absent). Human annotation can override the LLM score at any time.

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `text` | `string` | yes | — | Natural-language description of what "good" looks like. Sent verbatim to the LLM judge. |
| `dimensions` | `(string \| dict)[]` | no | `[]` | Ordered list of scoring dimensions. Each entry is either a plain string name or a dict with `name` and optional `weight` (float, default `1.0`). |

```yaml
rubric:
  text: |
    Evaluate the agent's response on the following criteria:
    1. Accuracy — does it correctly describe what changed?
    2. Brevity — is it concise without losing meaning?
    3. Actionability — does a reviewer know what to do next?
  dimensions:
    - accuracy
    - brevity
    - { name: actionability, weight: 0.5 }
```

A rubric can also be provided as a plain string shorthand:

```yaml
rubric: "The summary must be accurate, concise, and actionable."
```

::: tip Evaluation pipeline
The engine applies checks in this order:
1. Deterministic `expectations` — fast, no API calls
2. LLM judge using `rubric` — only if `expected_output` or `rubric` is set
3. Human annotation — always available in the UI, overrides LLM score
:::

---

## Complete examples

### Minimal task

```yaml
id: hello-world
name: Hello World

input_payload: |
  Print the text "Hello, World!" and nothing else.

expectations:
  - type: exit_code
    value: 0
  - type: contains
    value: "Hello, World!"
    stream: output
```

### Code-editing task with git workspace

```yaml
id: add-type-hints
name: Add type hints to Python function

description: |
  Agent must add PEP-484 type annotations to a bare Python function
  and ensure mypy passes with no errors.

input_payload: |
  Add complete type hints to the function in src/utils.py.
  Run `mypy src/utils.py` to verify — it must exit 0.

workspace:
  type: git_repo
  path: ./fixtures/python-project
  ref: add-type-hints-base
  isolation_level: os_policy
  trust_level: semi_trusted
  network_policy: none
  toolchain:
    runtime: python3
    lockfile: ./fixtures/python-project/requirements.txt

expectations:
  - type: exit_code
    value: 0
  - type: command
    command: [mypy, src/utils.py, --strict]
    cwd: "{output_dir}"
    timeout_s: 30.0

rubric:
  text: |
    Evaluate whether the type hints are complete, correct, and idiomatic.
    Partial hints that silence mypy by casting to Any are not acceptable.
  dimensions:
    - completeness
    - correctness
    - { name: idiomatic_style, weight: 0.5 }

business_impact_tier: 2
tags: [python, type-safety]
revision_id: v2
```

### File-generation task with fixtures

```yaml
id: generate-report
name: Generate CSV summary report

description: Agent reads raw transaction data and writes a summary CSV.

input_payload: |
  Read the file at input/transactions.csv.
  Write a summary report to output/summary.csv with columns:
  date, total_amount, transaction_count.
  One row per calendar day. Sort ascending by date.

workspace:
  type: files
  files:
    - ./fixtures/transactions.csv
  setup:
    - [mkdir, -p, output]
  isolation_level: logical
  fixtures:
    - path: ./fixtures/transactions.csv
      digest: "abc123def456..."

expected_output: "date,total_amount,transaction_count"

expectations:
  - type: exit_code
    value: 0
  - type: file_exists
    path: output/summary.csv
  - type: contains
    value: "date,total_amount,transaction_count"
    stream: output

business_impact_tier: 3
tags: [data-processing, csv]
```

### Adversarial/untrusted task (remote VM)

```yaml
id: eval-untrusted-agent
name: Run untrusted code in isolated VM

input_payload: |
  Solve the following coding challenge and print the result to stdout.
  {{challenge_text}}

workspace:
  type: blank
  isolation_level: vm
  trust_level: adversarial
  network_policy: none

expectations:
  - type: exit_code
    value: 0

tags: [sandboxed, untrusted]
```

::: warning vm isolation requires credentials
`isolation_level: vm` uses E2B; `container` uses Modal. Missing SDKs or provider credentials fail the run without a local fallback. Set `MICRO_EVAL_SECRET_E2B_API_KEY` for E2B, or both `MICRO_EVAL_SECRET_MODAL_TOKEN_ID` and `MICRO_EVAL_SECRET_MODAL_TOKEN_SECRET` for Modal.
:::

---

## Field quick-reference

### ExpectationSpec — type values

| `type` | What it checks | Key fields |
|---|---|---|
| `exit_code` | Agent process exit code | `value` (int) |
| `contains` | Substring in agent output | `value` (string), `stream` |
| `file_exists` | File present in workspace | `path` |
| `command` | External command exits 0 | `command` (argv list), `cwd`, `timeout_s` |
| `file_scope` | Changed files stay inside `allowed_files` and outside `readonly_files` | `allowed_files`, `readonly_files` |
| `file_changed` | A matching file was added / modified / deleted | `path` (glob), `change` |
| `change_limit` | Number of changed files is bounded | `max_files` |

### WorkspaceSpec — type values

| `type` | Use case | Required fields |
|---|---|---|
| `blank` | Generation from scratch | none |
| `files` | Static input files | `files` |
| `git_repo` | Code editing, agentic coding | `path` |

### WorkspaceSpec — isolation_level values

| `isolation_level` | Backend | Availability |
|---|---|---|
| `logical` | git worktree | Always available |
| `os_policy` | Seatbelt / Bubblewrap | macOS / Linux; degrades to logical with a caveat only when unavailable before selection |
| `container` | Modal | Requires SDK and credentials; no local fallback |
| `vm` | E2B | Requires SDK and credentials; no local fallback |
