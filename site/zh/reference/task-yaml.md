# task.yaml Schema

**task** 是 micro-eval 中评测的原子单元。每个 task 描述一个 prompt、其预期输出，以及 agent 运行时所需的 workspace。task 以 YAML 文件形式存储，由引擎在运行时加载。

::: tip 快速开始
运行 `micro-eval init` 可在项目中生成一个初始 `task.yaml`，然后根据下方的字段参考进行扩展。
:::

## 文件结构概览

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

`task.yaml` 文件的根对象。

| 字段 | 类型 | 必填 | 默认值 | 描述 |
|---|---|---|---|---|
| `id` | `string` | 是 | — | 唯一任务标识符，只允许使用 `A-Za-z0-9_.:‑` 字符，用于文件路径和结果键。 |
| `name` | `string` | 是 | — | 在 UI 和报告中显示的人类可读名称。 |
| `description` | `string` | 否 | `""` | 可选的详细描述，显示在 run 摘要中。 |
| `input_payload` | `string` | 是 | — | 通过 stdin 或文件传递给 agent 的 prompt 文本，支持在运行时解析的 `{{variable}}` 占位符。 |
| `expected_output` | `string \| null` | 否 | `null` | 用于确定性验证器和 LLM judge 评分上下文的参考字符串。 |
| `rubric` | `string \| RubricSpec \| null` | 否 | `null` | 评分标准。纯字符串形式等同于 `rubric.text`。 |
| `expectations` | `ExpectationSpec[]` | 否 | `[]` | agent 退出后依次执行的确定性检查列表，全部通过才将该 task 标记为 `passed`。 |
| `workspace` | `WorkspaceSpec` | 否 | `{type: blank}` | 描述 agent 执行时的文件系统环境和隔离策略。 |
| `business_impact_tier` | `int` | 否 | `3` | 优先级层级（`1` 为最高），用于在 ResultMatrix 中对聚合分数加权。 |
| `tags` | `string[]` | 否 | `[]` | 用于过滤 run 的任意标签（`micro-eval run --tag code-review`）。 |
| `revision_id` | `string` | 否 | `""` | 跟踪该 task 定义的版本，存储在 run 结果中用于可比性检查。 |
| `scenario` | `string \| null` | 否 | `null` | 仅用于会话评测：描述模拟用户在多轮对话中扮演的场景。 |
| `expected_outcome` | `string \| null` | 否 | `null` | 仅用于会话评测：该对话到结束时应达成的结果。 |
| `user_description` | `string \| null` | 否 | `null` | 仅用于会话评测：描述模拟用户的人设与目标。 |

::: tip 会话评测字段
`scenario`、`expected_outcome`、`user_description` 均为可选字段，仅用于多轮会话评测。三者全部为空时，任务走标准单轮路径。设置 `scenario`（通常连同另外两个字段一起）即可让该 task 进入多轮模拟——详见[会话评测](/zh/guide/conversational-evaluation)。
:::

::: warning id 格式要求
`id` 字段必须是路径安全的，避免使用空格、斜杠和特殊字符。推荐使用 `kebab-case` 或 `snake_case`。引擎会使用该值构造输出路径，例如 `.micro-eval/runs/<run-id>/tasks/<task-id>/`。
:::

---

## ExpectationSpec

Expectations 是在 agent 子进程退出后执行的确定性检查，按顺序依次运行。

| 字段 | 类型 | 必填 | 默认值 | 描述 |
|---|---|---|---|---|
| `type` | `string` | 是 | — | `exit_code`、`contains`、`file_exists`、`command`、`file_scope`、`file_changed`、`change_limit` 之一。 |
| `value` | `string \| int \| null` | 否 | `null` | 期望值。`exit_code` 类型为整数，`contains` 类型为子字符串。 |
| `path` | `string \| null` | 否 | `null` | 相对于 workspace 根目录的文件路径，供 `file_exists` 使用。 |
| `stream` | `string` | 否 | `"output"` | `contains` 检查的目标流，可选 `stdout`、`stderr`、`output`（stdout + stderr 合并）。 |
| `command` | `string[] \| null` | 否 | `null` | `command` 类型的 argv 数组，永远不要使用 shell 字符串，请以列表形式传入参数。 |
| `cwd` | `string \| null` | 否 | `null` | `command` 执行的工作目录，支持 `{output_dir}` 占位符。 |
| `timeout_s` | `float` | 否 | `30.0` | expectation 命令被终止前的超时秒数。 |

