# Examples

micro-eval ships 6 source-checkout examples covering 45 tracked capabilities, from deterministic matrix runs and sandboxed workspace isolation to per-column skill mounting, conversational scoring, and the Team Server workflow.

::: tip Source-checkout examples
Examples live in the repository under `examples/` and are not bundled into the wheel. Clone the repo before running them.
:::

## Quick Start

Run any example from the repository root using the cross-platform launcher:

::: code-group

```bash [Default (codefix-showdown)]
python examples/run-example.py
```

```bash [Specific example]
python examples/run-example.py --example multi-task-matrix
python examples/run-example.py --example git-workspace-isolation
python examples/run-example.py --example conversational-eval
python examples/run-example.py --example skill-quick-compare
python examples/run-example.py --example team-server-quickstart
```

```bash [All examples]
python examples/run-example.py --example all
```

```bash [Real local agent CLIs]
# codefix-showdown only — requires Claude Code, Codex CLI, etc.
python examples/run-example.py --real
```

:::

The launcher uses `uv run --project` when `uv` is available and falls back to an installed `micro-eval` command. Run output and `report.html` land under the respective example directory.

## Available Examples

| Example | What it demonstrates | Key capabilities |
|---|---|---|
| [Agent Codefix Showdown](/examples/agent-codefix-showdown) | Complete local code-fix run with real-agent and deterministic mock paths | `files` workspace, 3 repetitions, process trace, pass@k; `eval.blank.yaml` adds `blank` workspace and `input_mode: file` |
| [Multi-Task Matrix](/examples/multi-task-matrix) | 2 configs × 3 tasks × 2 reps = 12 cells with a deliberately partial-failing candidate | All 4 expectation types and setup commands; `eval.enriched.yaml` adds advanced execution and decision fields |
| [Git Workspace Isolation](/examples/git-workspace-isolation) | Per-cell `git_repo` worktree isolation and two-run trend analysis | OS policy sandbox, fixture digest, toolchain fingerprint, drift breakpoint |
| [Conversational Evaluation](/guide/conversational-evaluation) | Multi-turn scoring through DeepEval's ConversationSimulator | JSONL subprocess bridge, 5 conversational metrics, structured RubricSpec; requires DeepEval and an LLM provider |
| [Skill Quick Compare](/guide/quick-compare) | Offline per-column skill mounting: the same skill name in two versions compared side by side | `subject` mounting, subject evidence (alias + relative path + digest, no host paths), deterministic echo harness; fully offline |
| [Team Server Quickstart](/guide/team-server) | End-to-end `micro-eval serve` workflow using a deterministic mock agent | Templates, workspaces, HTTP enqueue, member attribution, serial queue; requires one `cd ui && npm run build` |

## Capability Coverage Matrix

Use this matrix to find the example that demonstrates the feature you want to learn about.

`docs` = the README provides a configuration snippet; no offline mock path exists for this capability.

| Capability | codefix-showdown | multi-task-matrix | git-workspace-isolation | conversational-eval | skill-quick-compare | team-server |
|---|:---:|:---:|:---:|:---:|:---:|:---:|
| Matrix execution (Tasks × Configs × Reps) | ✓ | ✓ | ✓ | ✓ | ✓ | |
| Multi-task | | ✓ | ✓ | ✓ | | |
| `files` workspace | ✓ | ✓ | | | ✓ | ✓ |
| `git_repo` workspace | | | ✓ | | | |
| `blank` workspace | ✓ (eval.blank) | | | | | |
| `exit_code` expectation | | ✓ | | | | |
| `contains` expectation | ✓ | ✓ | ✓ | | ✓ | ✓ |
| `file_exists` expectation | | ✓ | | | | |
| `command` expectation | | ✓ | | | | |
| `stdin` input mode | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| `file` input mode | ✓ (eval.blank) | | | | | |
| `stdout` output mode | | docs | ✓ | ✓ | ✓ | |
| `file` output mode | ✓ | ✓ | | | | ✓ |
| `directory` output mode | | docs | | | | |
| `setup` commands | | ✓ | | | | |
| Process trace | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| OS policy sandbox | | | ✓ | | | |
| Fixture digest | | | ✓ | | | |
| Toolchain fingerprint | | | ✓ | | | |
| Trend analysis + drift breakpoint | | | ✓ | | | |
| pass@k / pass^k aggregation | ✓ | ✓ | ✓ | | | |
| Caveat (real trigger) | | ✓ | ✓ | | | |
| Human annotation guide | | | ✓ (README) | | | |
| LLM Judge | | | docs | | | |
| Langfuse trace | | | docs | | | |
| Secrets channel | | | docs | | | |
| E2B VM / Modal container | | | docs | | | |
| Conversational evaluation | | | | ✓ | | |
| JSONL subprocess bridge | | | | ✓ | | |
| Structured RubricSpec | | | | ✓ | | |
| `randomize_execution_order` | | ✓ (enriched) | | | | |
| `skills_profile` | | ✓ (enriched) | | | | |
| `subject` mounting (per column) | | | | | ✓ | |
| Subject evidence (alias + relative path + digest, no host paths) | | | | | ✓ | |
| `parameters` | | ✓ (enriched) | | | | |
| `denominator_policy: exclude_failed` | | ✓ (enriched) | | | | |
| `inconclusive_policy: block` | | ✓ (enriched) | | | | |
| `stop_on_cell_error: true` | | ✓ (enriched) | | | | |
| `micro-eval serve` | | | | | | ✓ |
| Template management | | | | | | ✓ |
| Workspace management | | | | | | ✓ |
| HTTP API (evaluate) | | | | | | ✓ |
| Member attribution | | | | | | ✓ |
| Serial queue | | | | | | ✓ |
| CSRF protection | | | | | | ✓ |

