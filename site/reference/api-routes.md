# API Routes

The micro-eval Web UI is served by a local Next.js dev server. All API routes read from `.micro-eval/` JSON files on disk — there is no remote server, no database connection, and no authentication layer. The API is strictly local-only. In **server mode** (`micro-eval serve`), additional workspace-scoped and queue management routes become available — see [Server Mode API Routes](#server-mode-api-routes) below.

::: tip Starting the server
```bash
uv run micro-eval ui
# Server starts at http://localhost:3000
```
All routes below are relative to `http://localhost:3000`.
:::

## Overview

| Method | Route | Purpose |
|--------|-------|---------|
| `GET` | `/api/runs` | List all run records |
| `GET` | `/api/runs/[id]` | Get a single run with full detail |
| `GET` | `/api/runs/[id]/cells/[cellId]` | Get a single cell result |
| `POST` | `/api/runs/[id]/cells/[cellId]/evaluate` | Append a human evaluation |
| `GET` | `/api/runs/[id]/cells/[cellId]/trace` | Get trace data for a cell |
| `GET` | `/api/runs/[id]/artifacts` | List artifacts for a run |
| `GET` | `/api/trends` | Query cross-run trend data |

---

## GET /api/runs

List all run records found in `.micro-eval/runs/`. Each record is loaded from its `run.json` file. Results are returned in reverse chronological order (newest first).

**Response:** `RunRecord[]`

```bash
curl http://localhost:3000/api/runs
```

**Example response:**

```json
[
  {
    "id": "run_20260614_171843",
    "timestamp": "2026-06-14T17:18:43Z",
    "status": "completed",
    "config_path": "eval.yaml",
    "task_count": 3,
    "config_count": 2,
    "repetitions": 2,
    "cell_count": 12,
    "pass_count": 9,
    "error_count": 1,
    "decision": "improved",
    "duration_s": 87.4
  },
  {
    "id": "run_20260611_090155",
    "timestamp": "2026-06-11T09:01:55Z",
    "status": "completed",
    "config_path": "eval.yaml",
    "task_count": 3,
    "config_count": 2,
    "repetitions": 2,
    "cell_count": 12,
    "pass_count": 7,
    "error_count": 0,
    "decision": "inconclusive",
    "duration_s": 94.1
  }
]
```

**Decision values:** `improved` | `regressed` | `mixed` | `inconclusive` | `not_comparable` | `needs_human_review`

---

## GET /api/runs/[id]

Get a single run record with full detail, including all cell results, artifacts, evidence, and evaluations. This endpoint reads and merges all files within `.micro-eval/runs/<id>/`.

**Path parameters:**

| Parameter | Type | Description |
|-----------|------|-------------|
| `id` | string | Run ID (e.g. `run_20260614_171843`) |

**Response:** Full `RunRecord` with embedded results.

```bash
curl http://localhost:3000/api/runs/run_20260614_171843
```

**Example response:**

```json
{
  "id": "run_20260614_171843",
  "timestamp": "2026-06-14T17:18:43Z",
  "status": "completed",
  "plan": {
    "tasks": ["refactor", "add-tests", "fix-bug"],
    "configurations": ["sonnet-skill-v1", "sonnet-skill-v2"],
    "repetitions": 2,
    "execution_seed": null
  },
  "result_matrix": {
    "cells": [
      {
        "id": "refactor__sonnet-skill-v1__0",
        "task_id": "refactor",
        "config_id": "sonnet-skill-v1",
        "rep_index": 0,
        "status": "pass",
        "exit_code": 0,
        "duration_ms": 4210,
        "cost_usd": 0.008,
        "validation_results": [
          { "type": "exit_code", "passed": true },
          { "type": "contains", "passed": true }
        ],
        "judge_score": null,
        "human_score": null
      }
    ]
  },
  "decision": {
    "status": "improved",
    "winning_config": "sonnet-skill-v2",
    "caveats": []
  },
  "artifacts": [],
  "metadata": {
    "workspace_provider": "logical",
    "isolation_level": "logical"
  }
}
```

::: warning Large runs
Runs with many cells and large artifacts may produce substantial JSON. The UI paginates the result matrix display, but this endpoint always returns the full payload. For scripting, prefer `/api/runs/[id]/cells/[cellId]` to fetch individual cells.
:::

---

## GET /api/runs/[id]/cells/[cellId]

Get a single cell result. The cell ID encodes its coordinates in the run matrix.

**Path parameters:**

| Parameter | Type | Description |
|-----------|------|-------------|
| `id` | string | Run ID |
| `cellId` | string | Cell ID in the form `<task_id>__<config_id>__<rep_index>` |

**Response:** `CellResult`

```bash
curl http://localhost:3000/api/runs/run_20260614_171843/cells/refactor__sonnet-skill-v1__0
```

**Example response:**

```json
{
  "id": "refactor__sonnet-skill-v1__0",
  "task_id": "refactor",
  "config_id": "sonnet-skill-v1",
  "rep_index": 0,
  "status": "pass",
  "exit_code": 0,
  "exit_reason": "normal",
  "duration_ms": 4210,
  "cost_usd": 0.008,
  "stdout": "Refactoring complete. 14 functions updated.",
  "stderr": "",
  "stdout_truncated": false,
  "stderr_truncated": false,
  "validation_results": [
    {
      "type": "exit_code",
      "passed": true,
      "expected": 0,
      "actual": 0
    },
    {
      "type": "contains",
      "passed": true,
      "stream": "stdout",
      "value": "refactoring complete",
      "case_sensitive": false
    }
  ],
  "judge_score": null,
  "judge_error": null,
  "human_score": null,
  "trace_ref": {
    "trace_id": "tr_abc123",
    "langfuse_url": "https://cloud.langfuse.com/trace/tr_abc123"
  }
}
```

**Cell status values:**

| Status | Meaning |
|--------|---------|
| `pass` | All expectations passed |
| `fail` | One or more expectations failed |
| `error` | Setup failure, agent crash, or timeout before expectations ran |
| `skipped` | Cell was not executed (e.g. `stop_on_cell_error` triggered) |

---

## POST /api/runs/[id]/cells/[cellId]/evaluate

Append a human evaluation score and comment to a cell. This is the primary write endpoint in the API — all other routes are read-only.

**Path parameters:**

| Parameter | Type | Description |
|-----------|------|-------------|
| `id` | string | Run ID |
| `cellId` | string | Cell ID |

**Request body:**

```json
{
  "score": 8,
  "comment": "Output is correct but could be more concise.",
  "evaluator": "alice",
  "failure_tags": ["wrong-format"]
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `score` | number (0–10) | Yes | Human quality score |
| `comment` | string | Yes | Free-text annotation |
| `evaluator` | string | No | Evaluator identifier; defaults to `"human"` |
| `failure_tags` | string[] | No | Failure tags, each `^[a-z0-9][a-z0-9_-]{0,39}$`, at most 10 distinct (duplicates dropped, order kept). Defaults to `[]`. An invalid tag or more than 10 returns `400` without echoing the tag. |

**Side effects:**

1. Writes the evaluation entry to `.micro-eval/runs/<id>/cells/<cellId>/evaluation.json`
2. Recomputes `decision.json` for the run, potentially updating the overall decision status

**Response:** Updated `EvaluationResult`

```bash
curl -X POST http://localhost:3000/api/runs/run_20260614_171843/cells/refactor__sonnet-skill-v1__0/evaluate \
  -H "Content-Type: application/json" \
  -d '{"score": 8, "comment": "Output is correct but could be more concise.", "evaluator": "alice"}'
```

**Example response:**

```json
{
  "cell_id": "refactor__sonnet-skill-v1__0",
  "score": 8,
  "comment": "Output is correct but could be more concise.",
  "evaluator": "alice",
  "timestamp": "2026-06-15T10:22:05Z",
  "decision_updated": true,
  "new_decision_status": "needs_human_review"
}
```

::: tip When decision status changes
If the new human score causes the overall run decision to change (for example, previously `inconclusive` cells now have enough annotations to reach `improved`), the response includes `decision_updated: true` and the updated `new_decision_status`. Reload the run view to see the updated matrix.
:::

::: warning No authentication
This endpoint writes to disk without any authentication check. It is designed for single-user local use only. Do not expose the micro-eval UI server on a public network interface.
:::

---

## GET /api/runs/[id]/cells/[cellId]/trace

Get trace data for a cell. The trace reference is resolved from the cell's `trace_ref` manifest entry, which was recorded at execution time by the Langfuse integration.

**Path parameters:**

| Parameter | Type | Description |
|-----------|------|-------------|
| `id` | string | Run ID |
| `cellId` | string | Cell ID |

**Response:** `TraceRef` with summary

```bash
curl http://localhost:3000/api/runs/run_20260614_171843/cells/refactor__sonnet-skill-v1__0/trace
```

**Example response (trace available):**

```json
{
  "cell_id": "refactor__sonnet-skill-v1__0",
  "trace_id": "tr_abc123",
  "langfuse_url": "https://cloud.langfuse.com/trace/tr_abc123",
  "summary": {
    "total_tokens": 3820,
    "prompt_tokens": 1240,
    "completion_tokens": 2580,
    "total_cost_usd": 0.008,
    "duration_ms": 4210,
    "model": "claude-sonnet-4-5",
    "span_count": 7
  }
}
```

**Example response (no trace configured):**

```json
{
  "cell_id": "refactor__sonnet-skill-v1__0",
  "trace_id": null,
  "langfuse_url": null,
  "summary": null,
  "reason": "Langfuse credentials not configured at run time"
}
```

::: tip Configuring Langfuse
Trace data is captured at run time, not on demand. To see traces, set `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` (as `LANGFUSE_SECRET_KEY`), and `LANGFUSE_HOST` before invoking `micro-eval run`. See [Execution → Trace Capture](/guide/execution#step-6-trace-capture-optional) for details.
:::

---

## GET /api/runs/[id]/artifacts

List all artifacts for a run. Artifact references are read from the run's artifact manifest at `.micro-eval/runs/<id>/artifacts/manifest.json`. Actual artifact content is served separately via the static file path in each `ArtifactRef`.

**Path parameters:**

| Parameter | Type | Description |
|-----------|------|-------------|
| `id` | string | Run ID |

**Response:** `ArtifactRef[]`, filtered to artifacts within the run's boundary.

```bash
curl http://localhost:3000/api/runs/run_20260614_171843/artifacts
```

**Example response:**

```json
[
  {
    "artifact_id": "art_0001",
    "cell_id": "refactor__sonnet-skill-v1__0",
    "name": "output/report.md",
    "content_type": "text/markdown",
    "size_bytes": 4820,
    "digest": "sha256:a1b2c3d4...",
    "static_path": "/api/runs/run_20260614_171843/artifacts/art_0001/content",
    "truncated": false,
    "warning": null
  },
  {
    "artifact_id": "art_0002",
    "cell_id": "fix-bug__sonnet-skill-v2__1",
    "name": "output/patch.diff",
    "content_type": "text/x-diff",
    "size_bytes": 10485761,
    "digest": "sha256:e5f6a7b8...",
    "static_path": null,
    "truncated": true,
    "warning": "Artifact exceeds max_artifact_bytes (10 MB). Content not stored. Digest only."
  }
]
```

**ArtifactRef fields:**

| Field | Type | Description |
|-------|------|-------------|
| `artifact_id` | string | Stable artifact identifier within the run |
| `cell_id` | string | Cell that produced this artifact |
| `name` | string | Original path relative to the workspace root |
| `content_type` | string | MIME type, inferred from extension |
| `size_bytes` | number | Size at capture time |
| `digest` | string | SHA-256 content digest |
| `static_path` | string \| null | URL path to fetch artifact content; `null` if not stored |
| `truncated` | boolean | `true` if content exceeded `max_artifact_bytes` |
| `warning` | string \| null | Human-readable note for boundary violations or missing content |

::: warning Artifacts with warnings
When `truncated` is `true` or `warning` is non-null, `static_path` will be `null` — there is no content to serve. The digest is still recorded for integrity verification if you have the original file. Increase `run.guardrails.max_artifact_bytes` in your `eval.yaml` to capture larger artifacts in future runs.
:::

---

## GET /api/trends

Query cross-run trend data from the SQLite index (`.micro-eval/index.db`). Breakpoints are judged per dimension: a breakpoint appears between two consecutive runs of a configuration when one of its dimension digests (`harness`, `model`, `params`, `subject`, `environment`) changed. Settings that belong to no dimension, such as `repetitions`, never produce one.

**Query parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `configuration_id` | string | No | *(all configurations)* | Configuration ID to query; omitted returns one series per configuration |
| `metric` | string | No | `pass_rate` | `pass_rate`, `mean_latency_ms` or `total_cost_amount` |
| `limit` | number | No | `50` | Maximum number of data points per series |

**Response:** one trend series (or an array of them) with breakpoint annotations.

```bash
curl "http://localhost:3000/api/trends?configuration_id=sonnet-skill-v2"
```

**Example response:**

```json
{
  "configuration_id": "sonnet-skill-v2",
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

**Response fields:**

| Field | Type | Description |
|-------|------|-------------|
| `configuration_id` | string | The queried configuration ID |
| `metric` | string | The metric used for `value` |
| `points[].run_id` / `created_at` | string | Run identifier and creation time |
| `points[].value` | number or null | The metric for this run |
| `points[].verdict` / `confidence` | string or null | The run's decision |
| `points[].drift_break` | boolean | True when a dimension changed since the previous point (or, for `legacy`, the run hash changed) |
| `points[].drift_basis` | string or null | `dimension`: both runs carry dimension digests; `legacy`: one of them predates them, so the whole-run config hash was compared; `null` for the first point |
| `points[].previous_run_id` | string or null | The run this point was compared with |
| `points[].drift_dimensions` | array | `{dimension, previous_digest, current_digest}` per changed dimension (empty for `legacy`) |
| `drift_count` | number | Number of breakpoints |
| `breakpoints` | array | Points with `drift_break: true`: `run_id`, `previous_run_id`, `created_at`, `basis`, `dimensions` |
| `dimension_breakpoints` | object | Dimension name to the run ids where that dimension changed |

::: warning Comparing across breakpoints
Data points on either side of a breakpoint belong to different effective configurations. Do not draw conclusions from pass rate changes that span a breakpoint. See [Trend Analysis → Drift-Aware Breakpoints](/guide/trend-analysis#drift-aware-breakpoints) for details.
:::

::: tip Rebuilding the index
The `/api/trends` route reads from the SQLite index. If the index is missing or stale, rebuild it:
```bash
uv run micro-eval index import-json
```
:::

---

## Error Responses

All routes return standard HTTP error codes. Error bodies always include a `detail` field.

```json
{
  "error": "not_found",
  "detail": "Run run_20260601_000000 not found in .micro-eval/runs/"
}
```

| Status | Condition |
|--------|-----------|
| `400 Bad Request` | Missing required query parameter; invalid body schema |
| `404 Not Found` | Run ID or cell ID does not exist on disk |
| `409 Conflict` | Concurrent write detected (e.g. two evaluate calls to the same cell) |
| `422 Unprocessable Entity` | Body passes JSON parsing but fails field validation |
| `500 Internal Server Error` | Disk read error, corrupted JSON, or index failure |

::: danger Corrupted run files
If a `run.json` or `plan.json` is truncated or malformed (for example, from a crash mid-write), the affected run will return `500` from all its routes. Other runs are not affected. Inspect the file directly and remove it if needed — the index entry will remain stale until you run `micro-eval index import-json` again.
:::

---

## Local-Only Design

The API has no authentication, no rate limiting, and no CORS headers. It is designed to be used only on `localhost` by the browser tab that the `micro-eval ui` command opens.

::: danger Do not expose to the network
Do not bind the Next.js server to `0.0.0.0` or proxy it through a public-facing server. The write endpoint (`POST /evaluate`) has no access control, and `.micro-eval/` run data may contain sensitive agent outputs or secrets that were not fully redacted before artifact capture.
:::

## Related Pages

- [Trend Analysis](/guide/trend-analysis) — how the SQLite index and drift breakpoints work
- [Evaluation & Scoring](/guide/evaluation) — the three-layer scoring pipeline (deterministic → LLM judge → human)
- [Security Model](/guide/security) — secrets redaction, workspace boundaries, and subprocess isolation
- [Web UI](/reference/web-ui) — the browser interface that consumes these routes

---

## Server Mode API Routes

These routes are only available when running `micro-eval serve`. In local mode (`micro-eval ui`) they return `404`.

::: warning Intranet only
Server mode routes have **no authentication**. Identity is self-reported via the `X-Micro-Eval-Member` HTTP header and is used for attribution only, not access control. Deploy only on a trusted private network.
:::

::: info Notes
- **Server mode routes return 404 when not running in server mode.**
- **All write routes require `X-Micro-Eval-Member` header and `Content-Type: application/json`.**
:::

### Overview

| Method | Route | Purpose |
|--------|-------|---------|
| `GET` | `/api/workspaces` | List all workspaces |
| `POST` | `/api/workspaces` | Create a new workspace |
| `GET` | `/api/workspaces/[id]` | Get workspace metadata |
| `PATCH` | `/api/workspaces/[id]` | Update workspace metadata |
| `DELETE` | `/api/workspaces/[id]` | Delete a workspace |
| `GET` | `/api/workspaces/[id]/runs` | List runs in a workspace |
| `POST` | `/api/workspaces/[id]/runs/enqueue` | Enqueue a new run job |
| `GET` | `/api/workspaces/[id]/runs/[runId]` | Get a run within a workspace |
| `GET` | `/api/workspaces/[id]/config` | Get the workspace eval.yaml |
| `PUT` | `/api/workspaces/[id]/config` | Replace the workspace eval.yaml |
| `GET` | `/api/workspaces/[id]/project` | Read editable configurations, tasks, and validation issues |
| `PUT` | `/api/workspaces/[id]/project/configurations` | Create or update a configuration |
| `DELETE` | `/api/workspaces/[id]/project/configurations/[configId]` | Delete a configuration |
| `POST` | `/api/workspaces/[id]/project/preview` | Preview a configuration draft without saving it |
| `PUT` | `/api/workspaces/[id]/project/defaults` | Set or remove the project-level `defaults.environment` |
| `POST` | `/api/workspaces/[id]/project/preview-column` | Preview the stored eval.yaml with one edited column |
| `PUT` | `/api/workspaces/[id]/project/tasks` | Create or update a task |
| `DELETE` | `/api/workspaces/[id]/project/tasks/[taskId]` | Delete a task |
| `DELETE` | `/api/workspaces/[id]/project/tasks?path=...` | Delete a task file by path when it cannot be parsed |
| `GET` | `/api/workspaces/[id]/plan-summary` | Preview the run plan and admission digest |
| `GET` | `/api/workspaces/[id]/trends` | Query workspace-scoped trend data |
| `GET` | `/api/workspaces/[id]/jobs/[jobId]` | Get a job belonging to this workspace |
| `GET` | `/api/queue` | Get queue dashboard summary |
| `GET` | `/api/jobs/[jobId]` | Get a job across workspaces for queue administration |
| `POST` | `/api/jobs/[jobId]/cancel` | Cancel a queued or running job |
| `GET` | `/api/templates` | List all templates |
| `GET` | `/api/templates/[id]` | Get a single template |
| `GET` | `/api/server/status` | Server health and process info |

---

### Workspace Routes

**GET /api/workspaces** — Returns a list of `WorkspaceMeta` objects, ordered by `last_run_at` descending. Archived workspaces are excluded by default; pass `?include_archived=true` to include them.

**POST /api/workspaces** — Create a new workspace. Body fields: `name` (required), `owner` (required), `template_id`, `description`. Returns the created `WorkspaceMeta`.

**GET /api/workspaces/[id]** — Get full metadata for a single workspace.

**PATCH /api/workspaces/[id]** — Update `name`, `description`, or `status` (`active` | `archived`). Returns the updated `WorkspaceMeta`.

**DELETE /api/workspaces/[id]** — Delete the workspace and all associated run data. Returns `204 No Content`. This is irreversible.

**GET /api/workspaces/[id]/config** — Returns JSON `{ "content": "...", "redacted": boolean }`. Declared secret values in the YAML are replaced before it reaches the browser. **PUT** replaces the raw YAML; send `{ "content": "..." }`. The YAML is limited to 1 MiB and validated before it is written. Saving requires the standard write headers.

### Project Configuration and Task Routes

These routes back the workspace Config forms. `GET /api/workspaces/[id]/project` returns a project draft containing `schema_version`, `project_name`, `description`, `configurations`, `configuration_errors`, `tasks`, and `warnings`. Each task entry contains its workspace-relative `path`, a parsed `task` or `null`, and an `error` or `null`.

`PUT /api/workspaces/[id]/project/configurations` creates or updates one configuration, keyed by its `id`; its JSON body is a configuration object with `id`, `name`, `agent`, and optional `repetitions`, `role`, `skills_profile`, `parameters`, `subject`, `harness`, `model`, `params`, `environment`, and `mount`. A non-custom `harness` column omits `agent.command`, `input_mode` and `output_mode`; Python derives them. `DELETE /api/workspaces/[id]/project/configurations/[configId]` removes one configuration. Both return the updated project draft.

`PUT /api/workspaces/[id]/project/tasks` creates or updates one task, keyed by its `id`; its JSON body is a task object (including `name`, `input_payload`, and optional task, expectation, and workspace fields). `DELETE /api/workspaces/[id]/project/tasks/[taskId]` removes a task by ID. Both return the updated project draft. To remove an unreadable task file that has no usable ID, use `DELETE /api/workspaces/[id]/project/tasks?path=tasks/<file>.yaml`; the path must be a safe workspace-relative task path.

`POST /api/workspaces/[id]/project/preview` previews a configuration draft without saving it. The JSON body is an `eval.yaml` document as JSON (with `configurations[]`, at most 1 MiB; larger bodies answer `413`). The route starts `micro-eval config preview` with an argv list (no shell), sends the draft over stdin only, and gives it a 20 second timeout (`504` on expiry). It answers `200` with the CLI result, which carries `valid`, `errors` (`{path, message}`, for example `configurations[1].params`), `warnings`, `baseline_id`, and per column the redacted derived `argv` and `differing_dimensions` against the baseline column. A draft with errors is still `200` with `valid: false`. A failed preview maps to `400`, `404` or `502`; a result that does not match the schema answers `502` with a fixed message. Server mode only; it requires `Content-Type: application/json` and `X-Micro-Eval-Member`, works on archived workspaces too (nothing is written), and no declared secret value appears in the response.

`POST /api/workspaces/[id]/project/preview-column` is the preview the component form uses. The JSON body is `{"editing_id": string | null, "configuration"?: object, "defaults_environment"?: object | null}` (at most 1 MiB): the edited column only, with `editing_id` the id of the stored column it replaces (`null` for a new column). Leave out `configuration` to preview the stored columns as they are; `defaults_environment` previews an unsaved project-level environment (`null` previews it removed) for every column. The route starts `micro-eval config preview --column`, which builds the would-be `eval.yaml` from the stored file the way a save does (project settings stay as stored, an unchanged `[REDACTED:NAME]` env value is swapped for the stored value) and previews it, so no project setting and no secret value passes through the browser. The answer is the same as the draft preview plus `edited_index` (position of the edited column; `-1` when no document could be built, for example a legacy or `matrix:` project the forms cannot edit, reported as one document-level error) and `configuration_ids` (the `id` of each stored column in order, `null` for an unreadable entry). Each column in the answer also has an `environment` object with `isolation_level`, `trust_level`, `network_policy` and `resource_limits`, each `{value, source, varies_by_task}`: the effective value and the layer it comes from (`column`, `defaults`, `task` or `builtin`), computed by the same lookup the run plan uses. A limit equal to a declared secret value is shown as `[REDACTED:NAME]`. Status codes, headers and limits are the same as for the draft preview.

`PUT /api/workspaces/[id]/project/defaults` sets or removes `defaults.environment`, server mode only, with the same `X-Micro-Eval-Member` header as the other write routes. The JSON body is `{"environment": object | null}` with the fields `isolation_level`, `trust_level`, `network_policy` and `resource_limits` (`memory_mb`, `cpu_cores`); `null`, or an object with every field empty, removes the key (and the `defaults` section when it becomes empty). The body goes to `micro-eval config set-defaults-environment` over stdin and is validated with the loader's own models, so unknown keys and invalid values are `400`. A `[REDACTED:NAME]` limit that the form sends back unchanged keeps the stored number; a placeholder with no matching stored number, or a new number equal to a declared secret value, is rejected, so a secret is never written. Everything else in `eval.yaml` stays as it is. The answer is the project draft.

All project write routes require `X-Micro-Eval-Member` and `Content-Type: application/json`. They are available only in server mode and only for writable (active) workspaces. Invalid request data returns `400`; missing workspace or entry returns `404`.

**GET /api/workspaces/[id]/trends** — Same shape as the local `/api/trends` route but scoped to this workspace's runs. Accepts `configuration_id`, `metric`, and `limit` query parameters (`limit` is capped at 200).

---

### Run Enqueue and Status

**GET /api/workspaces/[id]/runs** — List all runs for a workspace in reverse chronological order. Returns `RunRecord[]` summaries.

**POST /api/workspaces/[id]/runs/enqueue** — Enqueue a new evaluation run for this workspace. The worker picks it up and executes it serially.

Request body:

```json
{
  "expected_plan_digest": "<64-character SHA-256 hex>"
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `expected_plan_digest` | string | No | Digest from the plan preview; a changed plan is refused with `409`. The body may be empty. |

Response: `202 Accepted` with the queued job (`job_id`, `status`, `position`, and `plan_digest`). This accepts an asynchronous run; it does not mean execution has finished. The body is strict: any field other than `expected_plan_digest` (including `config_overrides` and `overrides`) returns `400 Bad Request` and nothing is enqueued.

| Status | Refusal |
|--------|---------|
| `400` | The body contains an unsupported field (such as `config_overrides` or `overrides`) or parses as something other than a JSON object (an empty or unparseable body is still treated as no digest), or `expected_plan_digest` is not a 64-character lowercase SHA-256 hex string. |
| `404` | Workspace does not exist. |
| `409` | Workspace is not active, or the current plan digest differs from `expected_plan_digest`; review a fresh preview before retrying. |
| `429` | Queue capacity from `server.json` has been reached. |
| `502` | The run plan cannot be built, including invalid task/workspace sources or an unresolved Git ref. |
| `503` | The workspace is unavailable. |

A `502` refusal with `error: "failed to build run plan"` and a `detail` field means the plan could not be built (for example an invalid workspace source or a Git `ref` that does not resolve to a commit). When the cause is a `ref` that does not resolve to a commit, the response additionally carries `reason: "invalid_git_ref"` and a fixed `hint`; the route only ever echoes this one known reason and its own constant hint, never an arbitrary backend message. `GET /api/workspaces/[id]/plan-summary` uses the same refusal shape.

**GET /api/workspaces/[id]/plan-summary** — Builds a preview using the same admission checks as enqueue and returns `{ tasks, configurations, repetitions, repetitions_uniform, total_cells, agent_commands, plan_digest }`. Plan-build refusals return `502` with an error and detail; an invalid Git ref also carries the fixed `reason` and `hint` described above. A missing workspace returns `404`, and a non-active workspace returns `409`.

Required headers: `X-Micro-Eval-Member`, `Content-Type: application/json`.

**GET /api/workspaces/[id]/runs/[runId]** — Get a completed run record within a workspace. Same shape as the local `/api/runs/[id]` route.

**GET /api/workspaces/[id]/runs/[runId]/pairwise** — Returns the blind pairwise view for a two-column run: one pair per repetition, each side rendered as `{status, cost, text, truncated}` behind opaque `left`/`right` slots with randomized positions, plus `total_pairs`, `voted_pairs`, `skipped_pairs`, and per-pair `my_vote` once voted. While any pair is unvoted (`state: "blind"`, `reveal: null`) the payload carries no column identities — no configuration ids, names, roles, subjects, or commands. Required header: `X-Micro-Eval-Member`.

**POST /api/workspaces/[id]/runs/[runId]/pairwise** — Records one member's vote as two human evaluation records (winner passes, loser fails; `same` passes both), each carrying `evaluator_meta.pairwise_vote` and a shared comment. Request body:

```json
{ "pair_id": "<opaque pair id>", "winner": "left | right | same", "comment": "optional, shared by both records",
  "left_failure_tags": ["optional"], "right_failure_tags": ["optional"] }
```

`left_failure_tags` and `right_failure_tags` follow the same tag rules as the evaluate route and are keyed by the slot the reviewer saw (never by column identity); each list is stored on the human record of the cell shown on that side. Invalid tags return `400` (or `422` with reason `invalid_failure_tags` from the backend) with a fixed message.

Refusals use fixed messages: `409` when the member already voted on the pair, `404` for an unknown run or pair, and `400` for an invalid payload. Once every pair has been voted, the GET view switches to `state: "revealed"` and includes the slot-to-configuration mapping, after which the compare page fetches the run record itself for the decision summary.

---

### Quick Compare

**POST /api/quick-compare** — Creates a quick-compare workspace from three browser inputs and enqueues it in one step (see [Quick Compare](/guide/quick-compare)). Server mode only; required headers `X-Micro-Eval-Member` and `Content-Type: application/json`. Subject ids normally come from `GET /api/subjects`, but the server does not treat listing membership as the rule: it re-resolves each id through the same root/path/symlink checks as the listing (`lookup`), so an id that a budget-truncated listing omitted can still be accepted — while `project:`-prefixed ids are always refused. Both sides "none" is refused.

```json
{ "a": "agents-user:my-skill", "b": null, "prompt": "one prompt for both sides", "repetitions": 3 }
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `a`, `b` | string \| null | Yes (both keys) | Subject id from the listing, or `null` for "nothing mounted". At least one side must carry a subject. |
| `prompt` | string | Yes | Sent verbatim to both columns; 64 KiB UTF-8 byte cap. |
| `repetitions` | `1 \| 3` | No | Defaults to `1`. Any other value returns `400`. |

Response: `201` with `{workspace_id, job_id, status: "queued", position}`. The browser follows the job with `?then=compare` so the finished job lands on the blind comparison page. Refusals: `400` (validation, with the reason), `429` (queue full — the created `workspace_id` is returned so the run can be enqueued later), `502` (plan build failure), `503` (workspace unavailable). Except for queue-full, every failure rolls the just-created workspace back.

---

### Blind Comparison Page

`/workspace/[id]/run/[runId]/compare` renders the pairwise API above for any finished two-column run (a run that is not exactly two columns shows an explanatory message with a link back to the run page). Before the reveal it offers no links to run details, review, or artifacts; after the last vote it reveals identities, shows the decision summary, and offers **Edit as full project** into the generated workspace's configuration form.

---

### Queue Routes

**GET /api/queue** — Returns a summary of the entire queue across all workspaces.

```json
{
  "running": null,
  "queued": [],
  "recent_completed": []
}
```

`running` is one job or `null`; `queued` contains jobs with 1-based `position` values;
`recent_completed` contains up to 10 `done`, `failed`, or `cancelled` jobs. A job's
`progress` is `null` or an object with `completed_cells`, `total_cells`,
`current_task`, and `current_config`. The first two are non-negative integers;
the latter two are nullable strings. Status is one of `queued`, `running`,
`done`, `failed`, or `cancelled`.

**GET /api/workspaces/[id]/jobs/[jobId]** — Get a job only when it belongs to
the requested workspace. A missing workspace, missing job, or job from another
workspace returns `404`. The workspace job page polls this route.

**GET /api/jobs/[jobId]** — Get a single job across workspaces for queue
administration. Both job routes omit the stored `plan_json`, which may contain
agent environment values.

**POST /api/jobs/[jobId]/cancel** — Request cancellation of a queued or running job. Queued jobs are cancelled immediately. Running jobs finish the current cell, then stop. Body: `{}`. Required headers: `X-Micro-Eval-Member`, `Content-Type: application/json`.

---

### Template Routes

Templates are managed via the CLI (`micro-eval template create/update/delete`) and are **read-only** through the browser API.

**GET /api/templates** — List all templates as `TemplateMeta[]`.

**GET /api/templates/[id]** — Get a single template's metadata. Does not return the template file contents; use the CLI to inspect files.

---

### Subject Routes

**GET /api/subjects** — Returns the read-only selectable-subject listing for the Team Server. Server mode only (a local-only UI answers `404`); no `X-Micro-Eval-Member` header is required for this GET. The response is never cached (`Cache-Control: no-store`) and contains no absolute host paths.

```json
{
  "schema_version": "1.0",
  "roots": [
    { "alias": "claude-user", "available": true, "subject_count": 1, "truncated": false },
    { "alias": "agents-user", "available": true, "subject_count": 1, "truncated": false },
    { "alias": "codex-user", "available": false, "subject_count": 0, "truncated": false }
  ],
  "subjects": [
    { "id": "claude-user:review-helper", "alias": "claude-user", "relative_path": "review-helper",
      "name": "review-helper", "version": "1.2", "digest": "<64 hex>" },
    { "id": "agents-user:dbs-foo", "alias": "agents-user", "relative_path": "dbs-foo",
      "name": "dbs-foo", "version": null, "digest": "<64 hex>" }
  ],
  "skipped": [
    { "alias": "claude-user", "relative_path": "dbs-foo", "reason": "symlink" }
  ],
  "skipped_truncated": false,
  "truncated": false
}
```

Every `subjects` entry has exactly six fields (`id` is `<alias>:<relative_path>`; `digest` is the content digest, identical for the same skill referenced from different roots). `skipped` lists visible-but-not-selectable entries (symlinks, reserved names, oversized or unreadable candidates) with their own location and a reason — never a symlink target — capped at 500 entries with `skipped_truncated` set when more were dropped. Names matched by a declared secret are redacted (reason `redacted`) and unselectable; directory names the schema cannot carry are replaced by a fixed `<invalid-name>` placeholder so a single bad name never fails the listing. A registered root whose directory is missing answers with `available: false` and an empty list, still `200`. Failures answer `502` with a sanitized `error` message.

**GET /api/harnesses** — Returns the read-only harness catalog (the output of `micro-eval harness list --format json`: `schema_version` and `harnesses`, each with its parameter table). Available in local and server mode; no member header is required. Failures answer `502` with a fixed, sanitized message.

**GET /api/quick-compare/limits** — Returns the tool tier cap the server was started with (`micro-eval serve --quick-compare-max-tools`, default `edit`). Server mode only (otherwise `404`); never cached (`Cache-Control: no-store`). The body is exactly `{ "schema_version": "1.0", "max_tools": "edit" | "web" | "shell" }` and exposes nothing else from the server configuration. A failed read answers `502` with the fixed message `quick compare limits unavailable`.

---

### Server Status

**GET /api/server/status** — Returns basic server health information.

```json
{
  "server_mode": true,
  "configured": true,
  "workspace_count": 3,
  "template_count": 1,
  "queue": {
    "queued": 2,
    "running": 1
  },
  "ui_version": "0.6.0"
}
```
