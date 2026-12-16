# Trend Analysis

Track how configurations perform across multiple runs over time. Trend analysis lets you answer questions like "did my last prompt change improve pass rates?" or "has agent latency drifted since we upgraded the underlying model?"

## How It Works

micro-eval keeps JSON run files as the **authoritative source of truth**. A derived index sits alongside the JSON store and enables fast time-series queries without duplicating data.

```
.micro-eval/
├── runs/
│   ├── run_20260610_143022.json   ← source of truth
│   ├── run_20260611_090155.json
│   └── run_20260614_171843.json
└── index.db                       ← derived, re-buildable from JSON
```

The index is updated automatically after each run completes. An index created by an earlier version is upgraded the next time it is opened (dimension digests and drift records are filled in from each run's run.json). Existing JSON runs from before v0.3.0 can be imported in one command:

```bash
uv run micro-eval index import-json
```

## Drift-Aware Breakpoints

Each run records one digest per **dimension** for every configuration column: `harness`, `model`, `params`, `subject` and `environment`. A digest is a SHA-256 hash of what that dimension contains, and it never contains secret values. The digests are stored alongside each run entry in the index.

When you reuse a configuration id across runs and one of its digests changes, micro-eval records a **drift breakpoint** between the two runs, and the later run reports which column and which dimension changed:

```
Run 1               Run 2               ⚡ DRIFT           Run 3
subject: a3f9...    subject: a3f9...    subject changed    subject: c1d7...
```

The run's caveats carry the same information, for example `configuration 'cand' changed in dimension subject (a3f9c2b1→c1d7a412) since run <id>; results may not be comparable across runs`.

::: warning Do not draw conclusions across breakpoints
Results before and after a drift breakpoint belong to different configurations, even if the id is the same. Comparing pass rates across a breakpoint is as misleading as comparing two different agents.
:::

### What Triggers a Breakpoint

| Change between consecutive runs of a column | Breakpoint recorded? |
|---------------------------------------------|---------------------|
| Skill file content (even with the same path) | Yes, `subject` |
| `agent.command`, `agent.env`, `agent.timeout_s` or `parameters` | Yes, `harness` |
| Task isolation settings | Yes, `environment` |
| `repetitions` | No |
| Configuration `name` or `role` | No |

Only the dimension digests are compared, so settings that belong to no dimension never produce drift. A change in an `agent.env` value shows up as a `harness` change without the value ever appearing in the notice.

::: tip Runs recorded before dimension digests
Older runs have no per-dimension digests. They are not compared per dimension: a point next to such a run falls back to the whole-run configuration hash (`drift_basis: "legacy"`), which cannot say which dimension changed and also moves when only `repetitions` changes.
:::

## Querying Trends via the API

The Next.js local UI exposes a `/api/trends` route (and `/api/workspaces/[id]/trends` in server mode) that returns the trend series straight from the index. You can query it for scripting or debugging.

```bash
curl "http://localhost:3000/api/trends?configuration_id=my-agent"
```

Without `configuration_id` the route returns one series per known configuration. Each series looks like this:

```json
{
  "configuration_id": "my-agent",
  "metric": "pass_rate",
  "points": [
    {
      "run_id": "run_20260610_143022",
      "created_at": "2026-06-10T14:30:22+00:00",
      "value": 0.72,
      "verdict": "improved",
      "confidence": "medium",
      "drift_break": false,
      "drift_basis": null,
      "previous_run_id": null,
      "drift_dimensions": []
    },
    {
      "run_id": "run_20260614_171843",
      "created_at": "2026-06-14T17:18:43+00:00",
      "value": 0.81,
      "verdict": "improved",
      "confidence": "medium",
      "drift_break": true,
      "drift_basis": "dimension",
      "previous_run_id": "run_20260610_143022",
      "drift_dimensions": [
        { "dimension": "subject", "previous_digest": "a3f9...", "current_digest": "c1d7..." }
      ]
    }
  ],
  "drift_count": 1,
  "breakpoints": [
    {
      "run_id": "run_20260614_171843",
      "previous_run_id": "run_20260610_143022",
      "created_at": "2026-06-14T17:18:43+00:00",
      "basis": "dimension",
      "dimensions": ["subject"]
    }
  ],
  "dimension_breakpoints": { "subject": ["run_20260614_171843"] }
}
```

`breakpoints` lists every point with `drift_break: true`; `dimension_breakpoints` groups the same runs by changed dimension. A breakpoint whose `basis` is `legacy` has an empty `dimensions` list.

### Optional Parameters

| Parameter | Default | Description |
|-----------|---------|-------------|
| `configuration_id` | *(all configurations)* | The configuration id to query |
| `metric` | `pass_rate` | `pass_rate`, `mean_latency_ms` or `total_cost_amount` |
| `limit` | `50` | Maximum number of runs to return |

## Viewing Trends in the UI

Start the local UI and open the **Trends** tab:

```bash
uv run micro-eval ui
# opens http://localhost:3000
```

The trend chart shows:
- **Pass rate** over time (primary y-axis)
- **P50 / P95 latency** as a secondary series
- **Cost per run** as a bar series
- **Drift breakpoints** as vertical dashed lines with a tooltip explaining the digest change

Hover any data point to see the run id, timestamp, and task breakdown. Click a data point to navigate directly to that run's result matrix.

## Use Cases

### Regression Detection After a Prompt Change

You update your agent's system prompt and want to confirm it didn't break existing tasks:

```bash
# Run your eval suite before and after the change, using the same config id
uv run micro-eval run --config eval.yaml

# Edit your prompt, then run again
uv run micro-eval run --config eval.yaml

# Open trends to compare the two consecutive data points
uv run micro-eval ui
```

If `drift_break` is `false` for the second run (no dimension digest changed), you can directly compare pass rates and latencies.

### Monitoring Agent Performance Over Time

Schedule your eval suite nightly in CI and send results to the local store:

```yaml
# .github/workflows/nightly-eval.yml
name: Nightly Eval
on:
  schedule:
    - cron: '0 2 * * *'
jobs:
  eval:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: pip install uv && uv sync
      - run: uv run micro-eval run --config eval.yaml
      - uses: actions/upload-artifact@v4
        with:
          name: eval-results-${{ github.run_id }}
          path: .micro-eval/runs/
```

Download artifacts locally and import them:

```bash
# Unzip artifacts into .micro-eval/runs/, then rebuild the index
uv run micro-eval index import-json
uv run micro-eval ui
```

### Detecting Infrastructure Impact

When you upgrade a model provider, change sandbox configuration, or switch isolation levels, the `harness`, `model` or `environment` digest may change, producing a drift breakpoint. Use this as a signal to run a larger repetition set on both sides of the breakpoint to confirm whether any pass rate difference is statistically meaningful.

::: tip Environment drift covers declared settings, not runtime downgrades
The `environment` digest covers the isolation level, trust level and network policy declared by the tasks. Changing a task from `logical` to `os_policy` isolation changes it and produces a breakpoint. A sandbox that was unavailable at run time and silently fell back to `logical` is not a declared change, so it produces no breakpoint; the run's isolation caveat reports it instead.
:::

## Rebuilding the Index

The SQLite index is fully derived from JSON. If it becomes corrupted or out of sync, delete and rebuild it:

```bash
# Remove the stale index
rm .micro-eval/index.db

# Rebuild from all JSON runs in the store
uv run micro-eval index import-json
```

::: warning index.db is not a backup
Never treat `index.db` as a source of truth. Always keep the JSON run files. If you delete JSON runs, those data points are gone from the trend history permanently.
:::

## Next Steps

- [Security](./security) — how secrets are redacted and workspace boundaries are enforced

---

## Server Mode

In server mode, each workspace has its own `index.db` trend database. Trend queries via `/api/workspaces/[id]/trends` are automatically scoped to that workspace. Cross-workspace trend comparison is not supported in v0.4 — each workspace tracks its own performance history independently.
