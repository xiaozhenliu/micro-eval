# 执行

::: tip 你在决策循环中的位置  
**Run** 将 Tasks × Configurations × Repetitions 展开为 **Cell** 矩阵，执行后产出 **ResultMatrix**。
参见[设计系统](/zh/guide/design-system#the-decision-loop)了解完整流水线。
:::

micro-eval 通过将声明式配置展开为隔离运行的矩阵、并发执行每个单元格并收集结构化结果来评测 agent。本页详细说明该流水线的工作原理——从 YAML 到 `ResultMatrix`。

## 执行流水线概览

当你运行 `micro-eval run` 时，引擎按顺序执行以下阶段：

1. **解析与验证** — 加载 `eval.yaml` 并验证其 schema
2. **矩阵展开** — 将 `Tasks × Configurations × Repetitions` 分解为独立的单元格
3. **计划记录** — 在任何单元格执行之前，将运行计划写入 `.micro-eval/runs/<run-id>/plan.json`
4. **并发执行** — 并行运行单元格，最多同时执行 `guardrails.max_concurrency` 个
5. **单元格生命周期** — 准备工作区 → 运行 agent → 捕获输出 → 验证 → 评分 → 清理
6. **结果聚合** — 写入 `ResultMatrix` 并计算决策

## 矩阵展开

`RunPlan` 是每个任务、每个配置和每个重复索引的笛卡尔积：

```
Cells = Tasks × Configurations × range(repetitions)
```

例如，三个任务、两个配置和两次重复产生 **12 个单元格**：

```yaml{4,8,11}
tasks:
  - id: refactor
  - id: add-tests
  - id: fix-bug

configurations:
  - id: sonnet-skill-v1
  - id: sonnet-skill-v2

# repetitions is set per configuration:
# configurations[].repetitions: 2
```

每个单元格携带一个稳定的标识——`(task_id, config_id, rep_index)`——在执行开始前记录在 `plan.json` 中。这意味着中断运行的部分结果始终可追溯。

## 执行顺序

默认情况下，单元格按**确定性顺序**执行：任务按声明顺序迭代，然后是配置，再是重复次数。这使得连续运行可以直接对比。

当你需要消除排序效应时——例如，怀疑顺序写入工作区会影响后续单元格——可启用随机化：

```yaml{2}
guardrails:
  randomize_execution_order: true
  # execution_seed is auto-generated and recorded in plan.json
```

生成的 `execution_seed` 始终写入 `plan.json` 并嵌入 `RunResult.metadata`，因此可以精确回放执行顺序。

## 并发控制

micro-eval 并发运行单元格。通过 `guardrails.max_concurrency` 控制并行度：

```yaml
guardrails:
  max_concurrency: 4    # default; adjust based on available CPU/memory
```

::: tip 调优 `max_concurrency`
对于 CPU 密集型 agent 工作负载，将 `max_concurrency` 设置为可用核心数。对于 API 密集型 agent（LLM 调用），较高的值（8–16）是安全的。注意内存——每个单元格可能克隆一个 git worktree 并生成一个子进程。
:::

## 成本预算

设置 `evaluation.budget.budget_usd` 来限制单次运行的成本：

```yaml
evaluation:
  budget:
    budget_usd: 5.0    # 大于 0 的有限数；null 表示不限制
```

每个 cell 调度前，micro-eval 会把已完成 cell 的已知成本相加。合计达到 `budget_usd` 后，不再调度新 cell。已经在运行的 cell 会继续跑完：中途终止 agent 会浪费已消耗的用量，还得不到完整结果。因此预算不是硬上限，最多会再超出约 `max_concurrency − 1` 个 cell 的成本。

- run 以状态 `partial` 和 `stop_reason: budget_exceeded` 结束，已完成的 cell 结果保留。如果达到预算的恰好是最后一个 cell，就没有未执行的 cell，run 为 `completed`。如果同时取消了 run，以 `cancelled` 为准。
- 结论为 `inconclusive`，caveat 列出未执行的 cell（见[决策](/zh/guide/decision#caveat-与置信度)）。
- 只有已知成本的 cell 计入。成本来自 harness 自己的上报（`claude-code` 列）或 Langfuse；两者都没有的 cell 按 0 计。结论里会写明有几个已执行 cell 成本未知。
- LLM judge 的成本不计入。
- 设了预算但没有任何列有成本来源（没有 harness 自报成本，也没配置 Langfuse）时，`validate` 和 `run` 会警告。run 照常进行，预算不会让它停下。
- 快速比较不设预算。

## 单元格生命周期

每个单元格经历相同的生命周期。任意步骤的失败都会被记录并跳过该单元格的后续步骤——但不影响其他单元格。

### 第 1 步 — 工作区准备

引擎根据 `workspace.type` 为每个单元格提供一个隔离的工作区：

| 类型 | 发生的操作 |
|---|---|
| `blank` | 创建一个空临时目录 |
| `files` | 将声明的文件复制到临时目录 |
| `git_repo` | 从指定仓库和提交创建一个 `git worktree` |

```yaml
workspace:
  type: git_repo
  path: .
  ref: HEAD           # pinned for reproducibility
  setup:
    - ["uv", "sync"]
```

每个单元格的 worktree 路径是唯一的——并行单元格永远不会共享文件系统根目录。

### 第 2 步 — 设置命令

`setup` 命令在 agent 被调用之前，在工作区内顺序运行。每条命令必须是 **argv 列表**（不使用 shell 字符串）：

```yaml{3,4,5}
workspace:
  setup:
    - ["uv", "sync", "--frozen"]
    - ["npm", "ci"]
    - ["python", "scripts/seed_db.py"]
```

如果任何设置命令以非零退出码退出，单元格立即转换为 `error` 状态，并标记 `phase: setup`。agent 不会被调用。

### 第 3 步 — Agent 子进程调用

agent 以子进程的形式启动，使用 `agent.command` 中指定的 argv 列表。任务提示通过临时文件或 stdin 传递——绝不插值到 shell 字符串中：

```yaml
configurations:
  - id: my-agent
    agent:
      command: ["uv", "run", "my-agent"]
      args: ["--task-file", "{task_file}"]   # placeholder expanded safely
      timeout: 120
```

::: warning 仅限 argv 的安全性
micro-eval 拒绝执行以 shell 字符串形式传递的 agent 命令。如果你的 `command` 值是包含空格或 shell 元字符的单个字符串，CLI 将在验证时拒绝该配置并给出明确的错误提示。始终使用列表：`["my-agent", "--flag", "value"]`。
:::

### 第 4 步 — 输出捕获

stdout、stderr 和声明的 artifact 路径在大小上限内捕获，以防止失控输出耗尽磁盘：

```yaml
guardrails:
  output_cap_bytes: 10485760    # 10 MB per cell (default)
  artifact_cap_bytes: 52428800  # 50 MB per artifact (default)
```

当某个流超过其上限时，捕获停止，并在 `CellResult` 上设置 `stdout_truncated: true`（或 `stderr_truncated: true`）。agent 进程不会被终止——只有捕获缓冲区会受到限制。

::: warning 输出截断会影响验证
如果 `stdout_truncated` 为 `true`，针对 stdout 末尾匹配的 `contains` 期望可能产生假阴性。调试意外的验证失败时请检查 `cell_result.stdout_truncated`。如果你的 agent 产生大量结构化输出，请在 `guardrails` 中增大 `output_cap_bytes`。
:::

### 第 5 步 — 确定性验证

期望按声明顺序对捕获的输出进行评估。micro-eval 支持四种期望类型：

::: code-group

```yaml [exit_code]
expectations:
  - type: exit_code
    value: 0
```

```yaml [contains]
expectations:
  - type: contains
    stream: stdout
    value: "refactoring complete"
    case_sensitive: false
```

```yaml [file_exists]
expectations:
  - type: file_exists
    path: "output/report.md"
    min_bytes: 100
```

```yaml [command]
expectations:
  - type: command
    command: ["{python}", "-m", "pytest", "tests/", "-q"]
    cwd: "{output_dir}"
```

:::

即使早期期望失败，所有期望仍会被评估——你将获得每个单元格的完整结果，而不仅仅是第一个失败。

### 第 6 步 — Trace 捕获（可选）

如果配置了 Langfuse 凭证，引擎会将 trace 元数据附加到 `CellResult`：

```bash
export LANGFUSE_PUBLIC_KEY=pk-...
export LANGFUSE_SECRET_KEY=sk-...   # stored as LANGFUSE_SECRET_KEY in practice
export LANGFUSE_HOST=https://cloud.langfuse.com
```

Trace 捕获是尽力而为的——如果 Langfuse 端点不可达，单元格结果仍会写入，但不包含 trace 数据。

### 第 7 步 — 可选 LLM 评判

在确定性验证之后，可选的 LLM 评判根据评分标准对单元格进行评分：

```yaml
scoring:
  judge: gpt-4o
  rubric: |
    Score the agent's output on correctness (0-10) and clarity (0-10).
    Return JSON: {"correctness": <int>, "clarity": <int>}
  dimensions: [correctness, clarity]
```

LLM 评判失败（API 错误、JSON 响应格式错误）会在 `CellResult` 上产生 `judge_error` 字段，不影响确定性验证结果。

### 第 8 步 — 工作区清理

输出捕获和评分完成后，工作区被移除。即使 agent 以错误退出，清理也会运行。在 `run.preserve_artifacts` 下声明的 artifact 会在工作区移除之前复制到 `.micro-eval/runs/<run-id>/artifacts/`。

## 超时与信号升级

每个 agent 可设置 `timeout_s`（默认 300 秒）。本机 provider 的共享进程 runner 创建新 session；超时后向整个进程组发送信号：

```
timeout exceeded
  → 向进程组发送 SIGTERM
  → 最多等待 1 秒
  → 若进程组仍存在，向其发送 SIGKILL
```

在 agent 配置中设置超时：

```yaml
configurations:
  - id: slow-agent
    agent:
      name: slow-agent
      command: ["python", "agent.py"]
      timeout_s: 300
```

Adapter 返回 `timed_out: true`、`failure_mode: timeout` 的超时结果。进程组信号覆盖仍留在 agent 进程组内的本机后代；自行创建新 session 的后代不在此保证内。各 provider 的限制见[工作区隔离](./workspace-isolation)。

## 单元格故障隔离

默认情况下，单元格错误（设置失败、agent 崩溃、超时）记录为状态为 `status: error` 的 `CellResult`，运行继续进行：

```yaml
guardrails:
  stop_on_cell_error: false   # default — continue on error
```

`stop_on_cell_error` 当前仅记录策略意图；即使设置为 `true`，调度仍会在 cell 错误后继续执行。审查未完成或失败的评测时，应查看已记录的 cell 状态和 caveat。

::: tip 部分结果始终会被写入
即使运行被中断（Ctrl-C、OOM、网络断开），每个已完成单元格的结果在完成时都会被刷新到磁盘。中断之前已完成的单元格结果永远不会丢失。
:::

## 隔离级别

`isolation_level` 设置控制 agent 进程被约束的严格程度：

| 级别 | 名称 | 可用性 |
|---|---|---|
| 0 | `logical` | 始终可用 |
| 1 | `os_policy` | 取决于宿主 OS |
| 4 | `vm` | 需要凭证 |

```yaml{2}
workspace:
  isolation_level: os_policy    # falls back to logical with a caveat if unavailable
```

当请求 `os_policy` 但宿主机上不可用时，micro-eval 降级为 `logical` 并在运行元数据中记录一条告警。远程 provider（`E2B`、`Modal`）**永不降级**——如果凭证缺失，它们会直接失败。完整的级别说明请参阅 [Workspace 隔离](/zh/guide/workspace-isolation)。

## Guardrails 参考

所有安全限制位于 `guardrails` 下：

```yaml
guardrails:
  max_concurrency: 4
  output_cap_bytes: 10485760
  artifact_cap_bytes: 52428800
  randomize_execution_order: false
  stop_on_cell_error: false
```

## Secrets 处理

以 `MICRO_EVAL_SECRET_` 为前缀的环境变量会转发给 agent 子进程，但会从所有日志、trace 和存储的 `CellResult` 记录中**自动脱敏**：

```bash
export MICRO_EVAL_SECRET_OPENAI_API_KEY=sk-...
export MICRO_EVAL_SECRET_GITHUB_TOKEN=ghp_...
```

不要通过配置 YAML 中的 `args` 传递 secrets——这些值存储在 `plan.json` 中且不会被脱敏。

::: danger 永远不要将 secrets 写入 YAML
写入 `eval.yaml` 或 `configurations[].agent.args` 下任何字段的内容都会以明文形式出现在 `.micro-eval/runs/<run-id>/plan.json` 中。所有凭证请使用 `MICRO_EVAL_SECRET_*` 环境变量。
:::

---

## 服务器模式执行

通过 `micro-eval serve` 运行时，执行模型增加了一个队列层：

1. **入队** — 团队成员在浏览器中点击"Run"。服务器从 workspace 的 `eval.yaml` 构建 `RunPlan`，并将任务插入 SQLite 队列。
2. **出队** — Worker 进程轮询队列，按 FIFO 顺序取出下一个任务。
3. **执行** — Worker 以 workspace 目录为 `project_root` 调用 `ExecutionKernel.run(plan)`。Cell 执行、workspace 隔离与 artifact 收集的工作方式与本地模式完全相同。
4. **进度更新** — 每个 cell 完成后，worker 更新队列中该任务的进度。浏览器轮询获取状态。
5. **完成** — Worker 将任务标记为已完成（或失败/已取消）。Run 结果可在 workspace 的 `.micro-eval/runs/` 中查看。

::: tip 串行队列
Run 逐个执行。Run 内部的 cell 仍使用 `max_concurrency` 进行并行执行。串行约束作用于 run 之间，而非 run 内部。
:::

### 取消操作

- **排队中的任务**立即取消。
- **运行中的任务**在 worker 观察到取消请求后不再启动新 cell。已在执行的 cell 会完成，其结果仍可读取。run 标为 `cancelled`，决策摘要只汇总已完成 cell；job 写入 `cancelled` 和 `finished_at`。Worker 不会中断正在执行的 agent 进程。

## 下一步

了解了执行机制后，下一个主题将介绍 micro-eval 如何对结果进行评分和标注：

[评估 →](/zh/guide/evaluation)
