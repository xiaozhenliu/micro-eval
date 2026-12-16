# CLI Commands

Complete reference for all `micro-eval` commands. Current version: **0.6.1**.

## Configuration Lookup Order

Every command that accepts a config file resolves it in this order:

1. `--config PATH` flag (explicit override)
2. `$MICRO_EVAL_CONFIG` environment variable
3. `./eval.yaml` in the current working directory

::: tip
Run all commands from the root of your project so that `./eval.yaml` is found automatically.
:::

---

## micro-eval init

Creates a starter `eval.yaml`, a `tasks/hello.yaml` template, and supporting task scaffolding. Safe to run in an empty directory or an existing project.

**Synopsis**

```
micro-eval init [OPTIONS]
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--force` | flag | `false` | Overwrite existing `eval.yaml` and task files if they already exist. |

**Generated files**

```
./
├── eval.yaml            # Root configuration (configurations + run settings)
└── tasks/
    └── hello.yaml       # Starter task with one expectation
```

**Examples**

::: code-group

```bash [First time]
# Scaffold a new project
micro-eval init
```

```bash [Re-scaffold]
# Overwrite existing files (useful after an upgrade)
micro-eval init --force
```

:::

**Exit codes**

| Code | Meaning |
|------|---------|
| `0` | Success — files written. |
| `1` | Error — destination exists and `--force` was not passed, or filesystem error. |

---

## micro-eval validate

Loads `eval.yaml` and all referenced task files, resolves the full `RunPlan` (Tasks × Configurations × Repetitions), and prints diagnostics. **No agents are invoked.**

Use this before every `run` to catch schema errors, missing task files, or misconfigured workspace specs early.

**Synopsis**

```
micro-eval validate [OPTIONS]
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--config PATH` | path | _(lookup order)_ | Path to the root config file. |
| `--format` | `text` \| `json` | `text` | Output format. Use `json` for machine-readable diagnostics in CI. |
| `--subject-root ALIAS=PATH` | string (repeatable) | _(none)_ | Register an extra subject root. Passing any flag replaces the three default user-level roots; `project` is reserved and cannot be redeclared. |

**What it checks**

