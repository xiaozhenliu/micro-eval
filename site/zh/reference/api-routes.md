# API 路由

micro-eval Web UI 由本地 Next.js 开发服务器提供服务。所有 API 路由均从磁盘上的 `.micro-eval/` JSON 文件读取数据——没有远程服务器、没有数据库连接、也没有认证层。API 严格仅限本地使用。在**服务器模式**（`micro-eval serve`）下，还会开放额外的 workspace 作用域路由和队列管理路由——详见下方的[服务器模式 API 路由](#服务器模式-api-路由)。

::: tip 启动服务器
```bash
uv run micro-eval ui
# 服务器启动于 http://localhost:3000
```
以下所有路由均相对于 `http://localhost:3000`。
:::

## 概览

| 方法 | 路由 | 用途 |
|--------|-------|---------|
| `GET` | `/api/runs` | 列出所有 run 记录 |
| `GET` | `/api/runs/[id]` | 获取单个 run 的完整详情 |
| `GET` | `/api/runs/[id]/cells/[cellId]` | 获取单个 cell 结果 |
| `POST` | `/api/runs/[id]/cells/[cellId]/evaluate` | 追加人工评分 |
| `GET` | `/api/runs/[id]/cells/[cellId]/trace` | 获取 cell 的 trace 数据 |
| `GET` | `/api/runs/[id]/artifacts` | 列出某次 run 的所有 artifact |
| `GET` | `/api/trends` | 查询跨 run 的趋势数据 |

---

## GET /api/runs

列出 `.micro-eval/runs/` 中的所有 run 记录。每条记录从其对应的 `run.json` 文件加载。结果按时间倒序返回（最新的在前）。

**响应：** `RunRecord[]`

```bash
curl http://localhost:3000/api/runs
```

**响应示例：**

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

**decision 取值：** `improved` | `regressed` | `mixed` | `inconclusive` | `not_comparable` | `needs_human_review`

---

## GET /api/runs/[id]

获取单个 run 的完整详情，包括所有 cell 结果、artifact、证据和评分。此端点读取并合并 `.micro-eval/runs/<id>/` 下的所有文件。

**路径参数：**

| 参数 | 类型 | 描述 |
|-----------|------|-------------|
| `id` | string | Run ID（例如 `run_20260614_171843`） |

**响应：** 包含嵌入结果的完整 `RunRecord`。

```bash
curl http://localhost:3000/api/runs/run_20260614_171843
```

**响应示例：**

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

::: warning 大型 run
包含大量 cell 和大型 artifact 的 run 可能产生体积可观的 JSON 响应。UI 会对结果矩阵的展示进行分页，但此端点始终返回完整负载。在脚本中使用时，建议改用 `/api/runs/[id]/cells/[cellId]` 逐个获取 cell。
:::

---

## GET /api/runs/[id]/cells/[cellId]

获取单个 cell 结果。Cell ID 编码了其在 run 矩阵中的坐标。

**路径参数：**

| 参数 | 类型 | 描述 |
|-----------|------|-------------|
| `id` | string | Run ID |
| `cellId` | string | 格式为 `<task_id>__<config_id>__<rep_index>` 的 Cell ID |

**响应：** `CellResult`

```bash
curl http://localhost:3000/api/runs/run_20260614_171843/cells/refactor__sonnet-skill-v1__0
```

**响应示例：**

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

**Cell status 取值：**

| 状态 | 含义 |
|--------|---------|
| `pass` | 所有预期均通过 |
| `fail` | 一个或多个预期未通过 |
| `error` | 环境准备失败、agent 崩溃，或在执行预期校验之前超时 |
| `skipped` | Cell 未被执行（例如触发了 `stop_on_cell_error`） |

---

## POST /api/runs/[id]/cells/[cellId]/evaluate

向 cell 追加人工评分和评论。这是 API 中唯一的写入端点——其他所有路由均为只读。

**路径参数：**

| 参数 | 类型 | 描述 |
|-----------|------|-------------|
| `id` | string | Run ID |
| `cellId` | string | Cell ID |

**请求体：**

```json
{
  "score": 8,
  "comment": "Output is correct but could be more concise.",
  "evaluator": "alice",
  "failure_tags": ["wrong-format"]
}
```

| 字段 | 类型 | 必填 | 描述 |
|-------|------|----------|-------------|
| `score` | number (0–10) | 是 | 人工质量评分 |
| `comment` | string | 是 | 自由文本标注 |
| `evaluator` | string | 否 | 评分者标识；默认为 `"human"` |
| `failure_tags` | string[] | 否 | 失败标签，每个匹配 `^[a-z0-9][a-z0-9_-]{0,39}$`，最多 10 个不同标签（重复项去掉，顺序保留）。默认 `[]`。标签不合格或超过 10 个返回 `400`，且不回显标签。 |

**副作用：**

1. 将评分条目写入 `.micro-eval/runs/<id>/cells/<cellId>/evaluation.json`
2. 重新计算该 run 的 `decision.json`，可能更新整体决策状态

**响应：** 更新后的 `EvaluationResult`

```bash
curl -X POST http://localhost:3000/api/runs/run_20260614_171843/cells/refactor__sonnet-skill-v1__0/evaluate \
  -H "Content-Type: application/json" \
  -d '{"score": 8, "comment": "Output is correct but could be more concise.", "evaluator": "alice"}'
```

**响应示例：**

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

::: tip 决策状态发生变化时
如果新的人工评分导致整体 run 决策发生变化（例如，原本为 `inconclusive` 的 cell 在有了足够多的标注后达到 `improved`），响应中会包含 `decision_updated: true` 以及更新后的 `new_decision_status`。刷新 run 视图即可查看更新后的矩阵。
:::

::: warning 无认证机制
此端点写入磁盘时不进行任何认证校验。它仅为单用户本地使用而设计。请勿将 micro-eval UI 服务器暴露在公共网络接口上。
:::

---

## GET /api/runs/[id]/cells/[cellId]/trace

获取 cell 的 trace 数据。trace 引用从 cell 的 `trace_ref` 清单条目中解析，该条目在执行时由 Langfuse 集成记录。

**路径参数：**

| 参数 | 类型 | 描述 |
|-----------|------|-------------|
| `id` | string | Run ID |
| `cellId` | string | Cell ID |

**响应：** 带摘要的 `TraceRef`

```bash
curl http://localhost:3000/api/runs/run_20260614_171843/cells/refactor__sonnet-skill-v1__0/trace
```

**响应示例（trace 可用）：**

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

**响应示例（未配置 trace）：**

```json
{
  "cell_id": "refactor__sonnet-skill-v1__0",
  "trace_id": null,
  "langfuse_url": null,
  "summary": null,
  "reason": "Langfuse credentials not configured at run time"
}
```

::: tip 配置 Langfuse
trace 数据在执行时捕获，而非按需获取。要查看 trace，请在执行 `micro-eval run` 前设置 `LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY`（以 `LANGFUSE_SECRET_KEY` 传入）和 `LANGFUSE_HOST`。详见[执行 → Trace 捕获](/zh/guide/execution#step-6-trace-capture-optional)。
:::

---

## GET /api/runs/[id]/artifacts

列出某次 run 的所有 artifact。artifact 引用从 `.micro-eval/runs/<id>/artifacts/manifest.json` 的 artifact 清单中读取。实际 artifact 内容通过每个 `ArtifactRef` 中的静态文件路径单独提供。

**路径参数：**

| 参数 | 类型 | 描述 |
|-----------|------|-------------|
| `id` | string | Run ID |

**响应：** `ArtifactRef[]`，已过滤至该 run 边界内的 artifact。

```bash
curl http://localhost:3000/api/runs/run_20260614_171843/artifacts
```

**响应示例：**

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

**ArtifactRef 字段：**

| 字段 | 类型 | 描述 |
|-------|------|-------------|
| `artifact_id` | string | run 内的稳定 artifact 标识符 |
| `cell_id` | string | 产生此 artifact 的 cell |
| `name` | string | 相对于 workspace 根目录的原始路径 |
| `content_type` | string | MIME 类型，根据扩展名推断 |
| `size_bytes` | number | 捕获时的文件大小 |
| `digest` | string | SHA-256 内容摘要 |
| `static_path` | string \| null | 获取 artifact 内容的 URL 路径；未存储时为 `null` |
| `truncated` | boolean | 内容超过 `max_artifact_bytes` 时为 `true` |
| `warning` | string \| null | 边界违规或内容缺失的可读说明 |

::: warning 带警告的 artifact
当 `truncated` 为 `true` 或 `warning` 非空时，`static_path` 将为 `null`——没有内容可供访问。若您拥有原始文件，digest 仍会被记录以供完整性校验。如需在后续 run 中捕获更大的 artifact，请在 `eval.yaml` 中增大 `run.guardrails.max_artifact_bytes`。
:::

---

## GET /api/trends

从 SQLite 索引（`.micro-eval/index.db`）查询跨 run 趋势数据。断点按维度判断：同一 configuration 的相邻两次 run 之间，只要某个维度摘要（`harness`、`model`、`params`、`subject`、`environment`）变了就出现断点；`repetitions` 这类不属于任何维度的设置不会产生断点。

**查询参数：**

| 参数 | 类型 | 必填 | 默认值 | 描述 |
|-----------|------|----------|---------|-------------|
| `configuration_id` | string | 否 | *(所有 configuration)* | 要查询的 configuration ID；省略时为每个 configuration 各返回一个序列 |
| `metric` | string | 否 | `pass_rate` | `pass_rate`、`mean_latency_ms` 或 `total_cost_amount` |
| `limit` | number | 否 | `50` | 每个序列返回的最大数据点数量 |

**响应：** 一个带断点标注的趋势序列（或它们组成的数组）。

```bash
curl "http://localhost:3000/api/trends?configuration_id=sonnet-skill-v2"
```

**响应示例：**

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

**响应字段：**

| 字段 | 类型 | 描述 |
|-------|------|-------------|
| `configuration_id` | string | 被查询的 configuration ID |
| `metric` | string | `value` 所用的指标 |
| `points[].run_id` / `created_at` | string | Run 标识符与创建时间 |
| `points[].value` | number 或 null | 该 run 的指标值 |
| `points[].verdict` / `confidence` | string 或 null | 该 run 的结论 |
| `points[].drift_break` | boolean | 与前一个点相比某个维度变了为 true（`legacy` 时为整个 run 的哈希变了） |
| `points[].drift_basis` | string 或 null | `dimension`：两次 run 都有维度摘要；`legacy`：其中一次早于维度摘要，改为比较整个 run 的配置哈希；首个点为 `null` |
| `points[].previous_run_id` | string 或 null | 与该点比较的上一次 run |
| `points[].drift_dimensions` | array | 每个变化维度的 `{dimension, previous_digest, current_digest}`（`legacy` 时为空） |
| `drift_count` | number | 断点数量 |
| `breakpoints` | array | `drift_break` 为 true 的点：`run_id`、`previous_run_id`、`created_at`、`basis`、`dimensions` |
| `dimension_breakpoints` | object | 维度名到该维度发生变化的 run id 列表 |

::: warning 跨断点比较
断点两侧的数据点属于不同的有效 configuration。不要对跨越断点的通过率变化得出结论。详见[趋势分析 → 漂移感知断点](/zh/guide/trend-analysis#drift-aware-breakpoints)。
:::

::: tip 重建索引
`/api/trends` 路由从 SQLite 索引读取数据。若索引缺失或过期，请重建：
```bash
uv run micro-eval index import-json
```
:::

---

## 错误响应

所有路由均返回标准 HTTP 错误码。错误响应体始终包含 `detail` 字段。

```json
{
  "error": "not_found",
  "detail": "Run run_20260601_000000 not found in .micro-eval/runs/"
}
```

| 状态码 | 触发条件 |
|--------|-----------|
| `400 Bad Request` | 缺少必填查询参数；请求体 schema 不合法 |
| `404 Not Found` | Run ID 或 Cell ID 在磁盘上不存在 |
| `409 Conflict` | 检测到并发写入（例如对同一 cell 同时发起两次 evaluate 调用） |
| `422 Unprocessable Entity` | 请求体通过 JSON 解析但字段验证失败 |
| `500 Internal Server Error` | 磁盘读取错误、JSON 损坏或索引故障 |

::: danger run 文件损坏
若 `run.json` 或 `plan.json` 被截断或格式损坏（例如写入过程中发生崩溃），该 run 的所有路由均会返回 `500`。其他 run 不受影响。请直接检查该文件，必要时将其删除——在执行 `micro-eval index import-json` 之前，索引条目将保持过期状态。
:::

---

## 纯本地设计

该 API 没有认证、没有限流、也没有 CORS 头。它仅供 `micro-eval ui` 命令打开的浏览器标签页在 `localhost` 上使用。

::: danger 请勿暴露至网络
不要将 Next.js 服务器绑定到 `0.0.0.0`，也不要通过面向公网的服务器对其进行反向代理。写入端点（`POST /evaluate`）没有任何访问控制，且 `.micro-eval/` 中的 run 数据可能包含在 artifact 捕获前未被完全脱敏的敏感 agent 输出或密钥。
:::

## 相关页面

- [趋势分析](/zh/guide/trend-analysis) — SQLite 索引与漂移断点的工作原理
- [评分](/zh/guide/evaluation) — 三层评分流水线（确定性校验 → LLM judge → 人工）
- [安全模型](/zh/guide/security) — 密钥脱敏、workspace 边界与子进程隔离
- [Web UI](/zh/reference/web-ui) — 消费这些路由的浏览器界面

---

## 服务器模式 API 路由

以下路由仅在运行 `micro-eval serve` 时可用。在本地模式（`micro-eval ui`）下访问这些路由会返回 `404`。

::: warning 仅限内网
服务器模式路由**没有认证机制**。身份通过 `X-Micro-Eval-Member` HTTP 请求头自我申报，仅用于归因，不作为访问控制依据。请仅在受信的私有网络中部署。
:::

::: info 注意事项
- **服务器模式路由在非服务器模式下运行时返回 404。**
- **所有写入路由均需要 `X-Micro-Eval-Member` 请求头和 `Content-Type: application/json`。**
:::

### 概览

| 方法 | 路由 | 用途 |
|--------|-------|---------|
| `GET` | `/api/workspaces` | 列出所有 workspace |
| `POST` | `/api/workspaces` | 创建新 workspace |
| `GET` | `/api/workspaces/[id]` | 获取 workspace 元数据 |
| `PATCH` | `/api/workspaces/[id]` | 更新 workspace 元数据 |
| `DELETE` | `/api/workspaces/[id]` | 删除 workspace |
| `GET` | `/api/workspaces/[id]/runs` | 列出 workspace 内的 run |
| `POST` | `/api/workspaces/[id]/runs/enqueue` | 入队新的运行任务 |
| `GET` | `/api/workspaces/[id]/runs/[runId]` | 获取 workspace 内的某次 run |
| `GET` | `/api/workspaces/[id]/config` | 获取 workspace 的 eval.yaml |
| `PUT` | `/api/workspaces/[id]/config` | 替换 workspace 的 eval.yaml |
| `GET` | `/api/workspaces/[id]/project` | 读取可编辑的配置、任务和校验问题 |
| `PUT` | `/api/workspaces/[id]/project/configurations` | 创建或更新 configuration |
| `DELETE` | `/api/workspaces/[id]/project/configurations/[configId]` | 删除 configuration |
| `POST` | `/api/workspaces/[id]/project/preview` | 预览配置草稿，不保存 |
| `PUT` | `/api/workspaces/[id]/project/defaults` | 设置或删除项目级 `defaults.environment` |
| `POST` | `/api/workspaces/[id]/project/preview-column` | 预览已存的 eval.yaml 替换一列后的结果 |
| `PUT` | `/api/workspaces/[id]/project/tasks` | 创建或更新 task |
| `DELETE` | `/api/workspaces/[id]/project/tasks/[taskId]` | 删除 task |
| `DELETE` | `/api/workspaces/[id]/project/tasks?path=...` | 按路径删除无法解析的 task 文件 |
| `GET` | `/api/workspaces/[id]/plan-summary` | 预览运行计划和准入 digest |
| `GET` | `/api/workspaces/[id]/trends` | 查询 workspace 作用域的趋势数据 |
| `GET` | `/api/workspaces/[id]/jobs/[jobId]` | 查询属于该 workspace 的 job |
| `GET` | `/api/queue` | 获取队列面板摘要 |
| `GET` | `/api/jobs/[jobId]` | 跨 workspace 查询 job，供队列管理使用 |
| `POST` | `/api/jobs/[jobId]/cancel` | 取消排队或运行中的任务 |
| `GET` | `/api/templates` | 列出所有模板 |
| `GET` | `/api/templates/[id]` | 获取单个模板 |
| `GET` | `/api/server/status` | 服务器健康状态和进程信息 |

---

### Workspace 路由

**GET /api/workspaces** — 返回 `WorkspaceMeta` 对象列表，按 `last_run_at` 倒序排列。默认不包含已归档的 workspace；传入 `?include_archived=true` 可包含它们。

**POST /api/workspaces** — 创建新 workspace。请求体字段：`name`（必填）、`owner`（必填）、`template_id`、`description`。返回创建的 `WorkspaceMeta`。

**GET /api/workspaces/[id]** — 获取单个 workspace 的完整元数据。

**PATCH /api/workspaces/[id]** — 更新 `name`、`description` 或 `status`（`active` | `archived`）。返回更新后的 `WorkspaceMeta`。

**DELETE /api/workspaces/[id]** — 删除 workspace 及其所有关联的 run 数据，返回 `204 No Content`。此操作不可恢复。

**GET /api/workspaces/[id]/config** — 返回 JSON `{ "content": "...", "redacted": boolean }`。YAML 中已声明的 secret 值会在到达浏览器前被替换。**PUT** 用于替换原始 YAML；请求体为 `{ "content": "..." }`。文件最大 1 MiB，写入前会先校验。保存时需要标准写入请求头。

### 项目配置与任务路由

这些路由为 workspace 的 Config 表单提供数据。`GET /api/workspaces/[id]/project` 返回项目 draft，包含 `schema_version`、`project_name`、`description`、`configurations`、`configuration_errors`、`tasks` 和 `warnings`。每个 task 条目包含相对于 workspace 的 `path`、解析出的 `task`（或 `null`）以及 `error`（或 `null`）。

`PUT /api/workspaces/[id]/project/configurations` 按 `id` 创建或更新一个 configuration；JSON 请求体包含 `id`、`name`、`agent`，以及可选的 `repetitions`、`role`、`skills_profile`、`parameters`、`subject`、`harness`、`model`、`params`、`environment` 和 `mount`。非 custom 的 `harness` 列不写 `agent.command`、`input_mode` 和 `output_mode`，由 Python 派生。`DELETE /api/workspaces/[id]/project/configurations/[configId]` 删除指定 configuration。两者均返回更新后的项目 draft。

`PUT /api/workspaces/[id]/project/tasks` 按 `id` 创建或更新一个 task；JSON 请求体为 task 对象（包含 `name`、`input_payload`，以及可选的 task、expectation 和 workspace 字段）。`DELETE /api/workspaces/[id]/project/tasks/[taskId]` 按 ID 删除 task。两者均返回更新后的项目 draft。若 task 文件无法解析、没有可用 ID，可使用 `DELETE /api/workspaces/[id]/project/tasks?path=tasks/<file>.yaml` 删除；路径必须是安全的 workspace 相对 task 路径。

`POST /api/workspaces/[id]/project/preview` 预览一份配置草稿，不保存。JSON 请求体是 JSON 形式的 `eval.yaml` 文档（含 `configurations[]`，不超过 1 MiB，更大的请求返回 `413`）。路由以 argv 列表（不经 shell）启动 `micro-eval config preview`，草稿只经 stdin 传入，超时 20 秒（超时返回 `504`）。成功返回 `200` 和 CLI 的结果，包含 `valid`、`errors`（`{path, message}`，例如 `configurations[1].params`）、`warnings`、`baseline_id`，以及每列脱敏后的派生 `argv` 和相对 baseline 列的 `differing_dimensions`。草稿有错误时仍是 `200`，`valid` 为 `false`。预览失败映射为 `400`、`404` 或 `502`；结果与 schema 不符时返回 `502` 和固定信息。仅服务器模式；需要 `Content-Type: application/json` 与 `X-Micro-Eval-Member`；对已归档 workspace 也可用（不写任何内容）；响应中不会出现任何已声明的 secret 值。

`POST /api/workspaces/[id]/project/preview-column` 是组件表单使用的预览。JSON 请求体是 `{"editing_id": string | null, "configuration"?: object, "defaults_environment"?: object | null}`（不超过 1 MiB）：只含被编辑的那一列，`editing_id` 是它要替换的已存列的 id（新列为 `null`）。省略 `configuration` 时按已存的各列预览；`defaults_environment` 用来预览尚未保存的项目级 environment（`null` 表示预览删除它），对所有列生效。路由启动 `micro-eval config preview --column`，由它按保存时的方式用已存文件拼出替换后的 `eval.yaml`（项目级设置保持已存值，原样发回的 `[REDACTED:NAME]` env 值换成已存值）再预览，所以项目设置和 secret 值都不经过浏览器。响应与草稿预览相同，另加 `edited_index`（被编辑列的位置；无法拼出文档时为 `-1`，例如表单不能编辑的旧布局或 `matrix:` 项目，会报一条文档级错误）和 `configuration_ids`（已存各列按顺序的 `id`，读不出的项为 `null`）。响应里每一列还有 `environment` 对象，含 `isolation_level`、`trust_level`、`network_policy`、`resource_limits`，每项是 `{value, source, varies_by_task}`：有效值与它来自哪一层（`column`、`defaults`、`task` 或 `builtin`），由运行计划用的同一套查找得出。等于已声明 secret 值的限制数字显示为 `[REDACTED:NAME]`。状态码、请求头和上限与草稿预览相同。

`PUT /api/workspaces/[id]/project/defaults` 设置或删除 `defaults.environment`，仅 server 模式，请求头要求与其他写路由相同（`X-Micro-Eval-Member`）。JSON 请求体是 `{"environment": object | null}`，字段为 `isolation_level`、`trust_level`、`network_policy` 与 `resource_limits`（`memory_mb`、`cpu_cores`）；`null` 或所有字段都为空的对象表示删除该键（删空后 `defaults` 段也一并删除）。请求体经 stdin 交给 `micro-eval config set-defaults-environment`，用 loader 自己的模型校验，所以未知键和非法值返回 `400`。表单原样发回的 `[REDACTED:NAME]` 限制保持已存数字；没有对应已存数字的占位符、或等于已声明 secret 值的新数字会被拒绝，secret 不会被写入。`eval.yaml` 的其他内容保持不变。响应是项目草稿。

所有项目写入路由都需要 `X-Micro-Eval-Member` 和 `Content-Type: application/json`。这些路由仅在服务器模式和可写（active）workspace 中可用。无效请求数据返回 `400`；workspace 或条目不存在时返回 `404`。

**GET /api/workspaces/[id]/trends** — 与本地 `/api/trends` 路由格式相同，但仅限于该 workspace 的 run。支持 `configuration_id`、`metric`、`limit` 查询参数（`limit` 上限 200）。

---

### 运行入队与状态

**GET /api/workspaces/[id]/runs** — 列出 workspace 内的所有 run，按时间倒序排列，返回 `RunRecord[]` 摘要。

**POST /api/workspaces/[id]/runs/enqueue** — 为该 workspace 入队新的评测运行。worker 会串行取出并执行。

请求体：

```json
{
  "expected_plan_digest": "<64-character SHA-256 hex>"
}
```

| 字段 | 类型 | 必填 | 描述 |
|------|------|------|------|
| `expected_plan_digest` | string | 否 | 计划预览的 digest；计划变化时返回 `409`。请求体可以为空。 |

响应：`202 Accepted`，返回已入队的 job（`job_id`、`status`、`position`、`plan_digest`）。这表示异步接受，不代表运行已经完成。请求体为严格模式：包含 `expected_plan_digest` 以外的任何字段（含 `config_overrides`、`overrides`）都返回 `400 Bad Request`，不会入队。

| 状态码 | 拒绝原因 |
|--------|---------|
| `400` | 请求体包含不支持的字段（如 `config_overrides`、`overrides`）或成功解析后不是 JSON 对象（空请求体或无法解析的请求体仍按无 digest 处理），或 `expected_plan_digest` 不是 64 位小写 SHA-256 十六进制字符串。 |
| `404` | workspace 不存在。 |
| `409` | workspace 不处于 active 状态，或当前计划 digest 与 `expected_plan_digest` 不同；请先检查新的预览再重试。 |
| `429` | 已达到 `server.json` 中配置的队列容量。 |
| `502` | 无法构建运行计划，包括 task/workspace 源无效或 Git ref 无法解析。 |
| `503` | workspace 不可用。 |

返回 `502` 且 `error: "failed to build run plan"` 带 `detail` 字段时，表示计划无法构建（例如 workspace 源无效，或 Git `ref` 无法解析为 commit）。当原因是 `ref` 无法解析为 commit 时，响应额外携带 `reason: "invalid_git_ref"` 和固定 `hint`；route 只会对这一个已知 reason 回显自己的常量提示，绝不透传任意后端消息。`GET /api/workspaces/[id]/plan-summary` 使用相同的拒绝结构。

**GET /api/workspaces/[id]/plan-summary** — 使用与入队相同的准入检查构建预览，返回 `{ tasks, configurations, repetitions, repetitions_uniform, total_cells, agent_commands, plan_digest }`。计划构建失败时返回带 error 和 detail 的 `502`；Git ref 无效时还会返回上述固定 `reason` 和 `hint`。workspace 不存在时返回 `404`，不处于 active 状态时返回 `409`。

必填请求头：`X-Micro-Eval-Member`、`Content-Type: application/json`。

**GET /api/workspaces/[id]/runs/[runId]** — 获取 workspace 内已完成的某次 run 记录。格式与本地 `/api/runs/[id]` 路由相同。

**GET /api/workspaces/[id]/runs/[runId]/pairwise** — 返回两列 run 的盲评视图：每个重复一对，两侧以不透明的 `left`/`right` 槽位呈现 `{status, cost, text, truncated}`，左右位置随机；另含 `total_pairs`、`voted_pairs`、`skipped_pairs`，以及已投票对的 `my_vote`。只要还有 pair 未投（`state: "blind"`、`reveal: null`），载荷就不含任何列身份——没有 configuration id、名称、角色、subject 或命令。必填请求头：`X-Micro-Eval-Member`。

**POST /api/workspaces/[id]/runs/[runId]/pairwise** — 把一位成员的投票落成两条人工评分记录（胜者 pass、败者 fail；`same` 两条都 pass），每条都带 `evaluator_meta.pairwise_vote` 和共享的 comment。请求体：

```json
{ "pair_id": "<不透明的 pair id>", "winner": "left | right | same", "comment": "可选，两条记录共享",
  "left_failure_tags": ["可选"], "right_failure_tags": ["可选"] }
```

`left_failure_tags` 与 `right_failure_tags` 的规则同 evaluate 路由，按评审者看到的槽位（而不是列身份）区分；每个列表写入该侧所示 cell 的人工评分。标签不合格返回 `400`（后端拒绝时为 `422`，原因 `invalid_failure_tags`），文案固定。

拒绝时使用固定文案：该成员已投过该对返回 `409`；run 或 pair 不存在返回 `404`；载荷非法返回 `400`。全部 pair 投完后，GET 视图切换为 `state: "revealed"` 并包含槽位到 configuration 的映射，此后并排页自行获取 run 记录以展示 decision 摘要。

---

### 快速比较

**POST /api/quick-compare** — 用三个浏览器输入一步创建快速比较 workspace 并入队（见[快速比较](/zh/guide/quick-compare)）。仅服务器模式；必填请求头 `X-Micro-Eval-Member` 与 `Content-Type: application/json`。subject id 通常取自 `GET /api/subjects`，但服务端并不以“在列表中”为准：它把每个 id 按与列表相同的 root/路径/软链检查重新解析（`lookup`），因此被预算截断而未列入列表的有效 id 仍可能被接受；`project:` 前缀的 id 则一律拒绝。两侧都不挂同样会被拒绝。

```json
{ "a": "agents-user:my-skill", "b": null, "prompt": "发给两侧的同一个 prompt", "repetitions": 3 }
```

| 字段 | 类型 | 必填 | 描述 |
|-------|------|----------|-------------|
| `a`、`b` | string \| null | 是（两个键都要） | 列表中的 subject id，或 `null` 表示"不挂载"。至少一侧要挂 subject。 |
| `prompt` | string | 是 | 原样发给两列；UTF-8 字节上限 64 KiB。 |
| `repetitions` | `1 \| 3` | 否 | 默认 `1`。其他值返回 `400`。 |

响应：`201`，含 `{workspace_id, job_id, status: "queued", position}`。浏览器以 `?then=compare` 跟随 job，使完成的 job 直接进入盲评页。拒绝：`400`（校验失败，附原因）、`429`（队列已满——响应会带回已创建的 `workspace_id`，供稍后手动入队）、`502`（plan 构建失败）、`503`（workspace 不可用）。除队列已满外，其余失败都会回滚刚创建的 workspace。

---

### 盲评页

`/workspace/[id]/run/[runId]/compare` 基于上述 pairwise API 渲染任意已完成的两列 run（不是恰好两列的 run 会显示说明信息并链接回 run 页）。揭示之前不提供任何通往运行详情、评审或 artifact 的链接；最后一票投完后揭示身份、展示 decision 摘要，并提供 **Edit as full project** 进入所生成 workspace 的配置表单。

---

### 队列路由

**GET /api/queue** — 返回跨所有 workspace 的整体队列摘要。

```json
{
  "running": null,
  "queued": [],
  "recent_completed": []
}
```

`running` 为一个 job 或 `null`；`queued` 中的 job 带有从 1 开始的 `position`；
`recent_completed` 最多包含 10 个 `done`、`failed` 或 `cancelled` job。job 的
`progress` 是 `null` 或包含 `completed_cells`、`total_cells`、`current_task`、
`current_config` 的对象。前两个字段是非负整数，后两个是可为 `null` 的字符串。
状态只允许 `queued`、`running`、`done`、`failed`、`cancelled`。

**GET /api/workspaces/[id]/jobs/[jobId]** — 仅在 job 属于指定 workspace 时返回。
workspace 不存在、job 不存在或属于其他 workspace 时返回 `404`。workspace 的 job
页面轮询此路由。

**GET /api/jobs/[jobId]** — 跨 workspace 查询单个 job，供队列管理使用。两个 job
查询路由均不返回存储的 `plan_json`，其中可能含有 agent 环境变量值。

**POST /api/jobs/[jobId]/cancel** — 请求取消排队或运行中的任务。排队中的任务立即取消；运行中的任务完成当前 cell 后停止。请求体：`{}`。必填请求头：`X-Micro-Eval-Member`、`Content-Type: application/json`。

---

### 模板路由

模板通过 CLI（`micro-eval template create/update/delete`）管理，通过浏览器 API 为**只读**。

**GET /api/templates** — 以 `TemplateMeta[]` 形式列出所有模板。

**GET /api/templates/[id]** — 获取单个模板的元数据。不返回模板文件内容；如需检查文件，请使用 CLI。

---

### Subject 路由

**GET /api/subjects** — 返回 Team Server 只读的可选 subject 列表。仅服务器模式可用（本地 `micro-eval ui` 模式返回 `404`）；该 GET 不要求 `X-Micro-Eval-Member` 头。响应永不缓存（`Cache-Control: no-store`），且不含绝对主机路径。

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
      "name": "review-helper", "version": "1.2", "digest": "<64 位 hex>" },
    { "id": "agents-user:dbs-foo", "alias": "agents-user", "relative_path": "dbs-foo",
      "name": "dbs-foo", "version": null, "digest": "<64 位 hex>" }
  ],
  "skipped": [
    { "alias": "claude-user", "relative_path": "dbs-foo", "reason": "symlink" }
  ],
  "skipped_truncated": false,
  "truncated": false
}
```

`subjects` 中每个条目只有六个字段（`id` 为 `<alias>:<relative_path>`；`digest` 为内容摘要，同一 skill 从不同 root 引用时相同）。`skipped` 列出可见但不可选的条目（软链、保留名、超大或不可读的候选），只带自身位置与原因——永不输出软链目标——上限 500 条，超出时置 `skipped_truncated`。命中已声明 secret 的名称会被脱敏（原因 `redacted`）且不可选；schema 无法承载的目录名替换为固定占位符 `<invalid-name>`，单个坏名字不会使整个列表失败。登记的 root 目录缺失时返回 `available: false` 和空列表，状态码仍为 `200`。失败时返回 `502` 和脱敏后的 `error` 消息。

**GET /api/harnesses** — 返回只读的 harness 目录（即 `micro-eval harness list --format json` 的输出：`schema_version` 与 `harnesses`，每项带参数表）。本地与服务器模式均可用，不要求成员请求头。失败返回 `502` 与固定的脱敏信息。

**GET /api/quick-compare/limits** — 返回服务器启动时设定的工具权限档位上限（`micro-eval serve --quick-compare-max-tools`，默认 `edit`）。仅服务器模式可用（否则 `404`）；响应永不缓存（`Cache-Control: no-store`）。响应体恰为 `{ "schema_version": "1.0", "max_tools": "edit" | "web" | "shell" }`，不暴露服务器配置的其他内容。读取失败返回 `502`，固定信息 `quick compare limits unavailable`。

---

### 服务器状态

**GET /api/server/status** — 返回基本的服务器健康信息。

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
  "ui_version": "0.6.2"
}
```
