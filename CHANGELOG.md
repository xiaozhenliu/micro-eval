# Changelog

All notable changes to `micro-eval` are documented here.

## 0.6.2 - 2026-12-16

A maintenance release that makes the public CI pass again. The product, schemas, stored projects and results are unchanged from 0.6.1.

### Fixed

- The UI test job now installs uv and the Python dependencies, which the route tests need to run the real CLI, and the quick compare form tests wait for the subject listing to load instead of acting on a form that is still loading.

## 0.6.1 - 2026-12-16

A fix release for problems found in the public CI of 0.6.0. Projects, schemas and results are unchanged.

### Fixed

- On Linux, `os_policy` cells whose agent CLI is installed outside the system directories (for example Codex or Claude Code under nvm, an npm global prefix or `~/.local`) no longer fail with `bwrap: execvp ...: No such file or directory`. Bubblewrap now mounts the executable's install directory read-only; it never mounts your home directory or `/` this way, and write and network restrictions are unchanged.
- The UI lock file entry for `napi-postinstall` names the version of its tarball again, so `npm ci` accepts the lock file.

## 0.6.0 - 2026-12-16

This release completes the "comparisons you can trust, control and repeat" iteration (internal I9.2). A column is now built from its parts (harness, model, subject, parameters, environment) in the browser form or in `eval.yaml`. Decisions say which dimension differs between the two columns and refuse to conclude when more than one does, unless declared. Claude Code, Codex and custom programs can each have a skill, a prompt or an instructions file mounted per column. Claude Code cost is reported with its coverage, and a budget stops scheduling. Reviewers can tag failures and see them counted per column, and cross-run drift names the changed dimension. Older argv-only projects and older quick compare projects still open, run and save without a semantic change.

### Fixed

- The Codex CLI preset of the Web form, the `agent-codefix-showdown` example wrapper and the Team Server seed template wrapper no longer put `--ask-for-approval never` after `codex exec`, where Codex rejects it (`unexpected argument`); they use `-c approval_policy="never"`.
- `repetitions` is now capped at 100 per column (hand-written `configurations[i].repetitions` and `matrix.repetitions`) and a run may have at most 2000 cells in total (tasks x repetitions, summed over columns). A value such as `repetitions: 1000000000` used to make `validate`, `config preview`, `run` and `build-plan` hang while every cell was enumerated; they now fail at once with a field-path error (preview reports a draft error, exit 3) that states the computed total and the limit. The config editor forms and the web form enforce the same cap. Runs and plans already stored with larger values still load.
- `config preview` now hides an outside directory completely even when its name contains a quote, double quote or backtick; the part after the quote used to remain in a warning.

### Added