### Expectation 类型：`exit_code`

检查 agent 进程是否以指定退出码退出。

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

### Expectation 类型：`contains`

检查 agent 输出中是否包含特定子字符串。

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

::: tip 多个子字符串
添加多个 `contains` expectation 可以断言多个字符串同时存在，每项独立检查。
:::

### Expectation 类型：`file_exists`

检查 agent 是否在 workspace 内指定路径创建（或保留）了文件。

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

### Expectation 类型：`command`

运行任意命令并检查其退出码是否为 `0`，可用于测试运行器、linter 或自定义验证器。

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

::: danger 永远不要在 command 中使用 shell 字符串
务必将 `command` 写成 YAML 字符串列表（argv）的形式。引擎会将这些参数直接传给子进程，不会进行 shell 插值。使用 shell 字符串会产生注入风险，并且在文件名包含空格时会出错。

```yaml
# 错误写法 — shell 字符串
command: "pytest tests/ && echo done"

# 正确写法 — argv 列表
command: [pytest, tests/]
```
:::

### Expectation 类型：`file_scope`、`file_changed`、`change_limit`

这三种类型判定 **agent 改了哪些文件**。引擎在 agent 运行前采集一份文件清单，在 agent 退出后（任何 validator 命令之前）再采集一份，比较两者得到变更清单，因此不依赖 git，也不依赖 diff 文本。适用于本地 provider 上的 `blank`、`files`、`git_repo` workspace。

| 类型 | 字段 | 通过条件 |
|---|---|---|
| `file_scope` | `allowed_files: string[]`、`readonly_files: string[]`（至少给一个） | 没有任何变更路径违反这两个列表。 |
| `file_changed` | `path`（glob，也接受 `value` 别名）、`change`：`any` \| `added` \| `modified` \| `deleted`（默认 `any`） | 至少有一个变更路径匹配 `path` 且变更类型相符。 |
| `change_limit` | `max_files: int`（>= 0） | 变更文件数不超过 `max_files`。 |

```yaml
expectations:
  - type: file_scope
    allowed_files: ["page-bounds/page_bounds.py"]   # 白名单
    readonly_files: ["page-bounds/tests/**"]        # 黑名单，优先于 allowed_files
  - type: file_changed
    path: "page-bounds/page_bounds.py"
    change: modified
  - type: change_limit
    max_files: 2
```

**匹配规则**

- glob 为 POSIX 风格，相对于 workspace 根目录（agent 的工作目录），区分大小写。`files` workspace 的源目录按原名拷贝到根下，因此要写 `page-bounds/tests/**`，与 `cwd: "page-bounds"` 的写法一致。
- `*` 不跨 `/`；`**` 匹配零到多级目录（只能作为完整路径段）；`?` 匹配单个字符；`[abc]`、`[!abc]` 为字符集。`dir/` 等价于 `dir/**`，结尾的 `**` 至少匹配一段（`dir/**` 匹配 `dir/a`，不匹配 `dir` 本身）。不支持花括号展开（`{a,b}`）、`!` 取反和正则。
- 绝对路径、`..`、反斜杠、盘符前缀、空串以及段内的 `**`（如 `a**b`）会在加载 task 时被拒绝。
- `allowed_files` 是白名单：任何不匹配其中任一 glob 的变更路径都算违规。省略则不启用白名单。
- `readonly_files` 是黑名单：匹配路径上的任何变更（新增、修改、删除、模式位变化、类型变化）都算违规。路径同时命中两个列表时，`readonly_files` 优先。
- 重命名按“删除 + 新增”处理，两端路径都要通过检查。
- 新增或修改、且指向 workspace 之外（绝对路径目标，或用 `..` 逃出根目录）的符号链接，无论 glob 是否放行都算违规（`symlink_escape`）。链接永远不会被跟随。仅当 task 含 `file_scope` 期望时生效。
- 如果无法生成清单（条目过多、扫描出错、远端 provider、workspace 未就绪），该期望**判失败**，并标明 `unavailable: <原因>`，不会部分通过，也不会静默放行。
- 违规会使 validator 判失败，cell 状态为 `failed`，不新增 cell 状态。agent 超时时范围检查仍会执行，因为超时前的写入是事实。