## Config Variants

Config variants extend feature coverage without adding more example directories:

```bash
# multi-task-matrix: advanced execution and decision fields
python examples/multi-task-matrix/run.py --variant enriched

# agent-codefix-showdown: blank workspace and file input mode
cd examples/agent-codefix-showdown && uv run micro-eval run --config eval.blank.yaml
```

## Optional External Integrations

The capabilities below require external API keys or services and cannot run offline. Add the relevant snippet to any example's `eval.yaml` to enable them. See each example's README for the full context.

### LLM Judge (DeepEval)

```yaml
judge:
  enabled: true
  provider: deepeval
  model: "gpt-4o"
  temperature: 0.0
  pass_threshold: 0.5
  required_secrets: [MICRO_EVAL_SECRET_OPENAI_KEY]
```

```bash
export MICRO_EVAL_SECRET_OPENAI_KEY=sk-...
```

### Langfuse Trace

```yaml
trace:
  enabled: true
  provider: langfuse
```

```bash
export LANGFUSE_PUBLIC_KEY=...
export LANGFUSE_SECRET_KEY=...
export LANGFUSE_HOST=https://cloud.langfuse.com
```

### Secrets Channel

Declare secrets in your agent spec and micro-eval will inject the values at runtime, redacting them from all logs and traces automatically:

```yaml
agent:
  required_secrets: [MICRO_EVAL_SECRET_MY_KEY]
```

All secrets must be prefixed `MICRO_EVAL_SECRET_` in the environment. See [Git Workspace Isolation](/examples/git-workspace-isolation) for a worked example.

### Remote Isolation: E2B VM / Modal Container

In the Git Workspace Isolation example, keep the workspace's existing source and choose `vm` for E2B or `container` for Modal:

```yaml
workspace:
  type: git_repo
  path: fixture-repo
  ref: HEAD
  isolation_level: vm  # use container for Modal
  trust_level: untrusted
  network_policy: none
```

Install the extra and set host-side control credentials for the chosen provider:

```bash
# E2B (isolation_level: vm)
uv pip install 'micro-eval[e2b]'
export MICRO_EVAL_SECRET_E2B_API_KEY=e2b_...

# Modal (isolation_level: container)
uv pip install 'micro-eval[modal]'
export MICRO_EVAL_SECRET_MODAL_TOKEN_ID=...
export MICRO_EVAL_SECRET_MODAL_TOKEN_SECRET=...
```

`micro-eval[remote]` installs both SDKs. Control credentials are not agent `required_secrets`. Missing SDKs or credentials fail the cell; neither remote provider falls back locally.

The example's `command: ["{python}", "scripts/mock-refactor-agent.py"]` uses the sandbox's `python3` and an uploaded fixture script. A real agent command must also be installed in, or supplied to, the remote runtime. Host absolute paths to Codex or another CLI cannot be reused there. If setup or the agent needs a package registry or model API, explicitly choose `network_policy: full`; `none` blocks outbound access and `allowlist` is rejected.

Remote `git_repo` transfers the pinned ref's files without `.git` history. Setup, the agent, and command validators share one sandbox. Remote git observation remains unavailable, so the run records a caveat instead of claiming a verified same start. Offline SDK contract tests are separate from optional credentialed live checks.