- `eval.yaml` parses against the Pydantic schema without errors.
- Every task file referenced under `tasks:` exists and is valid.
- Each `WorkspaceSpec` has a reachable `git_repo` (for `git_repo` type) or valid file list.
- A `git_repo` `ref` resolves strictly to exactly one commit (branches, tags — annotated tags peeled to their commit —, SHAs and expressions like `HEAD~1`; option-like values, tree/blob objects, missing or ambiguous refs are refused). An invalid `ref` fails the plan phase with a non-zero exit and a fixed hint; there is no fallback to `HEAD` or another version. The same rule applies to `run --dry-run`, `build-plan`, and `workspace enqueue`.
- All `expectations` reference a supported type: `exit_code`, `contains`, `file_exists`, or `command`.
- Isolation level is available on the current platform (warns if Seatbelt/Bubblewrap is missing and falls back to `logical`).
- A declared `subject` resolves inside one of the effective subject roots (see [Subject roots](#subject-roots)); JSON diagnostics report the effective roots by alias and availability, never by path.

**Examples**

::: code-group

```bash [Default text output]
micro-eval validate
```

```bash [JSON output for CI]
micro-eval validate --format json
```

```bash [Explicit config path]
micro-eval validate --config ./experiments/finetune.yaml
```

:::

**Sample text output**

```
✓ Config loaded: eval.yaml
✓ Tasks: 3 found, 3 valid
✓ Configurations: 2
✓ RunPlan: 6 cells (3 tasks × 2 configs × 1 repetition)
✓ Workspace: git_repo @ HEAD (sha: a1b2c3d)
⚠ Isolation: seatbelt not found — falling back to logical (git worktree)
```

**Exit codes**

| Code | Meaning |
|------|---------|
| `0` | RunPlan is valid and ready to execute. |
| `1` | Unexpected error (filesystem, import failure). |
| `2` | Validation failure — schema errors or missing files; details printed to stderr. |

---

## micro-eval run

Executes the full evaluation matrix: **Tasks × Configurations × Repetitions**. Each cell is a subprocess invocation of the agent under test. Results are written to `.micro-eval/runs/<run-id>/`.

**Synopsis**

```
micro-eval run [OPTIONS]
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--config PATH` | path | _(lookup order)_ | Path to the root config file. |
| `--max-concurrency N` | int | `4` | Maximum number of agent subprocesses running simultaneously. |
| `--dry-run` | flag | `false` | Print the resolved RunPlan and exit without invoking any agent. |
| `--format` | `text` \| `json` | `text` | Progress and summary output format. |
| `--subject-root ALIAS=PATH` | string (repeatable) | _(none)_ | Register an extra subject root; see [Subject roots](#subject-roots). |

**Execution model**

- The RunPlan is expanded into an ordered list of `(task, config, repetition)` cells.
- Cells run under `asyncio` with bounded concurrency (`--max-concurrency`).
- Each agent is launched with `argv`-only argument passing — no shell string interpolation.
- Only declared agent secrets are injected. Captured text is redacted before persistence; retained binary artifacts carry `redacted: false` and a warning.
- After execution, a deterministic validator checks `expectations`; an optional LLM judge runs if configured.

**Isolation levels** (resolved at run time)

| Level | Mechanism | Platform |
|-------|-----------|----------|
| `logical` | git worktree per cell | All |
| `os_policy` | Seatbelt (macOS) / Bubblewrap (Linux) | macOS / Linux |
| `container` | Modal remote container | Requires SDK and credentials |
| `vm` | E2B remote VM | Requires SDK and credentials |

::: warning
If `os_policy` isolation is requested but the platform binary is unavailable, execution falls back to `logical` and records a caveat in the run result. Remote providers (`container` and `vm`) do **not** fall back — they fail hard if SDKs or credentials are missing. Commands must be installed or supplied inside the remote runtime; host executable paths are not portable.
:::

**Examples**

::: code-group

```bash [Default run]
micro-eval run
```

```bash [Lower concurrency]
# Useful when agents are memory-intensive
micro-eval run --max-concurrency 2
```

```bash [Dry run — inspect plan without executing]
micro-eval run --dry-run
```

```bash [JSON output for CI]
micro-eval run --format json
```

```bash [Custom config]
micro-eval run --config ./experiments/finetune.yaml --max-concurrency 8
```

:::

**Passing secrets**

```bash
# Secrets are forwarded to the agent subprocess and redacted from all logs
export MICRO_EVAL_SECRET_API_KEY=sk-...
micro-eval run
```

**Output location**

```
.micro-eval/
└── runs/
    └── <run-id>/
        ├── run.json          # RunResult (scores, decisions, caveats)
        ├── matrix.json       # Full ResultMatrix
        └── artifacts/        # Per-cell stdout, stderr, diffs
```

**Exit codes**

| Code | Meaning |
|------|---------|
| `0` | All cells completed (some may have scored 0; check the matrix). |
| `1` | Execution error — agent launch failed, filesystem error, or unhandled exception. |
| `2` | Validation failure — config or task schema error prevented the run from starting. |

---

## Subject roots

A configuration's `subject` declaration names a **root alias** plus a relative path. Roots are registered explicitly — a free-form absolute path in `eval.yaml` is never valid.

**Default roots**

| Alias | Directory | Notes |
|-------|-----------|-------|
| `project` | The project root (per workspace on the Team Server) | Reserved; always present, cannot be redeclared. |
| `claude-user` | `~/.claude/skills` | Registered only when the directory exists. |
| `agents-user` | `~/.agents/skills` | Registered only when the directory exists. |
| `codex-user` | `~/.codex/skills` | Registered only when the directory exists. |

**Explicit roots with `--subject-root ALIAS=PATH`** (repeatable; accepted by `run`, `validate`, `build-plan`, and `serve`):

- Passing any `--subject-root` flag **replaces** the three user-level defaults; only `project` plus the flagged roots remain.
- Aliases match `^[a-z][a-z0-9-]{0,31}$`; `project` is reserved. Relative paths anchor at the current working directory and `~` is expanded.
- A registered root may itself be a symlink (resolved once at registration); **below** the root, any symlink at any depth is refused — such entries appear in `micro-eval subjects list` under `skipped` with reason `symlink` instead of being selectable.
- A flagged directory that does not exist yet is kept and simply unavailable until created; a root overlapping the server data root is refused by `serve`.

The same rules apply to the Team Server, where roots are server-side directories persisted by `serve` in `server.json` (see the [Team Server guide](/guide/team-server)).

---

## micro-eval list

Lists run records discovered under `.micro-eval/runs/*/run.json`. Useful for finding a `RUN_ID` to pass to `micro-eval report`.

**Synopsis**

```
micro-eval list [OPTIONS]
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--format` | `text` \| `json` | `text` | Output format. |

**Examples**

::: code-group

```bash [Human-readable table]
micro-eval list
```

```bash [Machine-readable list]
micro-eval list --format json
```

:::

**Sample text output**

```
RUN ID                                STARTED              TASKS  CONFIGS  STATUS
run-20260615-143022-a1b2c3d4          2026-06-15 14:30:22      3        2  complete
run-20260614-091045-f9e8d7c6          2026-06-14 09:10:45      5        2  complete
run-20260613-172300-11223344          2026-06-13 17:23:00      3        3  partial
```

**Exit codes**

| Code | Meaning |
|------|---------|
| `0` | List printed (may be empty if no runs exist). |
| `1` | Error — `.micro-eval/` directory is missing or unreadable. |

---

## micro-eval report

Renders the ResultMatrix for a completed run, including per-cell scores, aggregate statistics, the candidate-relative-to-baseline task comparison, caveats, and artifact references.

**Synopsis**

```
micro-eval report [OPTIONS]
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--run RUN_ID` | string | _(latest run)_ | Run identifier from `micro-eval list`. Defaults to the most recent run. |
| `--format` | `text` \| `json` \| `html` | `text` | Output format. `html` writes a standalone report file. |
| `--output PATH` | path | `report.html` | Destination file when `--format html` is used. |

**Cost in the report**

The statistics table shows each column's cost with its source. When only some cells have a cost, the amount reads `at least $X (x/y cells, source)`; a run total line follows the table. Cost reported by Claude Code (`agent_reported`) is followed by a note that it may be a nominal value under a subscription, not a bill. The LLM judge's cost is not included.

**Decision statuses**

| Status | Meaning |
|--------|---------|
| `improved` | New configuration scores higher across all tasks. |
| `regressed` | New configuration scores lower across all tasks. |
| `mixed` | Some tasks improved, others regressed. |
| `inconclusive` | Differences are within the noise threshold. |
| `not_comparable` | Runs used different workspace snapshots or task sets. |
| `needs_human_review` | LLM judge confidence is below threshold; human annotation required. |

**Examples**

::: code-group

```bash [Latest run, text]
micro-eval report
```

```bash [Specific run, JSON]
micro-eval report --run run-20260615-143022-a1b2c3d4 --format json
```

```bash [HTML report to file]
micro-eval report --format html --output ./reports/2026-06-15.html
```

```bash [HTML to custom path]
micro-eval report \
  --run run-20260615-143022-a1b2c3d4 \
  --format html \
  --output /tmp/eval-report.html
```

:::

**Sample text output**

```
Run: run-20260615-143022-a1b2c3d4  (2026-06-15 14:30:22)
Tasks: 3  Configurations: 2  Repetitions: 1

                       config-baseline   config-new
  task: summarize           0.82            0.91  ▲
  task: classify            0.74            0.68  ▼
  task: extract             0.90            0.90  —

Comparison: candidate-new relative to config-baseline (threshold 10pp)
Decision: mixed (low)
Caveats:
  - Isolation fell back to logical (seatbelt unavailable)
  - LLM judge used for task:summarize (deterministic score N/A)
```

**Exit codes**

| Code | Meaning |
|------|---------|
| `0` | Report rendered successfully. |
| `1` | Error — run ID not found, or output path is not writable. |
| `2` | Run data is corrupt or missing required fields. |

---

## micro-eval apply-evaluation

Applies a human evaluation to a single run cell and recomputes the run's decision. Reads a JSON payload from stdin and writes the resulting evaluation, evidence, and updated decision as JSON to stdout. This is the same code path the Web UI's review surface uses when a reviewer submits pass/fail judgments — it is also available directly for scripting or CI use.

**Synopsis**

```
micro-eval apply-evaluation --run-id RUN_ID --cell-id CELL_ID [--tag TAG ...]
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--run-id` | string | _(required)_ | Run identifier from `micro-eval list`. |
| `--cell-id` | string | _(required)_ | Cell identifier within the run's ResultMatrix. |
| `--tag` | string, repeatable | _(none)_ | Failure tag for this review (`^[a-z0-9][a-z0-9_-]{0,39}$`, at most 10 distinct, duplicates dropped). An invalid or surplus tag exits with code 1 and writes nothing; the error names the tag's position, not its text. Tags never change the verdict. |

**Stdin payload**

| Field | Type | Description |
|-------|------|-------------|
| `pass_fail` | boolean | Overall pass/fail judgment for the cell. |
| `score` | number | Optional single scalar score. |
| `scores` | object | Optional per-dimension scores. |
| `comment` | string | Reviewer comment. |
| `evaluator` | string | Reviewer identity. Defaults to `"human"`. |
| `failure_tags` | string[] | Optional failure tags; merged before any `--tag` values. |

**Examples**

::: code-group

```bash [Apply a pass with a comment]
echo '{"pass_fail": true, "comment": "Matches rubric", "evaluator": "alice"}' \
  | micro-eval apply-evaluation --run-id run-20260615-143022-a1b2c3d4 --cell-id cell-003
```

:::

**Sample output**

```json
{"evaluation": {...}, "evidence": {...}, "decision": {...}}
```

**Exit codes**

| Code | Meaning |
|------|---------|
| `0` | Evaluation applied and decision recomputed successfully. |
| `1` | Invalid JSON on stdin, or run/cell not found. |

---

## micro-eval ui

Starts the local Next.js Web UI. The UI reads run data directly from `.micro-eval/` JSON files and never transmits data externally.

::: warning
`micro-eval ui` requires a source checkout of the repository with the `ui/` directory present and Node.js dependencies installed (`cd ui && npm install`). It is not available in a pip-only install.
:::

**Synopsis**

```
micro-eval ui [OPTIONS]
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--port N` | int | `3000` | Local port for the Next.js dev server. |

**Environment variables**

| Variable | Description |
|----------|-------------|
| `MICRO_EVAL_PROJECT_ROOT` | Absolute path to the project whose `.micro-eval/` directory the UI should read. Defaults to the current working directory. |

**Examples**

::: code-group

```bash [Default port]
micro-eval ui
```

```bash [Custom port]
micro-eval ui --port 4000
```

```bash [Point to another project]
MICRO_EVAL_PROJECT_ROOT=/path/to/my-agent-project micro-eval ui --port 3000
```

:::

After startup, open [http://localhost:3000](http://localhost:3000) in your browser.

::: tip
The UI hot-reloads when new runs complete. You can leave it running in a terminal tab while you iterate on `micro-eval run` in another.
:::

**Exit codes**

| Code | Meaning |
|------|---------|
| `0` | Server stopped cleanly (e.g., Ctrl-C). |
| `1` | Error — `ui/` directory not found, Node.js not installed, or port already in use. |

---

## Team Server Commands

These commands require v0.4.0+. They manage the shared intranet server, workspaces, templates, and the run queue. All `--data-root` options default to `~/.micro-eval-server`.

::: tip Intranet use only
The Team Server has **no authentication and no RBAC**. It is designed for trusted 1–20 person teams on a private network. Do not expose it on a public interface.
:::

---

### micro-eval serve

Start the Team Server: a Next.js frontend and a Python run worker as two co-located processes. This is the primary entry point for shared team use.

**Synopsis**

```
micro-eval serve [OPTIONS]
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--port N` | int | `3000` | Port for the Next.js server. |
| `--host HOST` | string | `0.0.0.0` | Bind address for the Next.js server. |
| `--data-root PATH` | path | `~/.micro-eval-server` | Root directory for server-side data (workspaces, queue, templates). |
| `--subject-root ALIAS=PATH` | string (repeatable) | _(default roots)_ | Register server-side subject roots; see [Subject roots](#subject-roots). |
| `--quick-compare-max-tools {edit,web,shell}` | choice | `edit` | Highest tool tier a quick compare may request; persisted to `server.json` at every start (omitting it restores `edit`). See [Team Server](/guide/team-server#quick-compare-tool-ceiling). |

**Description**

`micro-eval serve` starts both processes and keeps them alive together. Stopping it (Ctrl-C) shuts down both. For production-like deployments where you want to manage the worker separately, use `micro-eval serve` for the frontend and `micro-eval worker` for the worker.

On first start, the generated `server.json` allows Host values for the machine hostname, FQDN, and `--host` binding address at the serving port; loopback values are also allowed. Startup prints the effective Host allowlist. To accept another name, add its `name:port` value to `allowed_hosts` in `server.json` and restart. An existing explicit list is kept as configured.

The effective subject roots are recomputed on every start and persisted to the `subject_roots` key of `server.json` (like `--host`/`--port`, a restart without `--subject-root` returns to the default user-level roots). The worker, run admission, and the Team Server preview all read this registration. Startup prints a summary line of the effective roots; binding a non-loopback host with default roots additionally warns that the operator's personal skills become visible to every team member. Roots overlapping the data root are refused.

**Examples**

::: code-group

```bash [Default]
micro-eval serve
```

```bash [Custom port]
micro-eval serve --port 8080
```

```bash [Custom data root]
micro-eval serve --data-root /srv/micro-eval
```

:::

**Exit codes**

| Code | Meaning |
|------|---------|
| `0` | Both processes stopped cleanly. |
| `1` | Error — port in use, data root not writable, or missing Node.js. |

---

### micro-eval worker

Start the run worker as a standalone process. The worker dequeues jobs from the SQLite queue and executes them one at a time (cells within a run still use `--max-concurrency`).

**Synopsis**

```
micro-eval worker [OPTIONS]
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--data-root PATH` | path | `~/.micro-eval-server` | Root directory shared with the server. |

**Description**

In the two-process model, run `micro-eval serve --port N` in one terminal and `micro-eval worker` in another. The worker polls the SQLite queue (`<data-root>/queue.db`) for new jobs. There is always exactly **one** worker — the queue serialises runs.

**Exit codes**

| Code | Meaning |
|------|---------|
| `0` | Worker stopped cleanly. |
| `1` | Error — `data-root` not found or queue database inaccessible. |

---

### micro-eval workspace create

Create a new workspace under the server's data root.

**Synopsis**

```
micro-eval workspace create [OPTIONS]
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--name TEXT` | string | _(required)_ | Human-readable workspace name. |
| `--owner TEXT` | string | _(required)_ | Member identifier of the workspace owner. |
| `--template ID` | string | `null` | Template ID to initialise the workspace from. |
| `--description TEXT` | string | `null` | Optional description. |
| `--data-root PATH` | path | `~/.micro-eval-server` | Server data root. |

**Examples**

```bash
micro-eval workspace create --name "PR Review Eval" --owner alice --template claude-code-v1
```

---

### micro-eval workspace list

List all workspaces.

**Synopsis**

```
micro-eval workspace list [OPTIONS]
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--all` | flag | `false` | Include archived workspaces. |
| `--data-root PATH` | path | `~/.micro-eval-server` | Server data root. |

---

### micro-eval workspace update

Update workspace metadata.

**Synopsis**

```
micro-eval workspace update WORKSPACE_ID [OPTIONS]
```

**Arguments**

| Argument | Description |
|----------|-------------|
| `WORKSPACE_ID` | Workspace identifier. |

**Options**

| Option | Type | Description |
|--------|------|-------------|
| `--name TEXT` | string | New workspace name. |
| `--description TEXT` | string | New description. |
| `--status STATUS` | `active` \| `archived` | Lifecycle status. |
| `--data-root PATH` | path | Server data root. |

---

### micro-eval workspace delete

Delete a workspace and all its run data. **Irreversible.**

**Synopsis**

```
micro-eval workspace delete WORKSPACE_ID [OPTIONS]
```

**Arguments**

| Argument | Description |
|----------|-------------|
| `WORKSPACE_ID` | Workspace identifier. |

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--force` | flag | `false` | Skip the confirmation prompt. |
| `--data-root PATH` | path | `~/.micro-eval-server` | Server data root. |

---

### micro-eval workspace enqueue

Build the workspace's run plan and add it to the server queue in one locked step. This is what the Team Server UI calls when you confirm **Enqueue Run**; with `--dry-run` it only builds the plan and prints it with its admission digest (the UI's preview).

**Synopsis**

```
micro-eval workspace enqueue WORKSPACE_ID [OPTIONS]
```

**Arguments**

| Argument | Description |
|----------|-------------|
| `WORKSPACE_ID` | Workspace identifier. |

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--owner TEXT` | string | — | Member submitting the run (required unless `--dry-run`). |
| `--expected-plan-digest TEXT` | string | — | Refuse unless the freshly built plan has this digest (as printed by `--dry-run`). |
| `--dry-run` | flag | `false` | Print `{"plan_digest", "plan"}` without enqueueing. |
| `--data-root PATH` | path | `~/.micro-eval-server` | Server data root. |

**Output**

Success prints the queued job as JSON on stdout. A refusal prints one JSON object on stderr (`{"error": "<kind>", ...}`) and exits non-zero: `workspace_not_found` (1), `queue_full` (2), `workspace_not_active` (3), `plan_build_failed` (4), `plan_changed` (5), `workspace_unavailable` (6). Admission requires an active workspace, `output_dir: .micro-eval/runs`, task paths that stay inside the workspace without symlinks, and free capacity (`max_queue_size` in `server.json`).

The enqueue command has no `config_overrides` option. Edit the workspace configuration before previewing and enqueueing; the Team Server HTTP endpoint rejects a request containing `config_overrides` with `400`, and returns `202 Accepted` when the job enters the queue.

---

### micro-eval workspace quick-compare

Create a quick-compare workspace from a JSON request on stdin and enqueue it — the command behind the Team Server home page's quick compare form (see [Quick Compare](/guide/quick-compare)). It reads `{"a": <subject id|null>, "b": <subject id|null>, "prompt": string, "repetitions"?: 1|3}`; both sides must be present (use `null` for "nothing mounted"), at least one side must carry a subject, subject ids must resolve against the server's registered roots (`project:` ids are refused), and `repetitions` accepts only the integers `1` or `3`. The prompt never enters an argv and the generated columns use fixed component fields (`harness: claude-code` with the tier in `params.allowed_tools`, no argv); neither is settable from this command.

**Synopsis**

```
# --data-root must point at the same data root your `micro-eval serve` was
# started with: the subject roots are read from that server.json. Without
# it the command falls back to ~/.micro-eval-server — a different server's
# workspaces (and, per the Quick Compare guide's warning, a data root inside
# $HOME where the instruction-file isolation does not hold).
echo '{"a": null, "b": "agents-user:my-skill", "prompt": "hi"}' \
  | micro-eval workspace quick-compare --owner alice \
      --data-root /data/eval-server
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--owner TEXT` | string | — (required) | Member on whose behalf the workspace is created. |
| `--data-root PATH` | path | `~/.micro-eval-server` | Server data root whose `server.json` holds the subject roots. |

**Output**

Success prints the created job as JSON on stdout (`workspace_id`, `workspace_name`, `job_id`, `status`, `position`, `plan_digest`, and the per-column `configurations` id/role/subject mapping). A refusal prints one JSON object on stderr (`{"error", "kind"}`) and exits non-zero; kinds are `validation`, `queue_full` (the created `workspace_id` is included so the run can be enqueued later), `plan_build_failed`, `workspace_unavailable`, and `internal`. Except for `queue_full`, every failure rolls the just-created workspace back.

---

### micro-eval template create

Create a template from a local directory. Templates are read-only once created; use `template update` to replace content.

**Synopsis**

```
micro-eval template create SOURCE_DIR [OPTIONS]
```

**Arguments**

| Argument | Description |
|----------|-------------|
| `SOURCE_DIR` | Path to the local directory containing the template files. |

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--id ID` | string | _(required)_ | Unique template identifier (slug). |
| `--name TEXT` | string | _(required)_ | Human-readable template name. |
| `--description TEXT` | string | `null` | Optional description. |
| `--data-root PATH` | path | `~/.micro-eval-server` | Server data root. |

**Examples**

```bash
micro-eval template create ./my-eval-template --id claude-code-v1 --name "Claude Code v1"
```

---

### micro-eval template update

Replace a template's content with a new version from a local directory.

**Synopsis**

```
micro-eval template update TEMPLATE_ID SOURCE_DIR [OPTIONS]
```

**Arguments**

| Argument | Description |
|----------|-------------|
| `TEMPLATE_ID` | Template identifier. |
| `SOURCE_DIR` | Path to the updated template directory. |

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--data-root PATH` | path | `~/.micro-eval-server` | Server data root. |

---

### micro-eval template list

List all templates.

**Synopsis**

```
micro-eval template list [OPTIONS]
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--data-root PATH` | path | `~/.micro-eval-server` | Server data root. |

---

### micro-eval template delete

Delete a template. Workspaces that were created from this template are not affected.

**Synopsis**

```
micro-eval template delete TEMPLATE_ID [OPTIONS]
```

**Arguments**

| Argument | Description |
|----------|-------------|
| `TEMPLATE_ID` | Template identifier. |

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--data-root PATH` | path | `~/.micro-eval-server` | Server data root. |

---

### micro-eval build-plan

Construct a `RunPlan` from an `eval.yaml` and output the resolved JSON to stdout. Used internally by the server when enqueuing a job; also useful for debugging.

**Synopsis**

```
micro-eval build-plan [OPTIONS]
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--workspace ID` | string | _(required)_ | Workspace ID to resolve the plan against. |
| `--overrides JSON` | string | `null` | JSON string of field overrides applied on top of the workspace's `eval.yaml`. |
| `--subject-root ALIAS=PATH` | string (repeatable) | _(none)_ | Register an extra subject root; see [Subject roots](#subject-roots). |

**Examples**

```bash
micro-eval build-plan --workspace ws-abc123 | jq '.cells | length'
```

---

### micro-eval subjects list

List the subjects selectable from the effective roots as one JSON object. Read-only: no files are written and no subprocess is started. Use it to discover the exact `root` alias and relative path a configuration's `subject` may reference.

**Synopsis**

```
micro-eval subjects list (--project DIR [--subject-root ALIAS=PATH ...] | --data-root DIR)
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--project PATH` | path | _(none)_ | Local project root; the roots include `project` plus the defaults (or the `--subject-root` flags). |
| `--data-root PATH` | path | _(none)_ | Team Server data root: lists exactly the roots persisted by `serve` (no `project` entry). |
| `--subject-root ALIAS=PATH` | string (repeatable) | _(none)_ | Only with `--project`; replaces the default user-level roots. |

**Output shape**

```json
{
  "schema_version": "1.0",
  "roots": [{"alias": "claude-user", "available": true, "subject_count": 1, "truncated": false}],
  "subjects": [
    {"id": "claude-user:review-helper", "alias": "claude-user", "relative_path": "review-helper",
     "name": "review-helper", "version": "1.2", "digest": "<64 hex>"}
  ],
  "skipped": [{"alias": "claude-user", "relative_path": "dbs-foo", "reason": "symlink"}],
  "skipped_truncated": false,
  "truncated": false
}
```

Each `subjects` entry has exactly six fields (`id` is `<alias>:<relative_path>`); a skill reachable through two roots appears once per alias with the same `digest`. Entries visible but not selectable — symlinked skills (including a skill linked from another root), reserved names such as `.git`, oversized or unreadable candidates — are listed under `skipped` with their own location and a reason, never with the link target. Names that would reveal a declared secret are redacted (reason `redacted`) and are not selectable; directory names the response cannot represent (control characters, backslash, non-UTF-8 bytes) are replaced by a fixed `<invalid-name>` placeholder. Root availability is per registration: a missing root shows `available: false` with an empty list. Errors print one JSON object (`{"error", "kind"}`) to stderr with exit code 1.

---

### micro-eval harness list

Print the harness catalog (`claude-code`, `codex-cli`, `echo`, `custom`) as one JSON object. Read-only: no files are written and no subprocess is started.

```
micro-eval harness list --format json
```

Output: `{"schema_version": "1.0", "harnesses": [...]}`. Each harness has `id`, `display_name`, `params` (each with `name`, `type`, `default`, `choices`, `minimum`, `maximum`, `description`), `supported_subject_kinds`, `model_suggestions`, `accepts_model`, and `cost_self_report`. `micro-eval validate` additionally prints each harness-derived column's argv (`Argv: <id>` rows; `columns` with `harness`, `model`, effective `params`, and `argv` in `--format json`, `argv` being `null` for `custom` and argv-style columns).

---

### micro-eval config preview

Preview a configuration draft without saving it. Reads one JSON object from stdin (an `eval.yaml` document as JSON, with `configurations[]` or `matrix`; a matrix draft is expanded and its errors point at `matrix.<key>[<index>]`), writes nothing, and prints one JSON object. It runs the same loader and planner as `micro-eval validate`, so the argv, errors and warnings match what validating the same document would give. Task files and subject roots resolve against `--project`.

```
micro-eval config preview --project DIR < draft.json
```

| Option | Description |
|---|---|
| `--project DIR` | Project root; task files and the `project` subject root resolve against it (required) |
| `--data-root DIR` | Team Server mode: strict workspace paths and the server's registered subject roots |
| `--subject-root ALIAS=PATH` | Subject root, repeatable; replaces the default user-level roots (not with `--data-root`) |

Output:

```json
{
  "schema_version": "1.0",
  "valid": false,
  "errors": [{"path": "configurations[1].params", "message": "configuration 'b': params entry 1 is not a parameter of harness: claude-code (allowed: max_turns, permission_mode, allowed_tools)"}],
  "warnings": [],
  "baseline_id": "a",
  "columns": [
    {"id": "a", "harness": "claude-code", "model": "m1", "params": {"max_turns": 5, "permission_mode": "acceptEdits", "allowed_tools": []},
     "argv": ["claude", "-p", "--setting-sources", "project", "--output-format", "json", "--model=m1", "--permission-mode", "acceptEdits", "--max-turns", "5"],
     "differing_dimensions": null}
  ]
}
```

`argv` is the redacted derived argv (`null` for `custom` and argv-style columns). `differing_dimensions` lists, for every column except the baseline, the dimensions that differ from the baseline column (`harness` or the folded `agent`, `model`, `params`, `subject`, `environment`); it is `null` for the baseline column and whenever the draft has errors. The baseline is the single column with `role: baseline`, otherwise the first column. Columns that parsed are listed even when another column has errors. `errors[].path` is a field path such as `configurations[1].params`; an empty path means a document-level error. No declared secret value (host `MICRO_EVAL_SECRET_*` or inline `agent.env`) appears in the output.

Exit codes: `0` the draft is valid; `3` the draft has errors (the result above is on stdout); `1` the preview itself failed (stdin is not a JSON object, over 1 MiB, bad project directory, internal error; one `{"error", "kind"}` JSON object on stderr). `2` is the usual usage error.

---

### micro-eval pairwise

The blind comparison backend for two-column runs — the command group behind the compare page. Both subcommands read a single JSON object from stdin and print one JSON object to stdout; on failure they print `{"error", "kind", "reason"}` to stderr and exit 1. Messages never contain absolute paths or column identities. Run them from the project directory that owns the run.

**micro-eval pairwise view --run-id RUN_ID**

Stdin: `{"evaluator": "<member>"}`. Stdout: the blind pairwise view — pairs of `left`/`right` sides (opaque slots, randomized positions, `{status, cost, text, truncated}` each) with `total_pairs`, `voted_pairs`, `skipped_pairs`; while any pair is unvoted the view carries no column identities. After every pair is voted the view switches to revealed and includes the slot-to-configuration mapping.

**micro-eval pairwise vote --run-id RUN_ID**

Stdin: `{"pair_id": string, "winner": "left"|"right"|"same", "comment": string, "evaluator": "<member>", "left_failure_tags": string[], "right_failure_tags": string[]}` (both tag lists optional; each list is written to the human record of the cell shown on that side). Invalid tags fail with reason `invalid_failure_tags` and write nothing. Records two human evaluation records (winner passes, loser fails; `same` passes both) carrying `evaluator_meta.pairwise_vote`. Stdout: the vote response without identity fields. Voting twice on the same pair as the same member fails with kind `conflict`.

---

### micro-eval queue status

Show the current state of the run queue.

**Synopsis**

```
micro-eval queue status [OPTIONS]
```

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--data-root PATH` | path | `~/.micro-eval-server` | Server data root. |

**Sample output**

```
Queue: 2 queued, 1 running, 14 done
Running: job-20260619-001 (workspace: ws-abc123, owner: alice, started 4m ago)
Queued:
  job-20260619-002  ws-def456  bob   enqueued 2m ago
  job-20260619-003  ws-ghi789  carol enqueued 1m ago
```

---

### micro-eval queue cancel

Cancel a queued or running job.

**Synopsis**

```
micro-eval queue cancel JOB_ID [OPTIONS]
```

**Arguments**

| Argument | Description |
|----------|-------------|
| `JOB_ID` | Job identifier from `micro-eval queue status`. |

**Options**

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `--data-root PATH` | path | `~/.micro-eval-server` | Server data root. |

**Description**

For a **queued** job, cancellation is immediate. For a **running** job, a cancellation request is recorded; the worker finishes the current cell and then stops. The job transitions to `cancelled` status.

**Exit codes**

| Code | Meaning |
|------|---------|
| `0` | Cancellation recorded. |
| `1` | Job ID not found or already in a terminal state (`done`, `failed`, `cancelled`). |

---

## Global Options

These options are accepted by every command:

| Option | Description |
|--------|-------------|
| `--help` | Show help text and exit. |
| `--version` | Print the `micro-eval` version and exit. |

```bash
micro-eval --version
# micro-eval 0.6.1
```

---

## Environment Variables Reference

| Variable | Used by | Description |
|----------|---------|-------------|
| `MICRO_EVAL_CONFIG` | all | Default config path when `--config` is not passed. |
| `MICRO_EVAL_PROJECT_ROOT` | `ui` | Root directory whose `.micro-eval/` the UI reads. |
| `MICRO_EVAL_SECRET_*` | `run` | Secrets forwarded to agent subprocesses; auto-redacted from logs. |
| `LANGFUSE_PUBLIC_KEY` | `run` | Optional Langfuse observability (cost/latency tracing). |
| `LANGFUSE_SECRET_KEY` | `run` | Optional Langfuse observability. |
| `LANGFUSE_HOST` | `run` | Optional Langfuse host override. |

::: danger
Never hard-code secrets in `eval.yaml`. Use `MICRO_EVAL_SECRET_*` environment variables. Their values are redacted from captured text before persistence; binary artifacts are not sanitized and retain a warning.
:::

---

## Quick Reference

```bash
# Scaffold
micro-eval init

# Validate before running
micro-eval validate

# Execute
micro-eval run --max-concurrency 4

# Find the run ID
micro-eval list

# Read the report
micro-eval report --run <RUN_ID> --format html --output report.html

# Open the local-only web UI
micro-eval ui

# --- Team Server (v0.4.0+) ---

# Start the team server (Next.js + worker)
micro-eval serve --port 3000

# Manage workspaces
micro-eval workspace create --name "My Eval" --owner alice
micro-eval workspace list
micro-eval workspace update <WORKSPACE_ID> --status archived

# Manage templates (CLI-only, read-only in browser)
micro-eval template create ./my-template --id my-tmpl --name "My Template"
micro-eval template list

# Check the queue
micro-eval queue status
micro-eval queue cancel <JOB_ID>
```