**Evidence 与产物**

每条期望产生各自的 validation evidence，例如 `file_scope: 2 violation(s): tests/test_x.py (modified), src/new.py (added, not in allowed_files)`。摘要经过脱敏并截断到 500 字符；结构化违规列表最多 50 条（`rule` 取 `readonly`、`not_allowed` 或 `symlink_escape`）。

含这三类期望之一的 task 还会落盘 `workspace-changes.json` 产物（kind 为 `file_changes`）：每条变更记录 `path`、`change`、`size_before`、`size_after`，另有 `entries_scanned` 与 `truncated`。产物不包含文件内容和哈希，路径已脱敏，并受 `artifact_cap_bytes` 约束。不含这些期望的 task 行为与以前完全一致：不扫描，也没有额外产物。

**已知限制（v1）**

- 只做事后检测，不阻止写入；`logical` 隔离下 agent 仍可写任意位置，只是 cell 会被判失败。
- 清单在 agent 退出后、validator 命令之前采集。agent 遗留的后台进程之后的写入，以及 validator 命令执行期间的写入都不会被发现。validator 执行窗口仍由 `verify_protected` 覆盖，受保护测试请继续保留它。
- 字节码缓存（`**/__pycache__/**`、`*.pyc`、`*.pyo`）被忽略。因此 agent 可以在只读目录下伪造 `.pyc` 而不被 `file_scope` 发现，Python 可能加载它。依赖 Python 测试判定的 task 请保留 `verify_protected`：它拷贝测试时不带缓存，并以 `PYTHONDONTWRITEBYTECODE=1` 运行。只设置这个变量并不够，因为 Python 仍会加载已存在的 `.pyc`；替代做法是在不含任何缓存文件的干净副本中运行测试。
- 空目录的创建 / 删除和 workspace 根目录下 `.git` 的内容不检测（子目录里嵌套的 `.git` 与其他路径一样会被扫描）。
- 不支持远端 provider（判为 unavailable 失败）；不支持行级或内容级补丁断言。

---

## WorkspaceSpec

描述 agent 启动时所看到的文件系统状态以及执行期间应用的隔离策略。

| 字段 | 类型 | 必填 | 默认值 | 描述 |
|---|---|---|---|---|
| `type` | `string` | 否 | `"blank"` | workspace 类型，可选 `blank`、`files`、`git_repo`。 |
| `path` | `string \| null` | 否 | `null` | 源仓库路径，`type: git_repo` 时必填。 |
| `ref` | `string \| null` | 否 | `null` | 要检出的 Git ref（branch、tag 或 SHA），默认为当前 HEAD。 |
| `files` | `string[]` | 否 | `[]` | 要复制到 workspace 中的文件或目录路径列表，与 `type: files` 配合使用。 |
| `setup` | `string[][]` | 否 | `[]` | 在 agent 启动**之前**在 workspace 内运行的 argv 命令列表，用于安装依赖或初始化数据。 |
| `isolation_level` | `string` | 否 | `"logical"` | 可选 `logical`、`os_policy`、`container`、`vm`。 |
| `trust_level` | `string` | 否 | `"trusted"` | 可选 `trusted`、`semi_trusted`、`untrusted`、`adversarial`，用于通知沙箱策略。 |
| `network_policy` | `string \| null` | 否 | `null` | 可选 `full`、`allowlist`、`none` 或 `null`（继承自 configuration）。 |