- The browser configuration form now edits a column's environment and a custom column's mount rules. An **Environment** section sets the column's `isolation_level`, `trust_level`, `network_policy` and memory/CPU limits, shows under each field the effective value and the layer it comes from (this column, project defaults, the task file or the built-in default), and the preview lists `environment` among the differing dimensions. Its **Project defaults** part edits `defaults.environment` and saves on its own (`PUT /api/workspaces/[id]/project/defaults`, CLI `micro-eval config set-defaults-environment`); unsaved defaults already count in the preview. Custom columns get a **Mount** editor for `target_dir`, `target_file` and `{subject_file}`, with an illegal path reported at its field. A resource limit equal to a declared secret value is shown as `[REDACTED:NAME]`, and the placeholder keeps the stored number when sent back. Opening a project and saving without a change leaves `eval.yaml` unchanged, including hand-written columns that spell out only `id` and `harness`.
- The browser configuration form now builds each column from its parts instead of a preset: a harness list from the harness catalog, a free-text model with catalog suggestions, a subject selector, a parameter form generated from the harness's parameter table, and a **Duplicate** action that copies a column so you can change one part (environment variables whose value is a declared secret are not copied; the form says which, and the secret belongs under Required secrets). A Preview area sends only the edited column to the server, which previews the stored `eval.yaml` with that column replaced (project defaults, guardrails and the task source stay as stored, and secret values never reach the browser), and shows each column's derived command line, the dimensions that differ from the baseline, and validation errors at the field they belong to. Custom columns keep the argv editor. Argv-only columns from older projects show as **Custom**, and opening a project and saving it without a change leaves `eval.yaml` unchanged. Editing a column's environment and mount rules in the form is not included yet.
- Columns can now run in their own environment. A configuration may declare `environment: {isolation_level, trust_level, network_policy, resource_limits}`, and `defaults.environment` gives a project-wide value. Each field is looked up on its own: column, then `defaults.environment`, then the old `workspace` fields of the task, then `logical`; when a column or the default replaces a different value the task file declares, validate says so. Old task-level fields keep working unchanged, and projects that declare neither keep their `config_hash` and digests. The task setup runs in the column's own environment, and a setup that fails there is reported as the separate cell failure type `setup_failed` (the cell status stays `error`): it is not counted as an agent failure, the decision carries a `setup_failed:<task>:<configuration>` caveat, and the run page heatmap shows it apart from pass rates; the cell stays out of the pass-rate denominator under every denominator policy, so a column whose cells all failed setup gets no verdict. Two columns whose environments are declared differently no longer fail the snapshot gate only because their setup results differ (a setup that differs between repetitions of the same column still does). `run.json` (`same_start_snapshot.environments`) and `manifest.json` (`environments`) record the effective environment per column and task; `SameStartSnapshot.sandbox_policy` and `network_policy` are empty when the columns differ instead of `"mixed"`. Two columns that differ only in environment report the `environment` comparability dimension. A conversational task whose column resolves to a non-logical isolation level is now refused when the plan is built (this also covers the old task fields). `resource_limits` accepts `memory_mb` and `cpu_cores` and only the Modal (`container`) provider enforces them; a limit on any other isolation level is a validation error rather than being ignored, and unknown environment keys are rejected without echoing the key. Quick compare now writes the shared isolation to `defaults.environment` instead of the task. `matrix.environments` is still refused.
- Claude Code columns can now compare two appended system prompts or two versions of `CLAUDE.md`: declare `subject: {kind: prompt, path: ...}` or `subject: {kind: instructions, path: ...}` (a single regular UTF-8 file, at most `guardrails.artifact_cap_bytes`, resolved through the same roots and symlink rules as a skill). A `prompt` subject is copied into the cell's private output staging area (not the workspace, so not the agent diff) and passed as a separate argv element to `--append-system-prompt-file`; the plan and manifest show the placeholder `{subject_file}`, never a host path. An `instructions` subject is written to `<workspace>/CLAUDE.md` and replaces an existing file; the cell's `subject_mount` records `replaced` and `replaced_sha256` (the digest of the old content, never the content), the replacement is not counted as an agent change, and later agent edits still are. A symlinked `CLAUDE.md`, or a parent that is not a real directory, makes that cell fail without following it. Both kinds are validation errors on any other harness and on custom columns; the content digest includes the kind so the `subject` dimension tells a prompt change from an instructions change. Custom `mount` rules are not part of this change; Codex mounting is described below.
- New harness `codex-cli`: a column can declare `harness: codex-cli` (optional `model`, and `params.sandbox` of `workspace-write` (default) or `read-only`) and micro-eval derives `codex exec -c approval_policy="never" -s <sandbox> [--model=<model>] --skip-git-repo-check --ephemeral --color never -o {output_file} -`, verified with `codex-cli 0.160.0`. The prompt goes through stdin and the file Codex writes through `-o` is the cell output; cost is unavailable. `danger-full-access` is not offered. Subjects and Codex isolation are described in the next entry. Harness catalog entries can now declare their `output_mode`.
- `codex-cli` columns can now compare the same skill or the same `AGENTS.md`: `subject: {kind: skill, ...}` is copied to `.agents/skills/<name>/` in the cell workspace and `subject: {kind: instructions, ...}` is written to `AGENTS.md`, replacing an existing file (the cell's `subject_mount` records `replaced` and `replaced_sha256`, the replacement is not an agent change, and a symlinked `AGENTS.md` makes the cell fail without being followed). `prompt` is not supported on `codex-cli` (`codex exec` has no system-prompt option) and fails validation with `harness codex-cli does not support subject kind 'prompt'`. Only the one target directory `.agents/skills/<name>/` may be written under the protected `.agents` name; other protected paths stay refused for the engine and the agent. To keep your own skills out of every column, each `codex-cli` cell now runs with an isolated `CODEX_HOME`, holding only a copy of your `auth.json` (mode 0600, taken from `$CODEX_HOME/auth.json` if your environment sets it, otherwise `~/.codex/auth.json`), and an empty `HOME`; both directories are private (0700), live in the cell's output staging area, are deleted when the cell ends and never appear in artifacts, manifests, evidence, logs or stderr summaries; their paths and every string value of 16 or more characters in the login copy (including a token Codex refreshes during the cell) are redacted from captured stdout, stderr and output, workspace diffs, results and error messages, including when the cell fails with an unexpected error. User-level skills (`~/.codex/skills`, `~/.agents/skills`) are therefore not visible to any column; Codex's built-in system skills still are and are identical in every column. Because your `config.toml` and global `~/.codex/AGENTS.md` are not copied either, set `model` on the column. Side effect: tools the agent runs cannot see `~/.gitconfig`, package-manager caches or other home-directory config, so tasks that depend on them may fail (the same for every column); validate and every cell say so (`codex-cli runs with an isolated CODEX_HOME (only a copy of auth.json) and an empty HOME: ...`). If Codex refreshes its login token during a cell, micro-eval does not write the new token back to `~/.codex/auth.json` and never touches that file; the cell gets the warning ``codex-cli: Codex changed its login file during this cell; the new token was not written back to your original login file, so you may need to run `codex login` again``, and if a later `codex` command reports an expired login you should run `codex login` again. A missing login file is not an error (an API key from the environment can still authenticate) and produces `codex-cli: no Codex login file was found; the cell runs without one (an API key from the environment can still authenticate)`; an unsafe or unreadable one (symlink, non-regular, over 1 MiB) is not copied and produces `codex-cli: the Codex login file could not be read safely; the cell runs without it`. `codex-cli` columns now start under `isolation_level: os_policy` on macOS (Seatbelt allows the isolated homes, which sit inside the already writable output staging area, and nothing broader, plus two read-only permissions for the macOS preferences service), so the earlier validate warning that Codex failed to start in that sandbox is gone. Codex subjects are not supported on remote providers (Modal, E2B), which skip `.agents` in transfers: a `codex-cli` column with a subject fails at mount time with a fixed message, and a `codex-cli` column without a subject on a remote provider runs without isolated homes in the fresh remote sandbox.
- Custom columns can now compare any subject kind: a `harness: custom` column (or an argv-only column without `harness`) may declare `mount: {skill: {target_dir: ...}, instructions: {target_file: ...}, prompt: {}}` to say where its own program reads each kind from. A `skill` is copied to `<workspace>/<target_dir>/<name>/`, an `instructions` file is written to `<workspace>/<target_file>` (replacing an existing regular file, with the same `replaced` / `replaced_sha256` evidence and diff baseline as `CLAUDE.md`), and a `prompt` file is staged in the cell's private output area and reaches the program only as an `agent.command` element that is exactly `{subject_file}`. `target_dir` / `target_file` must be relative POSIX paths whose segments use only the POSIX portable filename characters `A-Z a-z 0-9 . _ -` (no `..`, empty segments, backslashes, `:`, spaces or non-ASCII characters) and none of the protected names `.git`, `.micro-eval`, `.scratch`, `.codex`, `.agents` in any letter case (`.GIT` is refused too, since the common file systems treat it as `.git`); the engine repeats the boundary check, including the case-insensitive protected names, when it writes and never follows a symlink. A custom column that declares a subject without the matching rule fails validation (`subject kind '<kind>' needs a mount rule; declare mount.<kind> on this custom column`); `mount` on a catalog harness fails (`mount is only allowed for harness: custom`); `{subject_file}` inside a longer argument, a `mount.prompt` rule without the element, or the element on a `harness: custom` column without a prompt subject fail too (an argv-only column without `mount.prompt` keeps its argv as before) (see the eval.yaml reference for the exact texts). `prompt` and `instructions` mounts are local-only. The `mount` is part of a custom column's `harness` dimension digest and replay digest only when declared. Argv-only columns without `mount` keep the implicit `.claude/skills` skill rule, its transition warning and every digest unchanged; writing `mount: {skill: {target_dir: .claude/skills}}` explicitly behaves identically. `micro-eval harness list` now shows `skill`, `prompt` and `instructions` for `custom`.
- `eval.yaml` accepts a `matrix:` section that expands into columns, so you do not hand-write each one: `harnesses` (required), `models`, `subjects`, `params`, `environments` and `repetitions`. Every combination becomes one column with a generated id (value ids joined with `-`, single-valued keys left out); the first combination is the baseline. The expanded result is identical to the hand-written `configurations:` (digests, plan, manifest), `validate` and `config preview` show the expanded columns and argv, and errors name the offending `matrix.<key>[<index>]`. `matrix:` together with `configurations:`, unknown keys, `harness: custom`, colliding ids and more than 100 columns are validation errors. `environments` is recognized but any non-empty value is refused until column-level environments exist. The web forms refuse to edit a file that uses `matrix:`.
- New **quick compare** journey on the Team Server home page: pick a skill (or "none") for sides A and B from the subject listing, write one prompt, optionally enable "Run 3 times", and press Run. The server generates a standard two-column workspace (`quick-<UTC timestamp>`, owned by the submitting member) whose columns are identical except for the mounted subject, runs both with Claude Code (`claude -p --setting-sources project --permission-mode acceptEdits --max-turns 10`), and enqueues it through the normal admission path. The browser follows the job and lands on the blind comparison page when it finishes. At least one side must carry a subject; the same subject on both sides is allowed with a variance-only notice. The new `POST /api/quick-compare` endpoint and the `workspace quick-compare` CLI bridge accept `repetitions` of exactly `1` or `3` (anything else is refused) and roll the created workspace back on every failure except a full queue.
- New **blind side-by-side comparison** page at `/workspace/[id]/run/[runId]/compare` for any finished two-column run: one pair per repetition, randomized left/right slots, and no column identities (or links to run details) until every pair is voted. Votes (`Left is better` / `Right is better` / `Same`, plus an optional shared comment) land as two human evaluation records carrying `evaluator_meta.pairwise_vote` and the member identity; a member voting twice on the same pair is refused. After the reveal the page shows identities, the recomputed decision summary, and an "Edit as full project" link into the generated workspace's configuration form (the mounted subject is preserved on save and shown read-only). Backed by `GET/POST /api/workspaces/[id]/runs/[runId]/pairwise` and the new `micro-eval pairwise view|vote` CLI commands.
- New offline example `examples/skill-quick-compare`: the same skill name in two versions mounted per column, executed by a deterministic echo fixture, with post-run checks asserting each column's marker and the subject evidence (`same_start_snapshot.subjects`, per-cell `subject_mount`, per-cell `kind=subject_mount` manifest evidence) — no model, network, or secrets, so it runs in CI.
- Subjects can now be selected from explicitly registered roots beyond the project directory. Default roots are `project` plus the existing `~/.claude/skills` (`claude-user`), `~/.agents/skills` (`agents-user`), and `~/.codex/skills` (`codex-user`) directories; missing defaults are skipped with a local log line. `micro-eval run`, `validate`, `build-plan`, and `serve` accept a repeatable `--subject-root ALIAS=PATH` flag that replaces the three user-level defaults (`project` stays reserved and cannot be redeclared); a declared root may itself be a symlink and is resolved once at registration.
- New read-only command `micro-eval subjects list` prints the selectable subjects as one JSON object (`{schema_version, roots, subjects, skipped, skipped_truncated, truncated}`). Local mode takes `--project` (plus `--subject-root`); Team Server mode takes `--data-root` and lists the roots persisted by `serve`. Entries carry exactly id, alias, relative_path, name, version, and content digest; entries that are visible but not selectable (e.g. symlinked skills) are reported under `skipped` with a reason, capped at 500 with `skipped_truncated`.
- `micro-eval serve` persists the effective subject roots to `server.json` (rewritten on every start, so a restart without flags returns to the defaults) and passes them to the worker; Team Server preview, enqueue, and the worker all read the same registration. Roots overlapping the server data root are refused at startup, and binding non-loopback with default roots logs a warning that personal skills become team-visible.
- New Team Server endpoint `GET /api/subjects` returning the subject listing (server mode only, `Cache-Control: no-store`, no absolute paths).
- `micro-eval validate --format json` now reports the effective `subject_roots` (alias and availability, no paths); text mode prints a `Subject roots` line with missing default roots.
- Configurations can now declare a `subject` (the experimental variable): `subject: {kind: skill, root: project, path: skills/foo, version: "1.0"}` mounts the skill directory into the cell workspace at `.claude/skills/<name>/` after setup and before the agent starts, identically for local, OS-policy, and remote (E2B/Modal) cells. `micro-eval validate` reports per-column subject evidence (kind, root alias, relative path, name, version, content digest, file count, byte count) with no absolute host paths.
- Run records now carry `same_start_snapshot.subjects` per configuration, and each mounted cell records `subject_mount` on its result plus a `kind=subject_mount` manifest evidence item. A subject whose content changes between plan and cell start downgrades that cell's snapshot gate to `warn` (`subject_digest` mismatch) and the decision to `not_comparable`.
- The replay digest now includes per-configuration subject content digests, but only when at least one column declares a subject; projects without subjects keep their existing digests and `config_hash` exactly.
- Tasks can declare three file-scope expectations: `file_scope` (`allowed_files` allow-list and `readonly_files` deny-list globs), `file_changed` (a path glob that must be added, modified, deleted, or any of these), and `change_limit` (`max_files`). The engine compares a file list taken right before the agent starts with one taken right after it finishes (no symlink following, `.git` and bytecode caches ignored); writing outside the allowed files, touching a read-only file, missing a required change, exceeding the file limit, or a new symlink that escapes the workspace fails the cell with path-level evidence, and an unavailable change list also fails rather than passes. Matching tasks get a `workspace-changes.json` artifact (paths, change type, and sizes only; redacted; no hashes or file contents). Globs are validated at load time (absolute paths, `..`, backslashes, and drive prefixes are refused). Projects that declare none of these expectations are unchanged: no scan, no new artifact, same digests. The five bundled starter tasks now declare `file_scope` (their `tests/` directory read-only, only the module file allowed), so an agent that edits tests or other files is reported with exact paths; the `verify_protected` hash check stays as a backstop. The task.yaml reference and guides (English and Chinese) document the three expectations, their glob rules, and known limits.
- Quick compare columns can each choose a tool permission tier: `edit` (default, unchanged argv), `web` (adds `--allowedTools WebSearch,WebFetch`), or `shell` (also Bash; the whole task then runs under the `os_policy` sandbox with `network_policy: full` and a `claude_code_shell` profile that only redirects Claude Code's scratch directory into the cell's private output area). Columns may differ in the subject or the tier, never both. `micro-eval serve --quick-compare-max-tools edit|web|shell` sets the server ceiling (default `edit`), exposed read-only with a `sandbox_available` flag at `GET /api/quick-compare/limits`; any non-`edit` tier needs an explicit confirmation, and `shell` without a usable sandbox needs a second confirmation instead of a silent downgrade. Confirmations are frozen into the admitted plan and the ceiling is rechecked by the worker. Manifests record per-cell `tool_permissions` evidence, decisions carry web/shell risk caveats (the sandbox limits writes only; host files, credentials, and the network stay reachable), and the blind comparison page shows each column's tier only after voting, with "This comparison tests tool permissions, not a skill." when only the tier differs.

- Decisions now say in which dimensions the baseline and candidate columns differ. `DecisionReport.comparability` records `status` (`comparable`, `not_comparable`, or `legacy`), `differing_dimensions`, and `tested_dimensions`, computed from the new per-column `same_start_snapshot.dimension_digests` (harness, model, params, subject, environment; each a SHA-256 digest taken at plan time, never containing declared secret values). Until the harness catalog exists, every `agent.command` column is a custom harness whose digest covers the whole agent section, so a differing command shows up as one `agent` dimension. No differing dimension is an A/A comparison and carries a run-to-run variance caveat; one differing dimension decides as before; several are `not_comparable` unless all are listed in the new `evaluation.tested_dimensions`. Runs recorded earlier read back as `legacy` with their old conclusion unchanged, and voting again never changes the result. The run page conclusion card and the blind comparison reveal page list the differing dimensions and explain a `not_comparable` result.

- Human reviewers can now tag a cell with failure tags, and the run page counts them per column. `EvaluationResult` gains `failure_tags` (human results only; omitted from `run.json` when empty, so older records and goldens are unchanged). Each tag matches `^[a-z0-9][a-z0-9_-]{0,39}$`, at most 10 distinct tags per result, de-duplicated in input order; an invalid tag or a tag equal to a configured secret value is refused on every write path (CLI, Next routes, Python models) with an error that names the tag's position, never its text. Tags can be entered in the annotation panel (with suggestions from tags already used in the project), once per side on the blind comparison page (`left_failure_tags` / `right_failure_tags` in the pairwise vote request and CLI payload), and with a repeatable `micro-eval apply-evaluation --tag`. The comparison table shows, under each column header, how many reviewed cells carry each tag (only the last human review of a cell counts, with the number of reviewed cells as the denominator); tags render as plain text and never change the verdict, confidence, or caveats.

- Cross-run drift is now judged per dimension. When a column (same configuration id) of the next run has a different digest for some dimension (harness, model, params, subject, environment) than its previous run, the run's caveats name the column and the changed dimensions, for example `configuration 'cand' changed in dimension subject (a1b2c3d4→e5f6a7b8) since run <id>`; a skill whose files change under the same path is reported as `subject`. Changing only `repetitions`, a display name, or a role no longer reports drift. Only digests appear in the message, never config values. Runs recorded before dimension digests keep the old whole-configuration comparison.
- The SQLite trend index (schema version 2, upgraded automatically on open from the run files) now stores per-column dimension digests and drift records, and the trends API (`GET /api/trends`, `GET /api/workspaces/[id]/trends`) returns per-dimension breakpoints: each point carries `drift_basis`, `previous_run_id` and `drift_dimensions`, and each series carries `breakpoints` and `dimension_breakpoints`; points next to a pre-dimension run fall back to the old run-hash comparison (`drift_basis: "legacy"`). The trends page itself is not part of this change.
- Columns can now declare their components instead of an argv: `harness` (`claude-code`, `echo`, or `custom`), `model` (free text), and `params` (validated against the harness's parameter table: for `claude-code`, `max_turns` 1-200, `permission_mode` `acceptEdits`/`default`/`plan`, and `allowed_tools` as a subset of `WebSearch`/`WebFetch`/`Bash`). The harness catalog is a code constant; `agent.command`, `input_mode`, and `output_mode` are only allowed on `custom` columns and are derived for the others. `claude-code` runs as `claude -p --setting-sources project --output-format json` plus the declared options; the cell output is the JSON `result` field and the redacted raw JSON is kept as a `harness-output.json` artifact (within the artifact size cap). When stdout is not valid JSON it is shown unchanged. `echo` is a deterministic fixture harness that needs no model. A column with only `agent.command` and no `harness` is read as `custom`, with the same implicit skill mount and warning as before, and its digests are unchanged.
- The derived argv is always a list (never a shell string). The model is passed as a single `--model=<value>` element, so a value that starts with `-` cannot become another option. It is recorded, with secrets redacted, in the plan and in `manifest.json` (`derived_argv`), and `micro-eval validate` prints it per column (`Argv:` rows in text mode, `columns` in JSON). A model or param value that contains a declared secret fails the plan.
- New read-only catalog interfaces: `micro-eval harness list --format json` and `GET /api/harnesses` (which calls the CLI).
- The `model` and `params` comparability dimensions are now real digests (the `params` digest applies harness defaults, so writing a default explicitly equals omitting it). The `harness` dimension of a catalog harness also covers the column's `env`, `timeout_s`, and `required_secrets` names; `custom` and argv-only columns keep the whole-agent-section digest.
- New configuration preview for the component form: `micro-eval config preview --project <dir>` reads a draft (an eval.yaml document as JSON) from stdin without writing it, and prints one JSON object with `valid`, `errors` (field path plus message, for example `configurations[1].params`), `warnings`, `baseline_id`, and per column the redacted derived argv and the dimensions that differ from the baseline column. It runs the same loader and planner as `micro-eval validate`, so argv, errors and warnings agree for the same document; task files and subject roots resolve against `--project`. Exit codes: `0` valid draft, `3` the draft has errors (result on stdout), `1` the preview itself failed (JSON error on stderr). Host and inline `agent.env` secrets never appear in the output. The Team Server route `POST /api/workspaces/[id]/project/preview` calls it with the draft on stdin (argv list, no shell, 1 MiB request cap, 20 s timeout) and answers `200` with the result, including `valid: false`. `micro-eval config preview --column` and `POST /api/workspaces/[id]/project/preview-column` preview the stored `eval.yaml` with one edited column (stdin `{"editing_id", "configuration"}`) and add `edited_index` and `configuration_ids` to the result; this is what the component form calls.
- `claude-code` columns now report their own cost: the `total_cost_usd` of the `--output-format json` result object becomes the cell cost with `source: agent_reported` and the new `CostMetric.reporter: claude-code`. Cost sources are chosen per cell in the order agent-reported, Langfuse, unavailable; `TraceRef.cost_sources` keeps every source that has an amount. Only the harness's structured output is read (never more than `guardrails.artifact_cap_bytes`, and never the last line of stdout, so a plain-text or `custom` agent cannot report a cost); the amount must be a finite non-negative number, otherwise the cost is unavailable and the trace summary records a fixed `cost_warning` code. Killed or timed-out cells have no agent-reported cost, and nothing is ever estimated. Run and column totals carry coverage (`covered_cells` / `total_cells`, new `AggregationResult.total_cost`): the CLI report, the review cost panel and the blind compare page show "at least $X (x/y cells)" when only some cells have a cost, and label Claude Code amounts as a nominal value under a subscription. The LLM judge's cost is not counted. Old `run.json` files without these fields still parse.
- `evaluation.budget.budget_usd` now caps the cost of one run. `evaluation.budget` is a typed model with one field, a finite number greater than 0 (`null`, absent and `{}` mean no limit); a bad value is a configuration error on `evaluation.budget.budget_usd` that never echoes the value, and other keys in an older file give one migration warning that does not name them. Before each cell is scheduled the kernel adds up the known cost of the finished cells (the effective cost source of each cell; unknown cost counts as 0; LLM judge cost is never counted); once the total reaches the budget no new cell starts, while running cells finish, so the run can overshoot by about `max_concurrency - 1` cells. The run ends `partial` with the new `RunRecord.stop_reason: budget_exceeded` (a run whose last cell reaches the budget is `completed`, and a cancelled run stays `cancelled`). The decision is `inconclusive` with the caveats `budget_exceeded: N/M cells not executed` and the not-executed cell ids (at most 20, then "and K more"), plus `budget_cost_unknown` when executed cells had no known cost. `validate`, `config preview` and the start of `run` warn when a budget is set but no column has a cost source (no harness reports its own cost and Langfuse is not configured); the run proceeds and the budget never stops it. The run page (legacy and `/proto`) shows the stop reason, the cap and the not-executed cells, and the matrix marks cells that never ran. Quick compare sets no budget. Old `run.json` and `plan.json` files still load; an invalid stored budget reads as no limit.

### Changed

- The Web form's agent presets (and the UI preset module) are removed; the form no longer builds any command line in the browser. Saving a component column no longer writes `agent` defaults it did not set (for example `input_mode`), so reopening and saving a column does not add lines to `eval.yaml`.
- Quick compare now generates its project in the component form: both columns are `harness: claude-code` with `params: {max_turns: 10, permission_mode: acceptEdits, allowed_tools: [<tier tools>]}` and no hand-written argv, so the cell output is the JSON `result` and the self-reported cost is recorded. Tool tiers keep their sandbox, `tool_permissions` evidence and decision caveats: the engine now recognises the exact argv a `claude-code` column derives for a tier (and, as before, the legacy hand-written argv of projects generated earlier, which still open and run unchanged). A skill comparison differs only in `subject`, a tier-only comparison only in `params`. The edit/edit `eval.yaml` is no longer byte-identical to the earlier format. The shared sandbox and network setting still lives on the task until run-level `defaults.environment` ships.
- Secret redaction now also masks the JSON-escaped forms of each secret value (quotes, backslashes, control characters, and `\uXXXX`-escaped non-ASCII characters), so a secret cannot leak through structured agent output.
- Component column validation is stricter: a value in `agent.command`, `input_mode`, or `output_mode` is rejected on a non-custom column even when it equals the derived value; `params` that is not a mapping (`[]`, `false`, `0`) is an error; an unknown param name is never echoed (the error names its position and the allowed params), and config errors printed by `validate`, `run`, `build-plan`, and the editor are masked for declared secret values. An oversized `harness-output.json` is no longer stored as a cut-off document: it is left empty with `warning=skipped_oversized` in the manifest, and the stored JSON is compact.
- Quick compare jobs (opened with `?then=compare`, which only the quick compare form produces) now land on the blind comparison page when they finish; every other job keeps going to the run page, and failed or cancelled jobs never auto-redirect.
- `skills_profile` is deprecated: it is still accepted and still participates in configuration digests, but it was never delivered to the agent. Non-empty values now produce a validation warning pointing at `subject` as the replacement.
- A configuration whose `agent.command[0]` is not `claude` while declaring a `skill` subject gets a validation warning that the agent may not read the Claude Code mount location (suppressed by setting `agent.env.MICRO_EVAL_TEST_HARNESS: echo-subject` for the deterministic echo fixture).
- The Team Server plan admission digest now folds in subject content digests, so editing a skill file after previewing invalidates `expected_plan_digest`; plans without subjects keep their previous digest.
- Cost totals no longer present a partial sum as complete: a column or run total over cells where some have no cost now carries its coverage and reads "at least".
- `agent.env` that is not a mapping (for example a list) is now a validation error, `agent.env must be a mapping`, instead of an internal error in `validate`, `run`, and the configuration preview.

### Fixed

- Secret redaction now keeps both values when an agent `env` entry reuses the name of a host `MICRO_EVAL_SECRET_*` variable: the host value no longer escapes redaction (for example in the judge model recorded by skipped-judge evidence in `manifest.json` and `run.json`). When a Team Server run fails with an exception, the queue error, `run.json` failure reason, and worker log now redact `agent.env` secret values too, and the log no longer includes the raw exception traceback. Text and HTML reports now list cells whose enabled LLM judge was skipped, with the status and reason.
- The workspace page's run gate now tells invalid configurations and invalid task files apart: configuration errors point at the Advanced tab, broken task files point at the Tasks tab, instead of always saying "Fix N invalid entries in the Advanced tab".
- The Team Server navigation's member name no longer causes a hydration mismatch: the first client render matches the server output and the stored name appears right after hydration.
- The blind comparison page no longer labels normally finished columns `pass` (it only meant the run exited cleanly and read like a quality verdict); failed, errored, or timed-out columns show `Did not pass checks`, `Run error`, or `Timed out`, and each pair now opens with a prompt to read both outputs and vote.
- The Team Server enqueue API now rejects any request body field other than `expected_plan_digest` (including `overrides` and `config_overrides`) and any non-object JSON body with 400, instead of silently ignoring it; rejected field names are listed, values are never echoed.
- Runs under an OS sandbox (Seatbelt, Bubblewrap) or a remote sandbox (E2B, Modal) no longer always end as `not_comparable` with a misleading "fix same-start snapshot mismatches" action: a snapshot gate `warn` that carries only explanatory caveats now allows a normal decision and keeps the caveats. Start mismatches, a failed gate, or columns run under different isolation (for example only one column downgraded to `logical`) still make the run not comparable, the latter with its own recommended action.
- On macOS, stopping an agent or command whose process group only has exited-but-unreaped members left no longer fails with `PermissionError`; a denial is ignored only when a bounded process snapshot shows no live member of the group, and any other denial (or any denial on other platforms) still surfaces as failed cleanup.
- `micro-eval ui` no longer prints a Python traceback when the dev server fails (for example, port in use): it reports `UI server exited with status N` and exits 1. `micro-eval run --max-concurrency` now rejects values below 1 instead of writing them into the plan.
- A run plan no longer accepts the same task twice: listing one task file twice in `eval.yaml` (including `./` or case-only aliases), or two files declaring the same task id, is now refused at plan time by `validate`, `run`, and Team Server enqueue with `duplicate_task_id`, instead of silently doubling that task's cells (and its weight and agent cost). Use `repetitions` to run a task more than once.
- An enabled LLM judge that cannot run (missing secret, deepeval unavailable, unsupported provider, or a call error) no longer leaves no trace: each affected cell records a `skipped` `judge_rationale` evidence with a stable reason (secret names only, never values or error text), and the decision adds `judge_skipped` / `judge_coverage_mismatch` caveats; pass rates and verdicts are unchanged.
- The Team Server member name is now read the same way everywhere (the run enqueue button, the new workspace page, and the navigation bar): the first render matches the server HTML, and saving the name in one place updates the navigation bar in the same tab immediately.

### Security

- Subjects are validated at plan time before any cell runs: unknown root aliases, absolute or traversal paths, any symlink below the registered root (the root itself may be one, resolved once at registration), hard-linked or special files, entries the remote transfer would silently skip (`.git`, `.micro-eval`, `.scratch`, `.codex`, `.agents`), missing `SKILL.md`, invalid directory names, and entries over the transfer limits are refused with stable reason codes. Mounting never overwrites an existing path and never follows workspace symlinks; the mounted directory is excluded from the agent diff. Subject evidence and the subjects listing contain only aliases, relative paths, and digests — never file contents or host paths; `server.json` is the only place a registered root's absolute path is stored, and roots overlapping the Team Server data root are refused.
- When `git worktree remove` fails or git is unavailable, the cleanup fallback now deletes only inside `<project>/.micro-eval/workspaces` and refuses paths with `..`, any symlinked component, or a project root that was replaced after creation; previously it recursively deleted whatever path the workspace handle held. The stale `.git/worktrees/<name>` registration is pruned afterwards.

### Known Gaps

- The browser form's subject selector lists skill directories only. A `prompt` or `instructions` subject must be written in the Advanced YAML editor; once written, the form shows it and keeps it on save.
- The decision card names the subject dimension "subject (skill)" even when the compared subjects are prompts or instructions files.
- Cells are dispatched in plan order (all repetitions of the first column first) unless `guardrails.randomize_execution_order` is set, so a small budget can stop the run before the candidate column has any result.
- `SameStartSnapshot.harness_versions` and the `environments` key of `matrix:` are not implemented. Codex cost is recorded as unavailable, and custom columns have no self-reported cost.

## 0.5.1 - 2026-09-28

### Fixed

- Preserve managed-Python runtime aliases in the Linux Bubblewrap sandbox so virtual-environment interpreters can start with their installed packages.
- Make the annotated-tag admission regression independent of global Git identity configuration.
- Skip optional workflow dependency and cache setup when its test suite is absent from the public source tree.

## 0.5.0 - 2026-09-28

### Added

- Team Server now provides browser forms for configurations and tasks, agent presets, an Advanced YAML editor, and a setup checklist before enqueue. The same editing operations are available through `micro-eval config`.
- Added the `starter-tasks` template with five self-contained bug-fix tasks and protected test suites. Bundled templates are seeded individually, so an existing template library can receive new examples.
- Added a workspace job page with live queue progress, cancellation, and navigation to completed results.
- `micro-eval serve` prints its URL and, in an interactive terminal, opens the browser when the port is ready. Use `--no-open` or `MICRO_EVAL_NO_OPEN=1` to suppress opening.
- Added `scripts/count-core-lines.py`, a dependency-free source line counter with separate backend and Web UI totals, excluding tests and documentation.

### Changed

- Baseline/candidate comparisons now persist configuration roles and evaluation contracts, calculate task-level deltas, and link guarded verdicts to supporting evidence in JSON, text, HTML, and the Web UI.
- Published engineering guides now have an authoritative English version and a Chinese companion translation.
- Upgraded the Web UI from Next.js 16.2.6 to 16.3.4 (GH-15).

### Fixed

- Cancelling a running Team Server job stops further cell dispatch, lets in-flight cells finish, and preserves readable partial results with a `cancelled` status and guarded decision summary.
- Queue cards use structured worker progress and terminal states. Job pages refuse access through a different workspace.
- Preview and enqueue reject missing workspace sources, invalid Git repositories, and unresolved refs before queuing. Git refs must resolve to exactly one commit; unsafe inputs and non-commit objects receive stable, actionable diagnostics across CLI planning, Team Server admission, and workspace creation.
- New Team Server configurations include the machine hostname, FQDN, and bind address in their Host allowlist. Startup prints the effective list, and rejected requests explain how to configure it.
- Workspace create, update, and delete now honor a custom Team Server data root. Enqueue rejects unsupported `config_overrides` and documents successful asynchronous acceptance as HTTP 202.
- Configuration forms preserve custom expectation fields and `files` workspace paths. The Advanced editor enforces a 1 MiB limit on both client and server.

### Security

- Cell setup, single-turn agents, and command validators now execute through the selected workspace provider. OS policies apply to the actual commands; E2B and Modal use one remote sandbox per cell with bounded transfers, explicit termination, and no local fallback.
- Artifact collection uses private staging and exports only selected, sanitized files. Linked and oversized artifacts are refused. Text redaction covers declared secrets of any non-empty length; complete binary artifacts retain a warning because they cannot be text-redacted.
- Local timeout handling terminates the owned process group and escalates from SIGTERM to SIGKILL. Cleanup also handles cancellation, blocked stdin, and pipes held by descendants.
- Browser and CLI configuration edits reject unsafe paths, symlinks, hard-linked files, and known secrets in persisted configuration. Writes are locked and audited, with rollback on save or audit failure; Team Server browser edits refuse archived workspaces.
- Team Server admission checks the previewed plan and workspace-source fingerprints under the same locks used by editing and archive/delete. It enforces queue limits, refuses secret-bearing queued data and unsafe workspace paths, and sanitizes refusal details.
- New public release commits have only the preceding public `main` as their parent; `dev` supplies files without becoming an ancestor. Version 2 receipts bind the exact projected tree, policy, and public history. Publication rejects unexpected remote changes and uses an atomic non-force update for the verified SHA and any explicitly approved tag. Ordinary release commands do not rewrite existing history.

### Upgrade Notes

- The loader still accepts legacy `baseline` / `candidate` configuration files. Before using the basic browser forms, convert them to `configurations[]` in the Advanced YAML editor; the forms refuse the legacy layout.
- Older run files without `configuration_roles` and `evaluation_contract` remain readable. Decision recomputation uses only the saved run, not the current `eval.yaml`; a missing contract produces `comparison_contract_unavailable` and an `inconclusive` result. Run the evaluation again with explicit roles and a contract to obtain the new comparison output.
- `evaluation.decision_threshold` must be `null` or a rate delta greater than 0 and at most 1. Replace old zero, negative, or greater-than-one values before running; `null` remains valid but does not produce an automatic winner.
- Update strict JSON consumers to accept run status `cancelled`, nullable `decision.comparison`, and the new `configuration_roles` / `evaluation_contract` fields.

### Known Gaps

- Default `logical` workspaces do not enforce host-file or network isolation. An unavailable OS-policy provider may fall back to `logical` with a caveat; a selected provider's execution failure does not trigger an unsandboxed retry. OS policies do not make host-readable files confidential, and process-group cleanup cannot cover descendants that deliberately leave the group.
- OS and remote providers reject network `allowlist` mode; conversational evaluation currently requires `logical` isolation. Remote SDK contract tests do not prove cloud network or termination guarantees, and remote workspace observation remains unavailable.
- Starter-task test digests and read-only snapshots detect protected-file changes but do not isolate the tests from the submitted Python module in a separate process. Keep workspace diffs as audit evidence when evaluating adversarial agents.
- Team Server remains intended for trusted internal networks. Member attribution and Host checks do not provide authentication or a multi-tenant security boundary. Runtime configuration overrides are not supported.

## 0.4.6 - 2026-08-29

### Fixed

- Normal single-turn and conversational cells now share one finalization path: observe and persist the live workspace, validate it before cleanup, then commit the canonical cell/run result. `blank`, `files`, and `git_repo` workspaces no longer disappear before their final validator observation.
- Git workspaces persist bounded, redacted tracked and safe-untracked final diffs before cleanup; setup state, validator side effects, artifact ownership, evaluation persistence, and cleanup status now follow explicit Module seams.
- The `dev` → `main` release now uses a fail-closed public/private/generated path policy, constructs `main` from an empty candidate tree, builds allowlisted wheel/sdist artifacts from that public tree, and removes previously tracked local test cache files.
- Local projection writes a policy-bound verified receipt. Remote publication is a separate `publish --expected-sha <FULL_SHA>` action and rejects missing, stale, or unverified receipts before announcing `origin/main`.
- One-command release staging leaves local `main` unchanged until every candidate gate passes and can be retried safely. Optional annotated tags are version-bound to the verified SHA and pushed atomically with `main`; publication aborts if the public remote contains `dev`.

### Security

- Public releases fail closed on unclassified, conflicting, sensitive, or private-key-bearing paths; public Git remotes may receive only the verified `main` SHA and an explicitly approved annotated version tag, never private `dev`, `--all`, or `--mirror` output.

### Verification

- Added real Kernel/Adapter/Workspace/Store lifecycle E2E coverage and temporary Git/bare-origin release coverage for candidate failure, retry, exact receipts, private-path exclusion, public-`dev` rejection, and atomic tag publication.

## 0.4.5 - 2026-08-08

### Fixed

- Team Server worker now persists run owner and server provenance (`workspace_id`, template, job, and server name) in `run.json`; the quickstart smoke validates the recorded attribution and pass results.
- Command placeholders now resolve consistently across agent commands, workspace setup commands, and command expectations. `{python}` uses the active micro-eval interpreter without shell interpolation, while context-specific input/output placeholders remain scoped to the stages where those paths exist.
- Team Server worker timeouts and execution failures now persist a terminal failed canonical run with a redacted reason; crash recovery preserves failed state, respects custom run output directories, and rejects output-directory escapes.

### Verification

- CI example smoke coverage now separates deterministic examples, the Team Server walkthrough, and conversational configuration validation so ordinary CI does not require external LLM credentials.
- Added cross-language contract coverage for canonical run failure reasons and real worker-loop timeout regression coverage.

## 0.4.4 - 2026-07-12

### Added

- **conversational-eval example** — completed with `run.py`, registered in runner, all 5 conversational metrics (`conversation_completeness`, `turn_relevancy`, `knowledge_retention`, `role_adherence`, `goal_accuracy`), `helpdesk-conversation` task with structured `RubricSpec` + dimensions, README.
- **team-server-quickstart example** — end-to-end `micro-eval serve` walkthrough: template create → workspace create → HTTP API enqueue → queue monitoring → result inspection. Deterministic mock agent, local data root, atexit cleanup.
- **example field enrichment** — `eval.enriched.yaml` (multi-task-matrix) exercises `randomize_execution_order`, `skills_profile`, `parameters`, `denominator_policy: exclude_failed`, `inconclusive_policy: block`, `stop_on_cell_error`; `eval.blank.yaml` (agent-codefix-showdown) exercises `blank` workspace + `input_mode: file`; `--variant enriched` flag added to multi-task-matrix `run.py`.
- **examples/README.md** — expanded coverage matrix from 3 to 5 examples (27 → 43 capabilities tracked), added Config Variants section.
- **examples/run-example.py** — registered `conversational-eval` and `team-server-quickstart`; argparse choices derived from `ALL_EXAMPLES`.
- **Bilingual docs-site example indexes** — synchronized the English and Chinese example inventory, 5-column capability matrix, and config variant commands with the source examples.

### Fixed

- team-server-quickstart run.py: corrected health probe endpoint (`/api/server/status`), enqueue route (`/api/workspaces/{id}/runs/enqueue`), and `run.json` field names (`id` not `run_id`, `results` not `cells`).
- conversational-eval README: corrected misleading claim about DeepEval being "skipped" when missing (it actually errors at runtime).
- release preflight shell-injection gate: aligned with CI by excluding the contract test that names forbidden APIs and limiting the UI scan to trusted source under `ui/src`.

## 0.4.3 - 2026-07-08

### Security

Resolving the 2026-07-07 security audit.

- **H1 — `template_id` path traversal (HIGH)**: `POST /api/workspaces` accepted an unvalidated `template_id` (`z.string().min(1).max(64)`, no charset limit) that flowed as `--template <id>` into `templates_dir / template_id` with only an `exists()` check. Under pathlib, `template_id="/etc"` replaces the base path entirely and `"../.."` traverses up, so any server-readable directory could be copied into a member workspace — an arbitrary file read chain running as the server process user. Fixed at the authoritative Python boundary: new `resolve_template_dir()` in `server/template.py` enforces a charset allowlist (`[A-Za-z0-9._-]{1,64}`, pure-dot names rejected, `\Z`-anchored against trailing-newline bypass) plus a `resolve()` + prefix check mirroring `WorkspaceManager.resolve_path`; `WorkspaceManager.create` and `TemplateRegistry.get/create/update/delete` all route through it (covers both the CLI and UI entry points). UI defense-in-depth: shared `TEMPLATE_ID_RE` in `server-validation.ts` (tightened `safeTemplateId` to also reject `.`/`..`) is now enforced on the `POST /api/workspaces` zod schema. Adds 40 pytest + 25 vitest regression assertions.
- **L9 — short secret over-redact (LOW)**: secrets < 4 chars skipped with warning to prevent "a" replacing all "a" in output. **L10 — overrides whitelist (LOW)**: narrowed `ALLOWED_OVERRIDES` to `{max_concurrency}` only. **I1 — error path leaks (INFO)**: `sanitizeErrorDetail()` strips absolute paths + truncates; applied to all error responses; status route removed `data_root`. **I2 — string interpolation (INFO)**: replaced JSON.stringify in Python code with env var passing via `queryQueue(..., extraEnv)`. **I3 — LLM judge injection (INFO)**: documentation-only acknowledging limitation. **I4 — Modal env copy (INFO)**: replaced `os.environ.copy()` with allowlist. **I5 — run_store arbitrary JSON (INFO)**: narrowed to only parse `run-id/run.json`.
- **L8 — worker workspace resolver lacks ID validation (LOW)**: worker used bare `exists()` for workspace resolution and raw `path.join` for execution path, bypassing regex/resolve/prefix checks. Replaced with `WorkspaceManager.resolve_path`; invalid ws_id now fails the job immediately.
- **L7 — template hardlink + silent symlink (LOW)**: top-level symlink exclusion in workspace.py was silent (no log); hardlink (`st_nlink>1`) files were copied without detection. Fixed: warning logs for both; hardlink files skipped in top-level copy, `_copy_template_source`, and `_template_ignore` callback.
- **L5 — bridge stderr unlimited read + pipe stall (LOW)**: SubprocessBridge `stop()` did `stderr.read()` with no cap (adapter uses 10MB); session-long pipe never consumed → agent writes fill OS buffer → turn timeouts. Fixed: background `_drain_stderr()` task consumes stderr into capped buffer during session; `stop()` awaits the drain task.
- **L3 — kernel error stderr not redacted (LOW)**: except branch used empty `Redactor({})`, now uses `Redactor.from_env()`. **L4 — worker exception not redacted (LOW)**: `error=str(exc)` written to queue.db now passes through `Redactor.from_env()`. **L6 — conversation.json user turns not redacted (LOW)**: all conversation_log entries now redacted before persistence.
- **L2 — runId regex allows pure-dot traversal (LOW)**: `RUN_ID_RE = /^[A-Za-z0-9_.:-]+$/` accepted `..` which could traverse one directory level via `path.join`. Added `(?!\.+$)` negative lookahead to all 11 instances (6 `RUN_ID_RE`, 2 `safeRunId`, 1 `safeId`, 1 inline, 1 exported `SAFE_SEGMENT_RE`).
- **L1 — eval.yaml symlink write-through (LOW~MEDIUM)**: config PUT/GET followed eval.yaml symlinks planted by an agent in Level 0 (no sandbox), enabling arbitrary file read/write as the server user. Fixed: shared `readEvalYaml`/`writeEvalYaml` helpers with lstat+realpath+prefix check; write uses temp file (`crypto.randomUUID()` + `wx` flag) + `renameSync` to prevent TOCTOU races and symlink write-through. Config page also uses safe reader.
- **M7 — audit report leak to main channel (MEDIUM)**: the internal security-audit directory (containing vulnerability file:line details) was tracked on dev but not in the release script's `DEV_ONLY_PATTERNS`, so it could leak to the public main branch on release. Code fix already in place (commit `cffe16a`): that directory added to `DEV_ONLY_PATTERNS` + `MAIN_GITIGNORE_EXTRAS`; `CLAUDE.md` pattern widened to `*CLAUDE.md`; local main `git rm --cached` two leaked files. Remaining: push main (awaiting next formal release).
- **M6 — worker.pid identity + race fix (MEDIUM)**: `_write_pid` had 3 bugs: (a) `os.kill(pid,0)` only checks PID existence, not identity — PID reuse causes false "already running"; (b) `except OSError: pass` lets EPERM (process belongs to another user) silently fall through; (c) no atomicity between exists() check and write. Rewrote with `fcntl.flock` exclusive advisory lock serializing the entire check→unlink→O_EXCL-create sequence; PermissionError from kill or file read → treated as "occupied" (fail-closed); PID file includes boot timestamp for future identity verification. 11 test cases.
- **M5 — BridgeError swallowed, dead agent scored (MEDIUM)**: when the agent process died mid-conversation, model_callback caught `BridgeError` and substituted placeholder text, letting the simulator continue with a dead agent. The resulting fake "conversation" was then scored normally — if exit_code was 0, the cell was judged "passed". Violated Decision Safety ("untrusted evidence must not produce strong conclusions"). Fixed: `bridge_failed` flag in model_callback → force `adapter_result.status = CellStatus.error`; kernel now skips `score_conversation` for error cells AND sets `CellResult.pass_fail = None, score = None` to prevent aggregation from treating error cells as passes.
- **M4 — bridge subprocess leak window (MEDIUM)**: `bridge.start()` to `try:` had 22 lines (conversation_log init, model_callback, ConversationalGolden construction) outside try/finally. If any threw, `bridge.stop()` was skipped → agent subprocess leak. Fixed by moving `try:` immediately after `bridge.start()`.
- **M3 — local evaluate route exposed in serve mode (MEDIUM)**: the local `/api/runs/{id}/cells/{cellId}/evaluate` POST had no `isServerMode()` gate and no `validateWriteRequest`, so in serve mode any page could tamper with evaluation results without CSRF protection or member attribution. Fixed by adding `isServerMode() → 404` gate on the local evaluate route, routing workspace pages through the workspace-scoped evaluate route (which has full CSRF + member validation), making AnnotationPanel workspace-aware (passes `workspaceId`, sends `X-Micro-Eval-Member`), and server-side overriding `evaluator` with the authenticated member.
- **M2 — Content-Type enforcement (MEDIUM)**: `validateWriteRequest` accepted requests with no `Content-Type` header (the check was `contentType && !...includes(...)` — falsy when null). An attacker could send a simple request with no Content-Type to bypass CSRF layer 1. Fixed by extracting the media type essence (`split(";")[0].trim().toLowerCase()`) and rejecting anything other than exact `application/json`. Also fixed ConfigEditor which was sending `Content-Type: application/yaml` (raw body) instead of `application/json` (JSON body) and missing the `X-Micro-Eval-Member` header. Adds 8 vitest cases for validateWriteRequest.
- **M1 — Host header allowlist / DNS rebinding (MEDIUM)**: the Team Server had no Host-header validation, leaving CSRF-protection layer 4 (anti DNS-rebinding) unimplemented — after a rebind, an external page becomes same-origin and can forge `X-Micro-Eval-Member`, defeating layers 1/2. Added `ui/src/proxy.ts` (Next.js 16 renamed the `middleware` file convention to `proxy`) which, in `serve` mode only, rejects any request whose `Host` header is not in the allowlist (loopback defaults for the bound port + `allowed_hosts` from `server.json`) with a 400; local `micro-eval ui` mode is out of scope and passes through. `serve.py` injects `MICRO_EVAL_BIND_PORT` / `MICRO_EVAL_ALLOWED_HOSTS` and prints a hint that LAN access requires configuring `allowed_hosts` (secure-by-default: only loopback is allowed until an admin declares hostnames). Adds 15 vitest cases (incl. the spec §14.6 rejects-unknown / dns-rebinding acceptance scenarios).

## 0.4.2 - 2026-07-02

### Fixed

- **Team Server member journey** — 15 issues resolved to enable a new team member to complete the full evaluation journey in a browser within 10 minutes, without CLI or external help.
  - **A1**: Server-mode home page redirects to `/workspaces`; persistent global navigation (Workspaces / Queue / Templates) in header.
  - **A2/A3**: Server-mode pages (`/workspaces`, `/queue`, `/templates`, `/templates/[id]`) use `force-dynamic` rendering; `micro-eval serve` injects server env vars during `npm run build`.
  - **A4**: Workspace creation form sends `X-Micro-Eval-Member` header alongside `owner` body field; member name is required with clear prompt; error messages humanized.
  - **A5**: `RunEnqueueButton` wired into workspace detail page (replacing `onClick={undefined}` placeholder); component self-reads identity from shared util.
  - **A6**: Artifact links in `CellDetail` scoped to workspace routes (`/workspace/{id}/run/{runId}/artifact/...`); new workspace-scoped artifact page.
  - **B7**: `micro-eval serve` warns on stderr when `.next` build is older than `ui/src/` sources.
  - **B8**: `serve` signal handler terminates child processes (Next.js + worker) with SIGTERM→SIGKILL escalation; worker takes over stale `worker.pid` files.
  - **B9/F4**: Template packaging excludes `.micro-eval/`, `.git/`, `node_modules/`, `__pycache__/`, `.next/`, `.DS_Store`; symlinks skipped with warning (closes security audit F4).
  - **B10**: Workspace creation rolls back partial directory on failure; CLI prints readable error instead of traceback.
  - **C12**: Decision `recommended_action` uses plain language instead of internal codename "P0-b"; decision card fields have tooltips.
  - **C13**: Per-cell failure explanation line: timeout / process error with exit code / validation failure.
- Shared `member-identity.ts` util is the single source for browser-side member identity (`localStorage`); all consumers use it instead of scattered `localStorage` calls.

### Added

- **Enqueue confirmation card** (C14): clicking "Enqueue Run" first fetches a plan summary (task × config × rep counts + agent commands) and shows a preview card; the run is only enqueued on explicit confirmation.
- **Seed demo template** (C14): on first `micro-eval serve` start with an empty template registry, a `demo-codefix` template is auto-seeded from deterministic mock agents (zero API cost).
- **Member identity widget** (C11): persistent identity display/editor in the server navigation bar.
- New API route: `GET /api/workspaces/[id]/plan-summary` — read-only plan preview.
- New workspace-scoped artifact page: `/workspace/[id]/run/[runId]/artifact/[artifactId]`.
- 24 new vitest tests (member-identity, RunEnqueueButton, CellDetail, MemberIdentity); 7 new pytest tests (stale PID, template excludes/symlinks, workspace rollback).

### Changed

- Version bump to 0.4.2 (Python `__init__.py`, UI `package.json`, VERSION).
- Team server documentation (`site/guide/team-server.md`, `site/zh/guide/team-server.md`) corrected: `template create` syntax fixed, new features documented.

### Security

- Template packaging symlink protection (audit F4): symlinks at any nesting depth are skipped, not followed.
- Shell interpolation zero-match: `grep -RInE 'create_subprocess_shell|shell=True' src tests ui examples` — clean.
- All new subprocess calls use argv-only execution.
- Workspace creation rollback removes only the freshly created directory path (not user-controlled).

## 0.4.1 - 2026-06-20

### Added

- **Conversational Evaluation** — DeepEval ConversationSimulator integration for multi-turn agent evaluation.
  - `SubprocessBridge` (`engine/agent_bridge.py`): keeps subprocess agents alive during multi-turn conversations via JSONL on stdin/stdout. Supports turn timeout, graceful shutdown (SIGTERM→SIGKILL escalation), and error recovery.
  - `simulate_conversation()` / `score_conversation()` (`evaluation/conversational_judge.py`): two-phase evaluation — drive conversation first, then score with DeepEval metrics. Split enables Invariant #6 (deterministic validation between simulation and scoring).
  - 5 built-in conversational metrics: `conversation_completeness`, `turn_relevancy`, `knowledge_retention`, `role_adherence`, `goal_accuracy`. Custom rubric via `ConversationalGEval`.
  - Kernel integration: `_execute_cell_conversational()` branch in `ExecutionKernel` when `provider: deepeval_conversational` + task has `scenario` field.
- `TaskSpec` extended with optional conversational fields: `scenario`, `expected_outcome`, `user_description` (maps 1:1 to DeepEval `ConversationalGolden`).
- `JudgeConfig` extended with `provider: "deepeval_conversational"`, `max_turns`, `turn_timeout_s`, `simulator_model`, `conversational_metrics`.
- `CellResult` extended with `conversation_turns` and `conversation_ref` (backward compatible).
- Zod schema (`ui/src/lib/schema.ts`) synced with new CellResult fields.
- New example: `examples/conversational-eval/` with echo agent and conversational eval.yaml.
- 30 new tests: `test_agent_bridge.py` (8), `test_conversational_judge.py` (8), `test_conversational_kernel.py` (4), `test_canonical_models.py` (7 new assertions), contract test updated.

### Changed

- `AgentAdapter` exposes `build_env` as public alias for `_build_env`.
- Contract test `SANCTIONED_SPAWNERS` updated to include `agent_bridge.py`.
- Golden fixtures regenerated for new CellResult fields.

## 0.4.0 - 2026-06-19

### Added

- **Team Server** (`micro-eval serve`): multi-member shared server for trusted intranet teams (1–20 people).
  - **Workspace isolation**: each member creates isolated workspaces with independent `eval.yaml`, `.micro-eval/runs/`, and git worktree areas. Workspace IDs are format-validated and path-traversal-protected.
  - **Serial run queue**: SQLite-backed job queue (`queue.db`) with WAL mode. Runs execute one at a time via a dedicated Python worker process. Supports enqueue, cancel (queued: immediate; running: stop-after-run), progress reporting, and crash recovery.
  - **Template library**: read-only template registry managed via CLI (`micro-eval template create/update/list/delete`). Members create workspaces from templates, then freely modify their copy.
  - **Member attribution**: `X-Micro-Eval-Member` header tracks workspace ownership, run authorship, and cancellation. No authentication (trusted intranet assumption).
  - **CSRF protection** (4-layer): Content-Type enforcement, custom header requirement, no CORS headers, Host header allowlist.
- New CLI commands: `serve`, `worker`, `workspace create/list/delete`, `template create/update/list/delete`, `build-plan`, `queue status/cancel`.
- `RunRecord` extended with optional `owner` and `server_context` fields (backward compatible).
- `ExecutionKernel` accepts optional `on_cell_complete` callback for progress reporting.
- Server-mode UI: workspace dashboard, workspace detail/config pages, queue dashboard, template browser, workspace-scoped run/review/artifact pages.
- 19 new API routes under `/api/workspaces/`, `/api/queue/`, `/api/jobs/`, `/api/templates/`, `/api/server/`.
- 35 new Python tests (workspace, template, queue, worker crash recovery, security negative tests).
- Security appendix added to `docs/engineering/security-service-guidelines.md`.

### Changed

- `micro-eval --help` now shows all server management commands alongside existing evaluation commands.
- Golden test fixtures regenerated for new RunRecord fields.

## 0.3.5 - 2026-06-15

### Changed

- **Documentation site restructure**: reorganized user-facing documentation from module-flat layout to journey-based architecture.
  - New **Design System** page (`site/guide/design-system.md`) extracts the product's conceptual framework: decision loop, three design tensions (evidence-first, same-start, honest boundaries), and seven core objects (Task, Configuration, Run, Cell, Evidence, Evaluation, Decision).
  - Sidebar reorganized from two groups (Introduction + Core Guide) to four groups (Get Started / Using micro-eval / Advanced / Reference) in both English and Chinese.
  - `core-concepts.md` decomposed: core objects moved to Design System page, secondary concepts (AgentSpec, WorkspaceSpec, Expectation) moved to their respective topic pages. Old page retained as redirect with anchor stubs for external link compatibility.
  - Implementation details removed from guide pages: asyncio/semaphore internals from execution, Seatbelt/Bubblewrap code paths from workspace isolation, SQLite index structure from trend analysis, Python/TS code snippets from security model.
  - Each usage page now opens with a design-system context anchor linking back to the relevant principle.
  - Field names normalized across guide pages to match reference schema (ground truth).
  - Full bilingual (EN/ZH) treatment for all changes.

## 0.3.4 - 2026-06-15

### Changed

- The UI evaluate endpoint now delegates to Python `build_decision` via subprocess instead of maintaining a separate TypeScript reimplementation (#1). The `micro-eval apply-evaluation` CLI command accepts a JSON payload on stdin, constructs the human evaluation via `build_human_evaluation`, appends it through `RunStore.append_evaluation`, and returns the recomputed decision on stdout. This makes Python the single source of truth for the decision algorithm.

### Removed

- Delete `ui/src/lib/evaluation.ts` (226 lines): `recomputeDecision`, `appendEvaluationToRun`, `buildHumanEvaluation`, `appendEvaluationFile`, and all helper functions (`aggregateCost`, `passAtK`, `passHatK`, `combination`, `dedupe`, `median`, `redactSecrets`, `safePathSegment`). The decision algorithm, evaluation construction, and file persistence are now handled exclusively by the Python engine.
- Delete `ui/src/lib/__tests__/decision-equivalence.test.ts` and `ui/src/lib/__tests__/evaluation.test.ts` — the cross-language equivalence contract is no longer needed since only one implementation exists. The Python golden test (`test_golden.py::test_decision_equivalence_golden_matches_python_algorithm`) continues to guard `build_decision` against regression.

### Added

- New CLI command `micro-eval apply-evaluation --run-id <id> --cell-id <id>` that reads evaluation input from stdin JSON and outputs `{evaluation, evidence, decision}` to stdout. Supports `MICRO_EVAL_UV_PATH` environment variable for custom `uv` binary path.

## 0.3.3 - 2026-06-15

### Added

- **Project documentation website** built with VitePress, deployed to GitHub Pages at `https://xiaozhenliu.github.io/micro-eval/`.
  - 10 English guide pages covering introduction, getting started, core concepts, configuration, tasks, execution, evaluation, decision/caveats, workspace isolation, trend analysis, and security model.
  - 6 English reference pages: CLI commands, eval.yaml schema, task.yaml schema, data model, API routes, and Web UI.
  - 4 English example pages: overview with capability coverage matrix, agent codefix showdown, multi-task matrix, and git workspace isolation.
  - Complete Simplified Chinese translation (21 pages) with native i18n routing (`/zh/` prefix).
  - Custom theme with brand colors (#6f42c1 purple), dark mode support, and Mermaid diagram rendering.
  - GitHub Actions workflow for automatic deployment on push to `main` (path-scoped to `site/**`).
  - Built-in local search via VitePress MiniSearch.
- Documentation site link added to both README.md and README.zh-CN.md.

### Fixed

- **Python 3.12 CI deadlock**: the `test_cancelled_error_propagates_not_isolated` test hung indefinitely on Python 3.12 due to `asyncio.run()` cleanup behavior change — 3.12's `_cancel_all_tasks()` gathers orphaned subprocess tasks stuck in `selector.select()` (a C-level blocking call immune to `task.cancel()`), causing an infinite deadlock. Fixed by using a dedicated event loop with `loop.close()` which tears down the selector without waiting.
- **CI shell-injection grep gate**: the grep gate falsely matched `create_subprocess_shell` string literals inside `test_execution_contract.py` (the test that asserts production code does NOT contain those patterns). Fixed with `--exclude='test_execution_contract.py'`.

### Changed

- Version bump to 0.3.3 (Python `__init__.py`, UI `package.json`, VERSION, READMEs).
- Add `pytest-timeout>=2.0` to dev dependencies and `--timeout=60` / `timeout-minutes: 10` to CI as defense-in-depth against future test hangs.

## 0.3.2 - 2026-06-15

### Added

- **Test coverage expansion**: overall line coverage rises from ~78% (224 tests) to 91% (455 tests), closing gaps across CLI, engine, evaluation, store, and trace layers.
  - New test files targeting previously uncovered paths in `cli/init.py`, `cli/list.py`, `cli/run.py`, `cli/validate.py`, `cli/report.py`, `engine/adapter.py`, `engine/kernel.py`, `engine/providers/git_worktree.py`, `engine/providers/remote.py`, `evaluation/llm_judge.py`, `store/artifact_store.py`, `store/run_store.py`, `store/sqlite_store.py`, `trace/langfuse_provider.py`, `decision/trend.py`, and model validators.
  - Key coverage improvements: `cli/init.py` 0%→100%, `cli/list.py` 0%→97%, `cli/main.py` 0%→58%, `engine/providers/os_policy.py` →100%, `decision/trend.py` 71%→100%, `models/configuration.py` 85%→100%, `models/run.py` →100%, `engine/workspace.py` →99%.

### Changed

- Version bump to 0.3.2 (Python `__init__.py`, UI `package.json`).

## 0.3.1 - 2026-06-15

### Added

- **Example coverage expansion**: two new examples demonstrate the remaining ~50% of project capabilities.
  - `examples/multi-task-matrix/` — 2 configs × 3 tasks × 2 reps (12 cells) exercising all four expectation types (`exit_code`, `contains`, `file_exists`, `command`), workspace `setup` commands, and a deliberately partial-failing candidate that produces an `inconclusive` decision.
  - `examples/git-workspace-isolation/` — `git_repo` workspace with per-cell git worktree isolation, OS policy sandbox configuration (Seatbelt/Bubblewrap), fixture digest + toolchain fingerprint in `SameStartSnapshot`, and two-run trend analysis with a drift breakpoint.
- `examples/run-example.py` now supports `--example <name>` to run individual examples or `--example all` to run all sequentially; `--skip-run` and `--max-concurrency` are forwarded to delegated examples.
- `examples/README.md` adds a capability coverage matrix across all three examples and an "Advanced: Optional External Integrations" section with YAML snippets for LLM Judge, Langfuse, secrets channel, and E2B/Modal remote VM.
- Overall example capability coverage rises from ~50% to ~85%.

### Changed

- Version bump to 0.3.1 (Python, UI, VERSION file, READMEs).

## 0.3.0 - 2026-06-14

### Added

- **P3-a: WorkspaceProvider abstraction** — introduce `WorkspaceProvider` Protocol, `ProviderRegistry`, and `IsolationLevel`/`TrustLevel`/`NetworkPolicy` enums (spec §3.4.4). Refactor the existing worktree logic into `GitWorktreeProvider` (Level 0, logical isolation). `WorkspaceManager` becomes a registry facade; all existing behavior is preserved (zero behavior change).
- **P3-b: OS policy sandbox** — add `SeatbeltProvider` (macOS `sandbox-exec`) and `BubblewrapProvider` (Linux `bwrap`) for Level 1 semi-trusted isolation. Filesystem writes restricted to workspace directory; network policy configurable (full/allowlist/none). Platform unavailability degrades gracefully to Level 0 with a caveat; higher levels (container/vm) never degrade locally.
- **P3-c: Remote providers** — add `E2BProvider` (VM, Level 4 adversarial) and `ModalProvider` (container, Level 3 untrusted) for remote sandbox execution. Credentials required via `MICRO_EVAL_SECRET_*` env vars; missing credentials → fail hard with clear error (no silent local degradation). Artifact/stdout/stderr handling follows existing redaction and cap boundaries.
- **P3-d: Complex workspace types** — add `FixtureSource` (per-source sha256 digest) and `ToolchainSpec` (runtime/lockfile declaration) to `WorkspaceSpec`. Fixture digests and toolchain fingerprint flow into `SameStartSnapshot` as comparability dimensions; mismatches produce caveats through the existing P0-b gate.
- **P3-e: Trend analysis + SQLite** — add `SqliteStore` as a derived index over JSON run data (JSON remains source of truth). `run_store.finalize_run` auto-indexes to SQLite; existing JSON runs importable via `import_json_runs`. Add `compute_trend`/`compute_all_trends` with drift-aware breakpoints (reusing #2 configuration drift logic). Add Next.js `/api/trends` route backed by `better-sqlite3`.
- New fields on `SameStartSnapshot`: `sandbox_policy`, `network_policy`, `toolchain_fingerprint`, `fixture_digests` — all with backward-compatible defaults.
- 52 new tests: provider protocol (16), OS policy provider (15), remote provider (14), SQLite/trends (7).
- Zod schema and contract golden fixtures updated for all new fields.

### Security

- `exec_command` enforces argv-only execution across all providers (negative tests for empty argv and empty-string elements).
- Remote providers use `MICRO_EVAL_SECRET_*` naming convention for automatic redaction compatibility.
- Seatbelt profile verified: workspace-external writes are denied (negative test on macOS).
- Container/VM isolation levels fail hard when no provider is available — untrusted code never silently falls back to local execution.
- Shell interpolation zero-match gate: `grep -RInE 'create_subprocess_shell|shell=True' src tests ui examples` — clean.

### Changed

- `WorkspaceManager` now uses provider registry internally; public API unchanged.
- `build_same_start_snapshot` collects isolation levels, network policies, fixture digests, and toolchain fingerprints as comparability dimensions; mixed isolation/network in a single run produces a caveat.
- `kernel._execute_cell` flows workspace-level caveats (e.g., os_policy degradation) into the snapshot gate result.

## 0.2.10 - 2026-06-14

### Added

- Record per-run execution order: `RunRecord.execution_order` always captures the order cells were dispatched (order-effect provenance), and an opt-in `Guardrails.randomize_execution_order` shuffles the dispatch order with a recorded `execution_seed` so a randomized run stays reproducible. Default off keeps deterministic plan order. (P3, from the 2026-05-31 engineering review.)

## 0.2.9 - 2026-06-14

### Changed

- Default `max_concurrency` is now 4 (was 2) to match the spec; `Guardrails`, the `micro-eval init` template, and the run fallback all align (#9).
- The default artifact size cap is now a distinct 50MB (output cap stays 10MB), in both `Guardrails` and `ArtifactStore`, so large artifacts are not capped at the smaller output limit (#9).

### Added

- Persist the per-cell truncation flags (`stdout_truncated`/`stderr_truncated`/`output_truncated`) on `CellResult` (Python + zod) so a truncated output is no longer silently dropped before the report/UI (#9).

### Notes

- Remaining #9 items are deliberate keeps: trace_id stays `trace_id == cell_id` because cost aggregation matches on it (the spec format would break matching — spec to be updated, not code); the error-classification rename and redactor-naming/spec-field alignment are cosmetic/spec-only and deferred.

## 0.2.8 - 2026-06-14

### Removed

- Retire the unreachable legacy execution/scoring stack (#3, #4): `engine/runner.py` (the v0.1 `AgentRunner`), `engine/scorer.py` (`Scorer`), `models/schema.py` (legacy `AgentConfig`/`Run`/`Task`/…), the `legacy_agent_config` converter, and the `ProjectConfigV2.baseline`/`candidate`/`parallel` legacy view properties. These were reachable only from tests; agent execution runs through `AgentAdapter`/`ExecutionKernel` and decisions through `build_decision`.

### Changed

- The report CLI reads legacy run.json directly through `RunRecord` (which absorbs the v0.1.x shape) instead of a separate legacy `Run` model (#4), removing the last production dependency on `models/schema.py`. The execution contract test now asserts `AgentAdapter` is the *only* async agent spawner in the engine.

## 0.2.7 - 2026-06-14

### Added

- Emit a cross-run comparability caveat when a configuration id is reused but its content changed since the most recent prior run with that id (#2). The decision now warns that the same matrix "column" no longer means the same thing instead of comparing silently. Detection lives in the kernel (which has run-history access) and is surfaced through the same-start snapshot caveats.
- Add rendering contract tests for the report CLI (text + HTML branches), covering the pass@k column, caveat rendering, and HTML autoescaping; `cli/report.py` line coverage rises from 32% to 69%.

## 0.2.6 - 2026-06-14

### Changed

- The deterministic validator now records `rubric_hash` on its `EvaluationResult`, like the LLM judge already did (#8). Both evaluator paths share a single `rubric_digest` helper, so a given rubric yields one identical hash regardless of which evaluator recorded the result, keeping evaluation provenance comparable across evaluator types.

### Added

- Add execution-layer contract tests (#5): the run kernel must delegate agent process spawning to `AgentAdapter` (no direct subprocess spawning), and a timed-out agent must escalate SIGTERM → SIGKILL only after the grace window. These cover the two remaining #5 contracts; the shell-injection gate already runs in CI.

## 0.2.5 - 2026-06-14

### Fixed

- Unify binary-content detection across the adapter and the artifact store (#12). The artifact store previously inspected only the first 1024 bytes, so a binary file whose first NUL byte appeared later was mislabelled `text/plain` and marked `redacted=true`. Both call sites now use a shared `looks_binary` helper that scans the whole buffer, matching the adapter.

### Changed

- The zod `EvaluationResult` schema now enforces, like the Python model, that a `pass_fail` verdict must carry at least one `evidence_refs` entry (#6). Previously the UI silently accepted an evidence-less pass/fail evaluation that the Python side rejects.

## 0.2.4 - 2026-06-14

### Fixed

- `recomputeDecision` (UI) now aggregates per-configuration trace cost from `run.traces` instead of hard-coding `total_cost` to `unavailable` (#1). Previously, appending a human evaluation recomputed the decision and silently wiped any cost that the Python `build_decision` had produced.

### Added

- Add a cross-language decision-algorithm equivalence contract (#1): `scripts/generate-golden.py` pins a canonical input run together with the decision the Python `build_decision` produces for it (`tests/contract/golden/decision-equivalence.json`). A pytest check asserts the fixture stays in sync with `build_decision`, and a vitest check feeds the same input to `recomputeDecision` and asserts an identical (time-stripped, tolerance-compared) decision — so algorithmic drift between the Python and UI implementations now fails CI, not just schema-shape drift.

## 0.2.3 - 2026-06-14

### Fixed

- Validate `file_exists` and `command` expectations against the agent's actual workspace directory instead of the artifact output directory (#13). Expectations may still opt into the artifact directory with the `{output_dir}` placeholder.
- Isolate per-cell failures in the run kernel: a cell that raises an unexpected exception now degrades to an isolated failure result (with redacted stderr) instead of aborting the whole run (#14). `CancelledError` still propagates so cancellation is not swallowed.

### Security

- Constrain `git_repo` and `files` workspace source paths to the project root, consistent with the existing RunStore/ArtifactStore containment guards (#10). A new shared `_assert_within_root` guard covers all three workspace entry points (`_resolve_source_path`, `_copy_files`, `build_same_start_snapshot`); out-of-root sources are rejected during preparation and recorded as a task-tagged caveat during same-start snapshotting.

## 0.2.2 - 2026-06-12

### Added

- Add a GitHub Actions CI pipeline (no secrets, read-only token): pytest with a 75% coverage gate on Python 3.11/3.12, compileall plus a shell-injection grep gate, golden fixture sync check, UI lint/vitest/build, and the example smoke run.
- Add a contract golden mechanism: `scripts/generate-golden.py` deterministically generates all cross-language contract fixtures under `tests/contract/golden/` from Pydantic models; pytest validates round-trip/idempotency/no-secrets and vitest consumes the same files with strict stripped-field detection, so Pydantic↔zod drift in either direction fails CI.

### Changed

- Hand-maintained UI contract fixtures and `tests/fixtures/legacy/` are replaced by generated golden files (the P0 canonical fixture stays at its original path for release preflight compatibility).

## 0.2.1 - 2026-06-12

### Added

- Update the examples to surface Phase 2: the deterministic mock path now runs 3 repetitions with process trace capture (real pass@k/pass^k in reports and decision.json), example configs document optional `trace:`/`judge:` blocks, and the READMEs explain the Phase 2 review surfaces.

- Add cross-language API route contract tests: Python-generated Phase 2 fixtures (run + decision) consumed by both pytest (Pydantic) and vitest (zod), guarding the `.micro-eval/` JSON boundary.
- Add a Phase 2 golden-path e2e covering trace + mock judge + decision.json + report cost source in one flow, including the judge-cannot-override-deterministic-failure contract.
- Add a frozen v0.1.x legacy run fixture with compatibility tests on both the Python store/CLI side and the UI zod schema side.
- Add CLI failure-path e2e tests asserting non-zero exit codes and error messages for invalid config, unknown run id, and malformed YAML.
- Add Decision Surface honesty assertions: `not_comparable` runs render no winner marker; `low_sample` caveats are visible.
- Add unit tests closing coverage gaps in the Langfuse provider (degradation, cost ladder, redaction), deterministic validator (path-escape, command, redaction branches), and run store boundaries (root escape, legacy fallback).

## 0.2.0 - 2026-06-12

### Added

- Add Phase 2 aggregation with per-configuration `ConfigurationStats`, pass@k, pass^k, latency summaries, low-sample caveats, and `CostMetric` source metadata.
- Persist guarded decisions as sibling `.micro-eval/runs/{run_id}/decision.json` while preserving legacy embedded-decision read compatibility.
- Add optional trace capture through `TraceProvider`, a process fallback provider, optional Langfuse adapter, manifest `TraceRef` records, and per-cell trace references.
- Add a Phase 2 review UI at `/run/[id]/review` with cost, trace, matrix heatmap, and per-cell evidence panels.
- Add an optional default-off LLM judge path with DeepEval adapter plumbing, `EvaluationResult.evaluator_meta`, `rubric_hash`, and supplemental judge evidence.
- Add development decision notes and logs for aggregation, trace collection, review UI, and LLM judge design.

### Changed

- Bump Python package, runtime schema fixture, and local UI package versions from `0.1.3` to `0.2.0`.
- Extend canonical config with default-off `trace` and `judge` sections; credentials remain environment-only via `MICRO_EVAL_SECRET_*` declarations.
- Update README, Chinese README, development guide, PRD, and example config to describe the current Phase 2 codebase.
- Decision and report surfaces now display cost source / unavailable-cost state instead of implying cost data always exists.
- Optional Langfuse and DeepEval integrations are loaded through optional extras/importlib and are not required for local MVP runs.

### Fixed

- Keep deterministic validator pass/fail authoritative when supplemental judge evaluations disagree.
- Degrade optional trace provider failures through fallback warnings instead of failing a run.
- Preserve old run compatibility by reading `decision.json` first and falling back to legacy embedded `run.json.decision`.
- Keep trace/judge output within existing redaction, manifest, artifact, and workspace boundaries.

### Verification

- `uv run python -m compileall src/micro_eval tests`
- `uv run pytest -q` — latest implementation gate: 89 passed
- `cd ui && npm run lint && npm run build`
- `uv run python examples/run-example.py`
- `git diff --check`
- Security greps for `create_subprocess_shell` and `shell=True` across `src`, `tests`, `ui`, and `examples`
- Optional SDK boundary grep for direct `import deepeval` / `import langfuse` in trusted implementation paths

### Known Gaps

- Langfuse cost extraction remains best-effort and depends on the optional SDK/runtime payload shape.
- Token-count × price-table cost estimation and calibrated larger-sample statistics are not implemented in 0.2.0.
- ATIF import/export and hosted collaboration remain out of scope for this local-first release.
- The UI still uses lint/build validation; no Vitest suite is configured yet.

## 0.1.3 - 2026-06-03

### Added

- Promote the MVP to the canonical `tasks × configurations × repetitions` execution model with `RunPlan`, `RunCell`, canonical Pydantic contracts, and matching TypeScript/zod contracts.
- Add `micro-eval init`, `validate`, `run`, `list`, `report`, and `ui` as the local Golden Path for creating a project, validating configuration, running a matrix, reviewing evidence, and opening the local UI.
- Add canonical run storage at `.micro-eval/runs/{run_id}/` with `run.json`, `manifest.json`, per-cell `result.json`, text artifacts, and append-only `evaluation.json` records.
- Add `SameStartSnapshot`, `CellSnapshot`, `SnapshotGateResult`, and `ReplayCanonical` so every decision can be traced back to comparable starting conditions.
- Add managed workspaces for `blank`, `files`, and `git_repo` tasks; `git_repo` tasks execute in isolated git worktrees.
- Add deterministic validators for `exit_code`, `contains`, `file_exists`, and argv-only `command` expectations.
- Add persistent human evaluation through the Next.js API and UI; human scoring is appended to disk and recomputes the run decision instead of trusting browser storage.
- Add guarded `DecisionReport` / Basic Honest Stats so degraded comparability produces `not_comparable` or `inconclusive` instead of overstating a winner.
- Add a manifest-backed artifact viewer in the local UI and static text/json/html reports with caveats, stats, matrix rows, and artifact references.
- Add starter task templates under `tasks/templates/` and a deterministic dogfood suite covering the MVP Golden Path.
- Add a final quality gate checklist for the 0.1.3 release.

### Changed

- Bump Python package and local UI package versions from `0.1.2` to `0.1.3`.
- Update `README.md` and `docs/DEVELOPMENT.md` to describe the completed canonical MVP workflow instead of the legacy baseline/candidate-only flow.
- New projects should use canonical `configurations[]`; legacy `baseline` / `candidate` configuration still loads through an explicit migration bridge with warnings.
- Agent and validation commands are canonical argv lists. Shell-string execution is not part of the trusted execution path.
- `output_dir` is constrained to a project-relative path and run artifacts are resolved through the project/run boundary.
- Text artifacts, evidence summaries, and human-evaluation comments are redacted before persistence when they contain `MICRO_EVAL_SECRET_*` values.
- HTML reports now render through Jinja with autoescaping enabled.
- The Next.js UI now reads canonical run/cell/artifact/evaluation data from local API routes and exposes artifact content only by manifest `artifact_id`.

### Fixed

- Complete the 0.1.2 known gaps for canonical run layout, configuration matrix planning, same-start snapshots, evidence/artifact references, and persisted human evaluation.
- Avoid run ID collisions with timestamp-plus-random run identifiers.
- Fix `output_mode=file` false positives by requiring a real, regular output file and classifying missing output correctly.
- Prevent reserved artifact paths (`stdout.txt`, `stderr.txt`, `output.txt`) from following agent-created symlinks or hardlinks.
- Skip or mark symlinked, linked, oversized, and binary artifacts instead of exposing unsafe raw content.
- Align Python and TypeScript decision recomputation semantics for persisted human evaluations.
- Include workspace fingerprints, workspace maps, and guardrail digests in replay/same-start evidence so replay comparability covers the real run boundary.
- Align `VERSION`, Python `__version__`, UI package lock metadata, and `ReplayCanonical.tool_version` on `0.1.3` so release artifacts and run evidence no longer report stale versions.

### Verification

- `uv run python -m compileall src/micro_eval tests`
- `uv run pytest -q` — latest release gate: 67 passed
- `cd ui && npm run lint && npm run build`
- `uv build`
- Wheel smoke test with a Python `>=3.11` virtual environment
- `git diff --check`
- Security greps for `create_subprocess_shell`, `shell=True`, `localStorage`, and `sessionStorage`

### Known Gaps

- Langfuse observability remains optional/future work; MVP runs degrade cleanly without it.
- DeepEval is reserved for scoring-library integration; the MVP does not use the DeepEval test runner.
- OpenHands sandbox integration, multi-team collaboration, RBAC/SSO, large-scale task libraries, and recommendation engines are intentionally out of MVP scope.

## 0.1.2 - 2026-06-02

### Changed

- Generate run IDs as `run-YYYYMMDDTHHMMSSZ-<random8>` for readable, collision-resistant legacy run files.
- Add baseline/candidate role labels to invocation artifact paths so same-name baseline and candidate agents no longer overwrite each other's stdout, stderr, or output directory.
- Keep the legacy flat `.micro-eval/runs/{run_id}.json` shape unchanged while hardening artifact references.

### Fixed

- Fix `AnnotationPanel` localStorage hydration so `cd ui && npm run lint` passes without changing the annotation save/export workflow.
- Add regression coverage for same-name agent artifact paths, distinct run IDs, readable stdout/stderr refs, file and directory output artifact capture, secret redaction, and timeout handling.

### Known Gaps

- The run storage format is still the legacy flat `.micro-eval/runs/{run_id}.json` shape, not the full MVP `runs/{run_id}/run.json + manifest.json + cells/` layout.
- Configuration matrix, RunPlan/RunCell, SameStartSnapshot/CellSnapshot, ArtifactRef/EvidenceItem, and persisted `evaluation.json` are still future P0/P1 work.
- Annotation data remains localStorage-backed UI state, not persisted human scoring.

## 0.1.1 - 2026-06-02

### Added

- Capture agent invocation evidence for each `RunResult`: stdout summary/ref, stderr summary/ref, exit code, output directory, and output artifact refs.
- Store invocation artifacts under `.micro-eval/artifacts/{run_id}/{task_id}--{agent_name}/`.
- Add bounded stdout/stderr capture with a 10 MB retained-output cap.
- Add environment allowlisting for subprocess execution and pass `MICRO_EVAL_OUTPUT_DIR` / `MICRO_EVAL_OUTPUT_FILE` to agents.
- Add focused runner and schema coverage for evidence fields, file/directory output artifacts, timeout handling, and secret redaction from agent environment values.

### Changed

- Replace shell-based agent execution with `asyncio.create_subprocess_exec` and argv construction via `shlex.split`.
- Keep stdout/stderr/output summaries as bounded excerpts while preserving full retained artifacts on disk.
- Align the TypeScript zod schema with the new Python `RunResult` evidence fields.

### Known Gaps

- The run storage format is still the legacy flat `.micro-eval/runs/{run_id}.json` shape, not the full MVP `runs/{run_id}/run.json + manifest.json + cells/` layout.
- Configuration matrix, RunPlan/RunCell, SameStartSnapshot/CellSnapshot, ArtifactRef/EvidenceItem, and persisted `evaluation.json` are still future P0/P1 work.

## 0.1.0 - 2026-06-02

### Added

- Initial local CLI and Next.js Web UI MVP.
- Baseline/candidate pairwise evaluation with YAML config and task files.
- Async subprocess runner, exact/contains scoring, JSON run output, HTML report generation, and basic run list/comparison UI.
