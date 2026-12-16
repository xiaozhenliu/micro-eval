# 趋势分析

跟踪各个 configuration 在多次 run 中随时间推移的表现。趋势分析可以帮助你回答诸如"上次 prompt 修改是否提升了通过率？"或"升级底层模型后，agent 延迟是否出现了漂移？"等问题。

## 工作原理

micro-eval 以 JSON run 文件作为**权威数据源**。在 JSON store 旁边还有一个派生索引，它支持快速的时间序列查询，而无需重复存储数据。

```
.micro-eval/
├── runs/
│   ├── run_20260610_143022.json   ← 权威数据源
│   ├── run_20260611_090155.json
│   └── run_20260614_171843.json
└── index.db                       ← 派生索引，可从 JSON 重建
```

每次 run 完成后，索引会自动更新；旧版本创建的索引在下次打开时会自动升级（按各 run 的 run.json 补写维度摘要和漂移记录）。v0.3.0 之前已有的 JSON run 可以通过一条命令导入：

```bash
uv run micro-eval index import-json
```

## 漂移感知断点

每次 run 会为每个 configuration 列记录每个**维度**一个摘要：`harness`、`model`、`params`、`subject`、`environment`。摘要是该维度内容的 SHA-256 哈希，不包含 secret 值，并与每条 run 记录一同存入索引。

当你在多次 run 中复用同一个 configuration id，而它的某个摘要发生变化时，micro-eval 会在这两次 run 之间记录一个**漂移断点**，后一次 run 会指出是哪一列的哪个维度变了：

```
Run 1               Run 2               ⚡ DRIFT           Run 3
subject: a3f9...    subject: a3f9...    subject 已变化     subject: c1d7...
```

该 run 的 caveat 里也有同样的信息，例如 `configuration 'cand' changed in dimension subject (a3f9c2b1→c1d7a412) since run <id>; results may not be comparable across runs`。

::: warning 不要跨断点得出结论
漂移断点前后的结果属于不同的 configuration——即使 id 相同也是如此。跨断点比较通过率，就像在比较两个不同的 agent，结论会产生误导。
:::

### 触发断点的条件

| 同一列在相邻两次 run 之间的变化 | 是否记录断点 |
|---------------------------------|-------------|
| skill 文件内容（路径不变也算） | 是，`subject` |
| `agent.command`、`agent.env`、`agent.timeout_s` 或 `parameters` | 是，`harness` |
| 任务的隔离设置 | 是，`environment` |
| `repetitions` | 否 |
| configuration 的 `name` 或 `role` | 否 |

只比较各维度的摘要，所以不属于任何维度的设置不会产生漂移。`agent.env` 的值变化会显示为 `harness` 变化，提示里不会出现该值。

::: tip 维度摘要出现之前记录的 run
更早的 run 没有按维度的摘要，不参与按维度比较：与这类 run 相邻的点退回整个 run 的配置哈希比较（`drift_basis: "legacy"`），它说不出是哪个维度变了，只改 `repetitions` 时也会变化。
:::

## 通过 API 查询趋势

Next.js 本地 UI 提供 `/api/trends` 路由（服务器模式下还有 `/api/workspaces/[id]/trends`），直接从索引返回趋势序列。可用于脚本或调试。

```bash
curl "http://localhost:3000/api/trends?configuration_id=my-agent"
```

不带 `configuration_id` 时，路由为每个已知 configuration 各返回一个序列。每个序列如下：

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

`breakpoints` 列出所有 `drift_break` 为 true 的点；`dimension_breakpoints` 把同样的 run 按变化的维度分组。`basis` 为 `legacy` 的断点，`dimensions` 为空列表。

### 可选参数

| 参数 | 默认值 | 描述 |
|-----------|---------|-------------|
| `configuration_id` | *(所有 configuration)* | 要查询的 configuration id |
| `metric` | `pass_rate` | `pass_rate`、`mean_latency_ms` 或 `total_cost_amount` |
| `limit` | `50` | 返回的最大 run 数量 |

## 在 UI 中查看趋势

启动本地 UI 并打开 **Trends** 标签页：

```bash
uv run micro-eval ui
# 在浏览器中打开 http://localhost:3000
```

趋势图展示以下内容：
- **通过率**随时间变化（主 y 轴）
- **P50 / P95 延迟**作为次要序列
- **每次 run 的费用**以柱状图展示
- **漂移断点**以垂直虚线标注，并附带说明 digest 变化的提示框

将鼠标悬停在任意数据点上，可查看 run id、时间戳及 task 明细。点击数据点可直接跳转到该 run 的结果矩阵页面。

## 使用场景

### Prompt 变更后的回归检测

你更新了 agent 的系统 prompt，想确认它是否破坏了已有 task：

```bash
# 在变更前后使用相同的 config id 运行评测套件
uv run micro-eval run --config eval.yaml

# 修改 prompt 后再次运行
uv run micro-eval run --config eval.yaml

# 打开趋势图，比较相邻的两个数据点
uv run micro-eval ui
```

如果第二次 run 的 `drift_break` 为 `false`（没有任何维度摘要变化），则可以直接比较通过率和延迟。

### 持续监控 Agent 表现

在 CI 中设置每晚运行评测套件，并将结果写入本地 store：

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

将 artifacts 下载到本地后导入：

```bash
# 将 artifacts 解压到 .micro-eval/runs/，然后重建索引
uv run micro-eval index import-json
uv run micro-eval ui
```

### 检测基础设施变更的影响

当你升级模型提供商、更改 sandbox 配置或切换隔离级别时，`harness`、`model` 或 `environment` 摘要可能会发生变化，从而产生漂移断点。以此为信号，在断点两侧各运行一组更大的 repetition 集，以确认通过率差异是否具有统计意义。

::: tip environment 漂移覆盖声明的设置，不含运行时降级
`environment` 摘要覆盖任务声明的隔离级别、信任级别和网络策略。把任务从 `logical` 改为 `os_policy` 隔离会改变它并产生断点。运行时 sandbox 不可用而悄悄降级为 `logical`，不属于声明的变化，不会产生断点，而是由该 run 的隔离 caveat 报告。
:::

## 重建索引

SQLite 索引完全派生自 JSON 数据。若索引损坏或与 JSON 不同步，可删除后重建：

```bash
# 删除过期索引
rm .micro-eval/index.db

# 从 store 中的所有 JSON run 重建索引
uv run micro-eval index import-json
```

::: warning index.db 不是备份
永远不要将 `index.db` 视为权威数据源。请始终保留 JSON run 文件。一旦删除 JSON run，这些数据点将从趋势历史中永久消失。
:::

## 后续步骤

- [安全性](/zh/guide/security) — 如何对 secrets 进行脱敏处理以及如何执行 workspace 边界约束

---

## 服务器模式

在服务器模式下，每个 workspace 拥有独立的 `index.db` 趋势数据库。通过 `/api/workspaces/[id]/trends` 发起的趋势查询会自动限定在该 workspace 范围内。v0.4 不支持跨 workspace 的趋势对比——每个 workspace 独立追踪自身的历史表现。
