# 评估与评分

::: tip 你在决策循环中的位置
**Evaluation** 将 Cell 的原始输出转化为分数和判断——是证据与决策之间的桥梁。
参见[设计系统](/zh/guide/design-system#three-design-tensions)了解为什么确定性检查先于 LLM 评判运行。
:::

micro-eval 使用**三层评估流水线**，将任务原始输出转化为可信、可操作的分数。每一层在上一层的基础上构建——确定性检查优先，可选的 LLM 评判其次，最后是人工标注。

```
Task output
    │
    ▼
┌─────────────────────────┐
│  Layer 1: Validator     │  Always runs — hard pass/fail, authoritative
└────────────┬────────────┘
             │
             ▼
┌─────────────────────────┐
│  Layer 2: LLM Judge     │  Optional — supplemental score, no overrides
└────────────┬────────────┘
             │
             ▼
┌─────────────────────────┐
│  Layer 3: Human Annot.  │  Web UI — final word, triggers recomputation
└─────────────────────────┘
```

---

## 第一层：确定性验证器

验证器会自动对结果矩阵中的每个单元格运行。它评估任务规格中定义的期望类型，并给出硬性的通过/失败裁定。

### 期望类型

| 类型 | 检查内容 |
|------|---------|
| `exit_code` | 进程退出状态与预期值是否匹配 |
| `contains` | stdout 或 stderr 是否包含所需字符串 |
| `file_exists` | 工作区中是否存在某文件（可选检查是否非空） |
| `command` | 后续 shell 命令是否以 0 退出（用于计算型断言） |
| `file_scope` | 变更文件是否落在 `allowed_files` 内且不触碰 `readonly_files` |
| `file_changed` | 是否有匹配的文件被新增、修改或删除 |
| `change_limit` | 变更文件数是否不超过 `max_files` |

```yaml{6-17}
tasks:
  - id: refactor-sort
    input_payload: "Refactor the sort function in utils.py to use Timsort."
    workspace:
      type: git_repo
      path: ./fixtures/repo
      ref: main
    expectations:
      - type: exit_code
        value: 0
      - type: contains
        stream: stdout
        value: "timsort"
      - type: file_exists
        path: utils.py
      - type: command
        command: ["{python}", "-c", "import utils; assert utils.sort([3,1,2]) == [1,2,3]"]
        cwd: "{output_dir}"
```

后三种类型比较引擎采集的前后文件清单，因此无需依赖 git 就能判定 agent 动过哪些文件。它们只做事后检测（不阻止写入），并忽略字节码缓存，详见 [task.yaml 参考](/zh/reference/task-yaml#expectation-类型-file-scope、file-changed、change-limit)。

### 验证器的输出

结果矩阵中每个单元格都会收到来自验证器的 `EvaluationResult`：

```json
{
  "evaluation_id": "eval_abc123",
  "cell_id": "run_01__task_refactor-sort__cfg_gpt4__rep_0",
  "evaluator_type": "deterministic",
  "evaluator": "validator_v1",
  "pass_fail": "pass",
  "score": 1.0,
  "scores": {
    "exit_code": 1.0,
    "contains": 1.0,
    "file_exists": 1.0,
    "command": 1.0
  },
  "evidence_refs": ["stdout:L1-L42", "file:utils.py"],
  "rubric_hash": "sha256:e3b0c44298fc1c149afb",
  "comment": null
}
```

::: tip evidence_refs 为必填项
只要 `pass_fail` 被设置，`evidence_refs` 就必须填充。这确保每个裁定都能追溯到具体输出——这是可审计性的设计级要求。如果证据缺失，该 run 会被标记为 `needs_human_review`。
:::

### 权威性

**确定性验证器是最终真相来源。** 验证器给出的 `fail` 裁定不能被第二层（LLM 评判）或第三层（人工标注）覆盖。这防止了评估漂移——如果代码违反了硬性契约，那它就是违反了。

`rubric_hash` 记录了评估时期望规格的 SHA-256，让你能发现两次 run 之间 rubric 本身是否发生了变化。

---

## 第二层：可选的 LLM 评判

LLM 评判**默认禁用**。当你需要评估确定性检查无法捕捉的质量——代码风格、解释质量、创意性或部分得分——时，可在 eval 配置的 `judge:` 部分启用它。

::: warning 仅作补充
LLM 评判在验证器结果之外添加分数。它**不能**将确定性的 `fail` 翻转为 `pass`。其输出标记为 `evaluator_type: llm_judge` 以避免混淆。
:::

### 配置

```yaml{1-8}
judge:
  enabled: true
  model: "claude-sonnet-4-6"
  temperature: 0.0
  threshold: 0.7
  criteria:
    - "Code is readable and follows PEP 8"
    - "Explanation is accurate and concise"
```

`judge:` 部分通过 [DeepEval](https://github.com/confident-ai/deepeval) 适配器接入。将 API 密钥设为 secret 环境变量：

```bash
export MICRO_EVAL_SECRET_ANTHROPIC_API_KEY="sk-ant-..."
# or for OpenAI:
export MICRO_EVAL_SECRET_OPENAI_API_KEY="sk-..."
```

secret 值在捕获文本持久化前脱敏。二进制产物不做文本脱敏，并记录 warning。

### LLM 评判结果

```json
{
  "evaluation_id": "eval_def456",
  "cell_id": "run_01__task_refactor-sort__cfg_gpt4__rep_0",
  "evaluator_type": "llm_judge",
  "evaluator": "claude-sonnet-4-6",
  "pass_fail": "pass",
  "score": 0.85,
  "scores": {
    "Code is readable and follows PEP 8": 0.9,
    "Explanation is accurate and concise": 0.8
  },
  "evidence_refs": ["stdout:L1-L42"],
  "evaluator_meta": {
    "model": "claude-sonnet-4-6",
    "temperature": 0.0,
    "threshold": 0.7
  },
  "rubric_hash": "sha256:a1b2c3d4e5f6",
  "comment": "Good variable naming; explanation slightly verbose."
}
```

`evaluator_meta` 记录了评估时所用的精确模型、温度和阈值，以保证可复现性。

---

## 第三层：人工标注

人工标注是最后一层，也是**唯一能表达超出自动化系统所能捕捉的细微判断**的层次。标注通过 Web UI 添加。

::: tip 启动 Web UI
```bash
micro-eval ui
# Opens http://localhost:3000
```
:::

### 添加标注

导航到结果矩阵中的任意单元格。你可以指定：

- **Score**（0.0 – 1.0）——你的数值判断
- **Comment**——自由文本说明、注意事项或后续跟进备注

标注**持久化到磁盘上的 `evaluation.json`**（位于 `.micro-eval/` 内），而非浏览器 localStorage。这意味着它们在浏览器刷新后仍然保留，由 git 追踪，并与队友共享。

```
.micro-eval/
  runs/
    run_01/
      evaluation.json   ← human annotations live here
      result_matrix.json
      trace.json
```

保存标注后，该单元格的决策会**立即重新计算**。标注的分数会按 `scoring_weights` 配置与验证器和 LLM 评判分数加权合并（默认值：`validator: 1.0`，`llm_judge: 0.5`，`human: 1.0`）。

### 标注结果

```json
{
  "evaluation_id": "eval_ghi789",
  "cell_id": "run_01__task_refactor-sort__cfg_gpt4__rep_0",
  "evaluator_type": "human",
  "evaluator": "reviewer@example.com",
  "pass_fail": "pass",
  "score": 0.9,
  "scores": {},
  "evidence_refs": ["human_review"],
  "comment": "Clean refactor. Minor: could use a docstring."
}
```

---

## 多轮会话评测

以上三层评估的是单次请求/响应交互。对于需要评估多轮会话的任务——agent 是否保持话题聚焦、是否记住之前的上下文、是否达成预期结果——micro-eval 提供了一条基于 DeepEval `ConversationSimulator` 的并行评测路径。对于选择启用它的任务，这条路径会取代 Layer 2 的 LLM judge 运行，且不会改变默认的单轮行为。关于如何配置、产出哪些 metric、写入哪些产物，详见[会话评测](/zh/guide/conversational-evaluation)。

---

## EvaluationResult Schema

三层均输出相同的 `EvaluationResult` 结构，使它们可以组合使用：

| 字段 | 类型 | 描述 |
|------|------|------|
| `evaluation_id` | `str` | 本次评估事件的唯一 ID |
| `cell_id` | `str` | 关联到 `(task, configuration, repetition)` 单元格 |
| `evaluator_type` | `enum` | `deterministic` \| `llm_judge` \| `human` |
| `evaluator` | `str` | 具体的评估器名称或邮箱 |
| `pass_fail` | `enum` | `pass` \| `fail` \| `null`（尚未评估） |
| `score` | `float \| null` | 综合 0–1 分数 |
| `scores` | `dict` | 各维度得分明细 |
| `evidence_refs` | `list[str]` | 设置 `pass_fail` 时**必填** |
| `rubric_hash` | `str` | 评估时 rubric 的 SHA-256 |
| `comment` | `str \| null` | 可选自由文本备注 |
| `evaluator_meta` | `dict \| null` | LLM 评判元数据（模型、温度、阈值） |

---

## pass@k 与 pass^k 聚合

micro-eval 为每个 configuration 汇总跨 task 和重复次数的分母 cell。这些汇总统计与比较决策使用的 task 级通过率分开。

### 定义

**pass@k** —— 至少有一次尝试通过的概率：

```
pass@k = 1 - C(n - c, k) / C(n, k)  # n denominator cells, c passes
```

**pass^k** —— 所有 k 次尝试都通过的概率（严格可靠性）：

```
pass^k = (c / n)^k
```

### 读懂统计数据

```json
{
  "n_cells": 5,
  "n_successful": 5,
  "pass_rate": 0.8,
  "pass_at_k": {"1": 0.8, "2": 1.0, "3": 1.0, "4": 1.0, "5": 1.0},
  "pass_hat_k": {"1": 0.8, "2": 0.64, "3": 0.512, "4": 0.4096, "5": 0.32768},
  "denominator_policy": "include_failed",
  "caveats": []
}
```

::: warning 小样本警告
任一 task 的分母样本少于三个时，configuration 统计的 `caveats` 包含 `"low_sample"`。这些估计只能作为方向性信号，不能当作统计置信度。结果以 `k=1..n` 的映射存储；失败数少于 k 时，pass@k 为 1。
:::

### 如何选择

两种统计自动计算，没有 `scoring.aggregate` 选择器。重复次数设置在每个 configuration 上。pass@k 用于观察尝试中是否存在成功，pass^k 用于观察连续成功，同时应保留 task 级证据和样本 caveat。

---

## 整体串联：评估流程

```
Run starts
  └─ for each (task × configuration × repetition):
       1. Execute agent subprocess
       2. Deterministic validator runs → EvaluationResult (deterministic)
       3. If judge.enabled: LLM judge runs → EvaluationResult (llm_judge)
       4. Results stored in evaluation.json
       5. Decision computed from all EvaluationResults
  └─ pass@k / pass^k aggregated per configuration; comparison rates per task
  └─ Web UI: human can annotate → triggers decision recompute
```

使用 `micro-eval report` 查看所有层级的分数汇总：

```bash
micro-eval report --run run_01
```

```
Run: run_01
Tasks: 3 | Configurations: 2 | Repetitions: 3

Task                Config      Validator   LLM Judge   Human   Decision
────────────────────────────────────────────────────────────────────────
refactor-sort       gpt-4o      ✓ pass      0.85        0.90    improved
refactor-sort       claude-3-5  ✓ pass      0.91        —       improved
explain-error       gpt-4o      ✗ fail      —           —       regressed
explain-error       claude-3-5  ✓ pass      0.78        —       inconclusive
add-tests           gpt-4o      ✓ pass      —           —       improved
add-tests           claude-3-5  ✓ pass      —           0.70    mixed
```

---

## 下一步

- [决策与对比](/zh/guide/decision) —— micro-eval 如何将 EvaluationResult 转化为 `improved`、`regressed`、`inconclusive` 等决策状态