`isolation_level`、`trust_level` 和 `network_policy` 只是最后一层默认值：`eval.yaml` 里配置的 `environment` 和 `defaults.environment` 对每个字段优先生效（见[列级 environment](/zh/reference/eval-yaml#environment-列级隔离)）。
| `fixtures` | `FixtureSource[]` | 否 | `[]` | 注入 workspace 的额外文件，支持可选的 digest 校验。 |
| `toolchain` | `ToolchainSpec \| null` | 否 | `null` | 用于可比性跟踪的运行时和 lockfile 指纹。 |

### Workspace 类型：`blank`

一个空的临时目录，agent 启动时没有任何预置文件。

```yaml
workspace:
  type: blank
  isolation_level: logical
```

`blank` 适用于 agent 需要从零创建所有输出的 task，例如根据 prompt 生成文件。

### Workspace 类型：`files`

在 agent 运行前将一组文件或目录复制到 workspace 中。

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

::: tip 相对路径
`files` 中的路径相对于 `task.yaml` 文件所在位置解析，建议使用项目相对路径以保证可复现性。
:::

### Workspace 类型：`git_repo`

使用 git worktree 在指定 ref 上检出一个 git 仓库，推荐用于代码编辑和 agentic coding 类 task。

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

::: warning git_repo 需要 git 仓库
`path` 必须指向一个本身是 git 仓库的目录（包含 `.git` 目录）。引擎使用 `git worktree add` 为每次 run 创建独立的隔离副本。
:::

### 隔离级别

| 级别 | 后端 | 描述 |
|---|---|---|
| `logical` | git worktree | 每次 run 拥有独立的 worktree，速度快，无 OS 级沙箱。默认选项。 |
| `os_policy` | Seatbelt (macOS) / Bubblewrap (Linux) | 作用于 setup、单轮 agent 和 command validator。宿主写入仅限 cell 工作区/输出 staging，支持 `full`/`none` 网络策略。仅在选择前不可用时降级为 `logical` 并记录 caveat。 |
| `container` | Modal | 每个 cell 一个远程容器，由 setup、单轮 agent 和 command validator 共享。需要 SDK 与 provider 凭据；不会回退本机。 |
| `vm` | E2B | 每个 cell 一个远程 VM，由 setup、单轮 agent 和 command validator 共享。需要 SDK 与 provider 凭据；不会回退本机。 |

OS 和远程 provider 拒绝 `network_policy: allowlist`，尚未实现明确的允许规则。`logical` 不强制执行网络限制。多轮对话要求 `logical`。读取权限、清理和远程 observation 的限制见[工作区隔离](/zh/guide/workspace-isolation)。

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

### Setup 命令

Setup 命令在 agent 启动前于 workspace 内运行，以 argv 列表的列表形式传入，不要使用 shell 字符串。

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

注入到 workspace 中的额外文件，与主 workspace 类型并存。支持 digest 校验，以便检测 run 间的 fixture 变化。

| 字段 | 类型 | 必填 | 默认值 | 描述 |
|---|---|---|---|---|
| `path` | `string` | 是 | — | fixture 文件路径，相对于 `task.yaml` 解析。 |
| `digest` | `string \| null` | 否 | `null` | 期望的 SHA-256 十六进制摘要。若提供，引擎在注入前校验文件，并将 digest 记录在 run 结果中用于可比性检查。 |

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

::: tip 为什么 digest 很重要
micro-eval 将 fixture digest 作为 SameStartSnapshot 可比性检查的一部分。只有 fixture digest 匹配的两次 run 才被视为可比较。若不提供 digest，fixture 的变化将无法被检测到，进而导致趋势分析在不知情的情况下失效。
:::

---

## ToolchainSpec

记录 agent 环境使用的运行时和 lockfile。引擎对这些文件进行哈希计算并将指纹存储在 run 结果中。趋势分析使用该指纹，当 toolchain 发生变化时将 run 标记为 `not_comparable`。

| 字段 | 类型 | 必填 | 默认值 | 描述 |
|---|---|---|---|---|
| `runtime` | `string \| null` | 否 | `null` | 运行时标识字符串，例如 `python3`、`node`，仅供参考。 |
| `lockfile` | `string \| null` | 否 | `null` | lockfile 路径（例如 `requirements.txt`、`package-lock.json`），引擎对该文件进行 SHA-256 哈希并记录指纹。 |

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

定义 LLM judge 评分的标准。rubric 仅在确定性 expectations 通过（或不存在）后才会被评测。人工标注随时可以覆盖 LLM 分数。

| 字段 | 类型 | 必填 | 默认值 | 描述 |
|---|---|---|---|---|
| `text` | `string` | 是 | — | 描述"好的输出"应该是什么样子的自然语言文本，原文发送给 LLM judge。 |
| `dimensions` | `(string \| dict)[]` | 否 | `[]` | 有序的评分维度列表，每项可以是纯字符串名称，或包含 `name` 和可选 `weight`（float，默认 `1.0`）的 dict。 |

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

rubric 也可以用纯字符串的简写形式提供：

```yaml
rubric: "The summary must be accurate, concise, and actionable."
```

::: tip 评测流程
引擎按以下顺序执行检查：
1. 确定性 `expectations` — 速度快，无需 API 调用
2. 使用 `rubric` 的 LLM judge — 仅在设置了 `expected_output` 或 `rubric` 时执行
3. 人工标注 — 在 UI 中始终可用，覆盖 LLM 分数
:::

---

## 完整示例

### 最简 task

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

### 使用 git workspace 的代码编辑 task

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

### 带 fixtures 的文件生成 task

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

### 对抗性/不可信 task（远程 VM）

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

::: warning vm 隔离需要凭证
`isolation_level: vm` 使用 E2B，`container` 使用 Modal。缺少 SDK 或 provider 凭据时，run 直接失败，不会回退本机。E2B 需设置 `MICRO_EVAL_SECRET_E2B_API_KEY`；Modal 需同时设置 `MICRO_EVAL_SECRET_MODAL_TOKEN_ID` 和 `MICRO_EVAL_SECRET_MODAL_TOKEN_SECRET`。
:::

---

## 字段快速参考

### ExpectationSpec — type 取值

| `type` | 检查内容 | 关键字段 |
|---|---|---|
| `exit_code` | agent 进程退出码 | `value`（int） |
| `contains` | agent 输出中的子字符串 | `value`（string）、`stream` |
| `file_exists` | workspace 中是否存在文件 | `path` |
| `command` | 外部命令退出码为 0 | `command`（argv 列表）、`cwd`、`timeout_s` |
| `file_scope` | 变更文件落在 `allowed_files` 内且不触碰 `readonly_files` | `allowed_files`、`readonly_files` |
| `file_changed` | 有匹配的文件被新增 / 修改 / 删除 | `path`（glob）、`change` |
| `change_limit` | 变更文件数有上限 | `max_files` |

### WorkspaceSpec — type 取值

| `type` | 适用场景 | 必填字段 |
|---|---|---|
| `blank` | 从零生成 | 无 |
| `files` | 静态输入文件 | `files` |
| `git_repo` | 代码编辑、agentic coding | `path` |

### WorkspaceSpec — isolation_level 取值

| `isolation_level` | 后端 | 可用性 |
|---|---|---|
| `logical` | git worktree | 始终可用 |
| `os_policy` | Seatbelt / Bubblewrap | macOS / Linux；仅在选择前不可用时降级 logical 并记录 caveat |
| `container` | Modal | 需要 SDK 与凭据；不会回退本机 |
| `vm` | E2B | 需要 SDK 与凭据；不会回退本机 |
