# CLI 命令

`micro-eval` 全部命令参考。当前版本：**0.6.0**。

## 配置文件查找顺序

所有接受配置文件的命令均按以下顺序解析：

1. `--config PATH` 标志（显式覆盖）
2. `$MICRO_EVAL_CONFIG` 环境变量
3. 当前工作目录下的 `./eval.yaml`

::: tip
在项目根目录下运行所有命令，这样 `./eval.yaml` 会被自动找到。
:::

---

## micro-eval init

创建一个初始 `eval.yaml`、一个 `tasks/hello.yaml` 模板以及配套的任务脚手架。可在空目录或已有项目中安全运行。

**语法**

```
micro-eval init [OPTIONS]
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--force` | 标志 | `false` | 如果 `eval.yaml` 和任务文件已存在，则覆盖它们。 |

**生成的文件**

```
./
├── eval.yaml            # 根配置（configurations + 运行设置）
└── tasks/
    └── hello.yaml       # 包含一个 expectation 的入门任务
```

**示例**

::: code-group

```bash [首次使用]
# 为新项目生成脚手架
micro-eval init
```

```bash [重新生成]
# 覆盖已有文件（升级后很有用）
micro-eval init --force
```

:::

**退出码**

| 代码 | 含义 |
|------|------|
| `0` | 成功 — 文件已写入。 |
| `1` | 错误 — 目标文件已存在且未传入 `--force`，或文件系统错误。 |

---

## micro-eval validate

加载 `eval.yaml` 及所有被引用的任务文件，解析完整的 RunPlan（Tasks × Configurations × Repetitions），并输出诊断信息。**不会调用任何 agent。**

在每次 `run` 之前使用此命令，可以提前发现 schema 错误、缺失的任务文件或 workspace spec 配置错误。

**语法**

```
micro-eval validate [OPTIONS]
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--config PATH` | path | _（查找顺序）_ | 根配置文件路径。 |
| `--format` | `text` \| `json` | `text` | 输出格式。在 CI 中使用 `json` 可获得机器可读的诊断信息。 |
| `--subject-root ALIAS=PATH` | string（可重复） | _（无）_ | 登记一个额外的 subject root。传入任何一个即替换三个用户级默认 root；`project` 是保留别名，不能重复声明。 |

**检查内容**

- `eval.yaml` 能通过 Pydantic schema 解析，无报错。
- `tasks:` 下引用的每个任务文件存在且有效。
- 每个 `WorkspaceSpec` 拥有可访问的 `git_repo`（`git_repo` 类型）或有效的文件列表。
- `git_repo` 的 `ref` 严格解析为恰好一个 commit（分支、tag——annotated tag peel 到其 commit——、SHA 以及 `HEAD~1` 等表达式；形如选项的值、tree/blob 对象、缺失或歧义的 ref 会被拒绝）。无效 `ref` 使计划阶段以非零退出失败并附固定提示；不会回退到 `HEAD` 或其它版本。相同规则适用于 `run --dry-run`、`build-plan` 和 `workspace enqueue`。
- 所有 `expectations` 引用的类型受支持：`exit_code`、`contains`、`file_exists` 或 `command`。
- 隔离级别在当前平台可用（若 Seatbelt/Bubblewrap 不存在则发出警告并回退到 `logical`）。
- 声明的 `subject` 落在生效的 subject roots 之一内（见 [Subject roots](#subject-roots)）；JSON 诊断只以别名和可用性报告生效 roots，不输出路径。

**示例**

::: code-group

```bash [默认文本输出]
micro-eval validate
```

```bash [CI 使用 JSON 输出]
micro-eval validate --format json
```

```bash [显式指定配置路径]
micro-eval validate --config ./experiments/finetune.yaml
```

:::

**文本输出示例**

```
✓ Config loaded: eval.yaml
✓ Tasks: 3 found, 3 valid
✓ Configurations: 2
✓ RunPlan: 6 cells (3 tasks × 2 configs × 1 repetition)
✓ Workspace: git_repo @ HEAD (sha: a1b2c3d)
⚠ Isolation: seatbelt not found — falling back to logical (git worktree)
```

**退出码**

| 代码 | 含义 |
|------|------|
| `0` | RunPlan 有效，可以执行。 |
| `1` | 意外错误（文件系统、导入失败）。 |
| `2` | 校验失败 — schema 错误或文件缺失；详情输出到 stderr。 |

---

## micro-eval run

执行完整的评测矩阵：**Tasks × Configurations × Repetitions**。每个 cell 都是对被测 agent 的一次子进程调用。结果写入 `.micro-eval/runs/<run-id>/`。

**语法**

```
micro-eval run [OPTIONS]
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--config PATH` | path | _（查找顺序）_ | 根配置文件路径。 |
| `--max-concurrency N` | int | `4` | 同时运行的 agent 子进程最大数量。 |
| `--dry-run` | 标志 | `false` | 打印已解析的 RunPlan 后退出，不调用任何 agent。 |
| `--format` | `text` \| `json` | `text` | 进度和摘要的输出格式。 |
| `--subject-root ALIAS=PATH` | string（可重复） | _（无）_ | 登记一个额外的 subject root；见 [Subject roots](#subject-roots)。 |

**执行模型**

- RunPlan 展开为一个有序的 `(task, config, repetition)` cell 列表。
- Cell 在 `asyncio` 下运行，受 `--max-concurrency` 控制并发上限。
- 每个 agent 仅通过 `argv` 传参，**不进行 shell 字符串插值**。
- 仅声明的 agent secret 会被注入。捕获文本在持久化前脱敏；保留的二进制产物标记 `redacted: false` 并记录 warning。
- 执行完成后，确定性校验器检查 `expectations`；如已配置，可选的 LLM judge 也会运行。

**隔离级别**（在运行时解析）

| 级别 | 机制 | 平台 |
|------|------|------|
| `logical` | 每个 cell 使用 git worktree | 全平台 |
| `os_policy` | Seatbelt（macOS）/ Bubblewrap（Linux） | macOS / Linux |
| `container` | Modal 远程容器 | 需要 SDK 与凭据 |
| `vm` | E2B 远程 VM | 需要 SDK 与凭据 |

::: warning
如果请求 `os_policy` 隔离但平台二进制文件不可用，执行将回退到 `logical` 并在运行结果中记录一条 caveat。远程 provider（`container` 和 `vm`）**不会回退**，缺少 SDK 或凭据时直接报错。命令必须已安装在远程运行环境中，或随工作区提供；宿主可执行文件路径不能直接复用。
:::

**示例**

::: code-group

```bash [默认运行]
micro-eval run
```

```bash [降低并发数]
# 当 agent 内存占用较高时使用
micro-eval run --max-concurrency 2
```

```bash [Dry run — 检查计划而不执行]
micro-eval run --dry-run
```

```bash [CI 使用 JSON 输出]
micro-eval run --format json
```

```bash [自定义配置]
micro-eval run --config ./experiments/finetune.yaml --max-concurrency 8
```

:::

**传递 secrets**

```bash
# Secrets 会被转发给 agent 子进程，并从所有日志中脱敏
export MICRO_EVAL_SECRET_API_KEY=sk-...
micro-eval run
```

**输出位置**

```
.micro-eval/
└── runs/
    └── <run-id>/
        ├── run.json          # RunResult（scores、decisions、caveats）
        ├── matrix.json       # 完整 ResultMatrix
        └── artifacts/        # 每个 cell 的 stdout、stderr、diffs
```

**退出码**

| 代码 | 含义 |
|------|------|
| `0` | 所有 cell 已完成（部分 cell 的得分可能为 0；请检查矩阵）。 |
| `1` | 执行错误 — agent 启动失败、文件系统错误或未处理的异常。 |
| `2` | 校验失败 — 配置或任务 schema 错误导致运行未能启动。 |

---

## Subject roots

配置里的 `subject` 声明由 **root 别名**加相对路径组成。root 一律显式登记——`eval.yaml` 中不允许出现自由格式的绝对路径。

**默认 roots**

| 别名 | 目录 | 说明 |
|------|------|------|
| `project` | 项目根目录（Team Server 下为每个 workspace 自己的目录） | 保留别名；始终存在，不能重复声明。 |
| `claude-user` | `~/.claude/skills` | 仅在目录实际存在时登记。 |
| `agents-user` | `~/.agents/skills` | 仅在目录实际存在时登记。 |
| `codex-user` | `~/.codex/skills` | 仅在目录实际存在时登记。 |

**用 `--subject-root ALIAS=PATH` 显式登记**（可重复；`run`、`validate`、`build-plan`、`serve` 都接受）：

- 传入任何一个 `--subject-root` 即**替换**三个用户级默认 root；生效的只有 `project` 加传入项。
- 别名需匹配 `^[a-z][a-z0-9-]{0,31}$`；`project` 为保留别名。相对路径以当前工作目录为基准，`~` 会被展开。
- root 本身可以是软链（登记时解析一次并固定）；root **之下**任何层级的软链一律拒绝——这类条目在 `micro-eval subjects list` 中以 `skipped`（原因 `symlink`）出现，而不是可选项。
- 显式传入但尚不存在的目录会被保留，建成之前仅显示为不可用；与服务器 data root 重叠的 root 会被 `serve` 拒绝。

Team Server 使用相同规则，其 roots 是服务器端目录，由 `serve` 持久化到 `server.json`（见 [Team Server 指南](/zh/guide/team-server)）。

---

## micro-eval list

列出 `.micro-eval/runs/*/run.json` 下发现的运行记录。可用于查找传递给 `micro-eval report` 的 `RUN_ID`。

**语法**

```
micro-eval list [OPTIONS]
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--format` | `text` \| `json` | `text` | 输出格式。 |

**示例**

::: code-group

```bash [人类可读的表格]
micro-eval list
```

```bash [机器可读的列表]
micro-eval list --format json
```

:::

**文本输出示例**

```
RUN ID                                STARTED              TASKS  CONFIGS  STATUS
run-20260615-143022-a1b2c3d4          2026-06-15 14:30:22      3        2  complete
run-20260614-091045-f9e8d7c6          2026-06-14 09:10:45      5        2  complete
run-20260613-172300-11223344          2026-06-13 17:23:00      3        3  partial
```

**退出码**

| 代码 | 含义 |
|------|------|
| `0` | 列表已打印（若没有运行记录则为空）。 |
| `1` | 错误 — `.micro-eval/` 目录不存在或不可读。 |

---

## micro-eval report

渲染已完成运行的 ResultMatrix，包括每个 cell 的得分、聚合统计、candidate 相对 baseline 的 task 级比较、总体 decision、caveats 以及 artifact 引用。

**语法**

```
micro-eval report [OPTIONS]
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--run RUN_ID` | string | _（最新运行）_ | 来自 `micro-eval list` 的运行标识符。默认为最近一次运行。 |
| `--format` | `text` \| `json` \| `html` | `text` | 输出格式。`html` 会写入一个独立的报告文件。 |
| `--output PATH` | path | `report.html` | 使用 `--format html` 时的目标文件路径。 |

**报告中的成本**

统计表按列显示成本及来源。只有部分 cell 有成本时，金额显示为 `at least $X (x/y cells, source)`（至少 $X），表后有一行整次运行合计。Claude Code 上报的成本（`agent_reported`）后会附一句说明：订阅制下它可能是名义值，不是账单。LLM judge 的成本不计入。

**Decision 状态**

| 状态 | 含义 |
|------|------|
| `improved` | 新配置在所有任务上得分更高。 |
| `regressed` | 新配置在所有任务上得分更低。 |
| `mixed` | 部分任务改善，部分任务退步。 |
| `inconclusive` | 差异在噪声阈值以内。 |
| `not_comparable` | 两次运行使用了不同的 workspace 快照或任务集。 |
| `needs_human_review` | LLM judge 置信度低于阈值；需要人工标注。 |

**示例**

::: code-group

```bash [最新运行，文本格式]
micro-eval report
```

```bash [指定运行，JSON 格式]
micro-eval report --run run-20260615-143022-a1b2c3d4 --format json
```

```bash [HTML 报告输出到文件]
micro-eval report --format html --output ./reports/2026-06-15.html
```

```bash [HTML 输出到自定义路径]
micro-eval report \
  --run run-20260615-143022-a1b2c3d4 \
  --format html \
  --output /tmp/eval-report.html
```

:::

**文本输出示例**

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

**退出码**

| 代码 | 含义 |
|------|------|
| `0` | 报告渲染成功。 |
| `1` | 错误 — 运行 ID 未找到，或输出路径不可写。 |
| `2` | 运行数据损坏或缺少必填字段。 |

---

## micro-eval apply-evaluation

将一次人工评测应用到某个运行 cell，并重新计算该运行的 decision。从 stdin 读取 JSON payload，将得到的 evaluation、evidence 与更新后的 decision 以 JSON 形式写入 stdout。这与 Web UI 复核页面在审核者提交 pass/fail 判定时走的是同一条代码路径——同时也可直接用于脚本或 CI。

**语法**

```
micro-eval apply-evaluation --run-id RUN_ID --cell-id CELL_ID [--tag TAG ...]
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--run-id` | string | _（必填）_ | 来自 `micro-eval list` 的运行标识符。 |
| `--cell-id` | string | _（必填）_ | 运行的 ResultMatrix 中的 cell 标识符。 |
| `--tag` | string，可重复 | _（无）_ | 本次评审的失败标签（`^[a-z0-9][a-z0-9_-]{0,39}$`，最多 10 个不同标签，重复项会去掉）。标签不合格或超过上限时以退出码 1 结束且不写入；错误信息只指出第几个标签，不回显标签原文。标签不改变 verdict。 |

**Stdin payload**

| 字段 | 类型 | 描述 |
|------|------|------|
| `pass_fail` | boolean | 该 cell 的总体 pass/fail 判定。 |
| `score` | number | 可选的单一标量得分。 |
| `scores` | object | 可选的分维度得分。 |
| `comment` | string | 审核者评论。 |
| `evaluator` | string | 审核者身份，默认为 `"human"`。 |
| `failure_tags` | string[] | 可选的失败标签；先于 `--tag` 的值合并。 |

**示例**

::: code-group

```bash [提交带评论的 pass 判定]
echo '{"pass_fail": true, "comment": "Matches rubric", "evaluator": "alice"}' \
  | micro-eval apply-evaluation --run-id run-20260615-143022-a1b2c3d4 --cell-id cell-003
```

:::

**输出示例**

```json
{"evaluation": {...}, "evidence": {...}, "decision": {...}}
```

**退出码**

| 代码 | 含义 |
|------|------|
| `0` | 评测应用成功，decision 已重新计算。 |
| `1` | stdin 上的 JSON 无效，或运行/cell 未找到。 |

---

## micro-eval ui

启动本地 Next.js Web UI。UI 直接从 `.micro-eval/` JSON 文件读取运行数据，不会向外部传输任何数据。

::: warning
`micro-eval ui` 需要包含 `ui/` 目录的仓库源码检出，并已安装 Node.js 依赖（`cd ui && npm install`）。仅通过 pip 安装时此命令不可用。
:::

**语法**

```
micro-eval ui [OPTIONS]
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--port N` | int | `3000` | Next.js 开发服务器的本地端口。 |

**环境变量**

| 变量 | 描述 |
|------|------|
| `MICRO_EVAL_PROJECT_ROOT` | UI 应读取其 `.micro-eval/` 目录的项目绝对路径。默认为当前工作目录。 |

**示例**

::: code-group

```bash [默认端口]
micro-eval ui
```

```bash [自定义端口]
micro-eval ui --port 4000
```

```bash [指向另一个项目]
MICRO_EVAL_PROJECT_ROOT=/path/to/my-agent-project micro-eval ui --port 3000
```

:::

启动后，在浏览器中打开 [http://localhost:3000](http://localhost:3000)。

::: tip
当新的运行完成时，UI 会热重载。你可以在一个终端标签页中保持 UI 运行，同时在另一个标签页中运行 `micro-eval run`。
:::

**退出码**

| 代码 | 含义 |
|------|------|
| `0` | 服务器正常停止（例如 Ctrl-C）。 |
| `1` | 错误 — `ui/` 目录未找到、Node.js 未安装，或端口已被占用。 |

---

## 团队服务器命令

以下命令需要 v0.4.0+，用于管理共享内网服务器、workspace、模板和运行队列。所有 `--data-root` 选项的默认值均为 `~/.micro-eval-server`。

::: tip 仅限内网使用
团队服务器**没有认证机制，也没有 RBAC**。它为私有网络上 1–20 人的受信团队而设计。请勿在公网接口上暴露该服务器。
:::

---

### micro-eval serve

启动团队服务器：将 Next.js 前端和 Python 运行 worker 作为两个协同进程运行。这是团队共享使用的主要入口。

**语法**

```
micro-eval serve [OPTIONS]
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--port N` | int | `3000` | Next.js 服务器的端口。 |
| `--host HOST` | string | `0.0.0.0` | Next.js 服务器的绑定地址。 |
| `--data-root PATH` | path | `~/.micro-eval-server` | 服务器侧数据的根目录（workspace、队列、模板）。 |
| `--subject-root ALIAS=PATH` | string（可重复） | _（默认 roots）_ | 登记服务器端 subject root；见 [Subject roots](#subject-roots)。 |
| `--quick-compare-max-tools {edit,web,shell}` | choice | `edit` | 快速比较可请求的最高工具档位；每次启动写入 `server.json`（不带该参数即恢复 `edit`）。见 [Team Server](/zh/guide/team-server#quick-compare-tool-ceiling)。 |

**描述**

`micro-eval serve` 同时启动两个进程并保持它们运行。停止时（Ctrl-C）会同时关闭两个进程。如需独立管理 worker，可用 `micro-eval serve` 启动前端，用 `micro-eval worker` 启动 worker。

首次启动时，生成的 `server.json` 默认允许本机 hostname、FQDN 和 `--host` 绑定地址在服务端口上的 Host 值；loopback 值也始终允许。启动日志会打印实际生效的 Host 白名单。如需接受其他名称，请将其 `name:port` 值加入 `server.json` 的 `allowed_hosts` 后重启。已有的显式列表会保持原样。

生效的 subject roots 在每次启动时重新计算并写入 `server.json` 的 `subject_roots` 键（与 `--host`/`--port` 一致：不带 `--subject-root` 重启即恢复默认用户级 roots）。worker、运行入队与 Team Server 预览统一读取这份登记。启动日志会打印生效 roots 的摘要；以默认 roots 绑定非回环地址时，还会额外警告操作者的个人 skill 会被全体成员看到。与 data root 重叠的 root 会被拒绝。

**示例**

::: code-group

```bash [默认]
micro-eval serve
```

```bash [自定义端口]
micro-eval serve --port 8080
```

```bash [自定义数据根目录]
micro-eval serve --data-root /srv/micro-eval
```

:::

**退出码**

| 代码 | 含义 |
|------|------|
| `0` | 两个进程均已正常停止。 |
| `1` | 错误——端口已被占用、数据根目录不可写，或缺少 Node.js。 |

---

### micro-eval worker

将运行 worker 作为独立进程启动。worker 从 SQLite 队列中取出任务并逐一执行（run 内部的 cell 仍使用 `--max-concurrency`）。

**语法**

```
micro-eval worker [OPTIONS]
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--data-root PATH` | path | `~/.micro-eval-server` | 与服务器共享的根目录。 |

**描述**

在双进程模式下，在一个终端运行 `micro-eval serve --port N`，在另一个终端运行 `micro-eval worker`。worker 轮询 SQLite 队列（`<data-root>/queue.db`）以获取新任务。队列始终只有**一个** worker——所有 run 串行执行。

**退出码**

| 代码 | 含义 |
|------|------|
| `0` | worker 正常停止。 |
| `1` | 错误——`data-root` 未找到或队列数据库不可访问。 |

---

### micro-eval workspace create

在服务器数据根目录下创建新的 workspace。

**语法**

```
micro-eval workspace create [OPTIONS]
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--name TEXT` | string | _（必填）_ | 人类可读的 workspace 名称。 |
| `--owner TEXT` | string | _（必填）_ | workspace 所有者的成员标识。 |
| `--template ID` | string | `null` | 用于初始化 workspace 的模板 ID。 |
| `--description TEXT` | string | `null` | 可选描述。 |
| `--data-root PATH` | path | `~/.micro-eval-server` | 服务器数据根目录。 |

**示例**

```bash
micro-eval workspace create --name "PR Review Eval" --owner alice --template claude-code-v1
```

---

### micro-eval workspace list

列出所有 workspace。

**语法**

```
micro-eval workspace list [OPTIONS]
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--all` | 标志 | `false` | 包含已归档的 workspace。 |
| `--data-root PATH` | path | `~/.micro-eval-server` | 服务器数据根目录。 |

---

### micro-eval workspace update

更新 workspace 元数据。

**语法**

```
micro-eval workspace update WORKSPACE_ID [OPTIONS]
```

**参数**

| 参数 | 描述 |
|------|------|
| `WORKSPACE_ID` | Workspace 标识符。 |

**选项**

| 选项 | 类型 | 描述 |
|------|------|------|
| `--name TEXT` | string | 新 workspace 名称。 |
| `--description TEXT` | string | 新描述。 |
| `--status STATUS` | `active` \| `archived` | 生命周期状态。 |
| `--data-root PATH` | path | 服务器数据根目录。 |

---

### micro-eval workspace delete

删除 workspace 及其所有运行数据。**不可恢复。**

**语法**

```
micro-eval workspace delete WORKSPACE_ID [OPTIONS]
```

**参数**

| 参数 | 描述 |
|------|------|
| `WORKSPACE_ID` | Workspace 标识符。 |

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--force` | 标志 | `false` | 跳过确认提示。 |
| `--data-root PATH` | path | `~/.micro-eval-server` | 服务器数据根目录。 |

---

### micro-eval workspace enqueue

在一次加锁步骤中构建 workspace 的运行计划并加入服务器队列。Team Server UI 在你确认 **Enqueue Run** 时调用的就是它；加 `--dry-run` 只构建计划并连同准入 digest 一起输出（即 UI 的预览）。

**语法**

```
micro-eval workspace enqueue WORKSPACE_ID [OPTIONS]
```

**参数**

| 参数 | 描述 |
|------|------|
| `WORKSPACE_ID` | Workspace 标识符。 |

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--owner TEXT` | string | — | 提交运行的成员（非 `--dry-run` 时必填）。 |
| `--expected-plan-digest TEXT` | string | — | 除非新构建的计划具有该 digest（由 `--dry-run` 打印），否则拒绝。 |
| `--dry-run` | 标志 | `false` | 只打印 `{"plan_digest", "plan"}`，不入队。 |
| `--data-root PATH` | path | `~/.micro-eval-server` | 服务器数据根目录。 |

**输出**

成功时在 stdout 打印入队的 job JSON。拒绝时在 stderr 打印一个 JSON 对象（`{"error": "<kind>", ...}`）并以非零退出：`workspace_not_found`（1）、`queue_full`（2）、`workspace_not_active`（3）、`plan_build_failed`（4）、`plan_changed`（5）、`workspace_unavailable`（6）。准入条件：workspace 处于 active、`output_dir: .micro-eval/runs`、task 路径留在 workspace 内且不经过 symlink、队列有空位（`server.json` 的 `max_queue_size`）。

enqueue 命令没有 `config_overrides` 选项。请先修改 workspace 配置，再预览并入队；Team Server HTTP 端点对包含 `config_overrides` 的请求返回 `400`，job 入队成功时返回 `202 Accepted`。

---

### micro-eval workspace quick-compare

从 stdin 读取一个 JSON 请求，创建快速比较 workspace 并入队——这是 Team Server 首页快速比较表单背后的命令（见[快速比较](/zh/guide/quick-compare)）。请求体为 `{"a": <subject id|null>, "b": <subject id|null>, "prompt": string, "repetitions"?: 1|3}`：两个键都必须出现（"不挂载"用 `null`）、至少一侧要挂 subject、subject id 必须能按服务器注册的 roots 解析（`project:` 前缀会被拒绝），`repetitions` 只接受整数 `1` 或 `3`。prompt 永不进入 argv，生成的列使用固定的组件字段（`harness: claude-code`，档位写入 `params.allowed_tools`，不写 argv）；两者都不能通过该命令修改。

**命令格式**

```
# --data-root 必须与你启动 `micro-eval serve` 时使用的数据根目录一致：
# subject roots 从该目录的 server.json 读取。省略时回退到
# ~/.micro-eval-server——那是另一台服务器的 workspace；而且按快速比较
# 指南的警告，$HOME 下的数据根目录不满足指令文件隔离。
echo '{"a": null, "b": "agents-user:my-skill", "prompt": "hi"}' \
  | micro-eval workspace quick-compare --owner alice \
      --data-root /data/eval-server
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|--------|------|---------|-------------|
| `--owner TEXT` | string | —（必填） | 以哪位成员的身份创建 workspace。 |
| `--data-root PATH` | path | `~/.micro-eval-server` | 服务器数据根目录，其 `server.json` 保存 subject roots。 |

**输出**

成功时向 stdout 输出创建的 job JSON（`workspace_id`、`workspace_name`、`job_id`、`status`、`position`、`plan_digest`，以及按列的 `configurations` id/role/subject 映射）。拒绝时向 stderr 输出一个 JSON 对象（`{"error", "kind"}`）并以非零码退出；kind 包括 `validation`、`queue_full`（附已创建的 `workspace_id`，供稍后手动入队）、`plan_build_failed`、`workspace_unavailable` 和 `internal`。除 `queue_full` 外，其余失败都会回滚刚创建的 workspace。

---

### micro-eval template create

从本地目录创建模板。模板创建后为只读；如需替换内容，请使用 `template update`。

**语法**

```
micro-eval template create SOURCE_DIR [OPTIONS]
```

**参数**

| 参数 | 描述 |
|------|------|
| `SOURCE_DIR` | 包含模板文件的本地目录路径。 |

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--id ID` | string | _（必填）_ | 唯一模板标识符（slug）。 |
| `--name TEXT` | string | _（必填）_ | 人类可读的模板名称。 |
| `--description TEXT` | string | `null` | 可选描述。 |
| `--data-root PATH` | path | `~/.micro-eval-server` | 服务器数据根目录。 |

**示例**

```bash
micro-eval template create ./my-eval-template --id claude-code-v1 --name "Claude Code v1"
```

---

### micro-eval template update

用本地目录中的新版本替换模板内容。

**语法**

```
micro-eval template update TEMPLATE_ID SOURCE_DIR [OPTIONS]
```

**参数**

| 参数 | 描述 |
|------|------|
| `TEMPLATE_ID` | 模板标识符。 |
| `SOURCE_DIR` | 更新后的模板目录路径。 |

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--data-root PATH` | path | `~/.micro-eval-server` | 服务器数据根目录。 |

---

### micro-eval template list

列出所有模板。

**语法**

```
micro-eval template list [OPTIONS]
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--data-root PATH` | path | `~/.micro-eval-server` | 服务器数据根目录。 |

---

### micro-eval template delete

删除模板。从该模板创建的 workspace 不受影响。

**语法**

```
micro-eval template delete TEMPLATE_ID [OPTIONS]
```

**参数**

| 参数 | 描述 |
|------|------|
| `TEMPLATE_ID` | 模板标识符。 |

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--data-root PATH` | path | `~/.micro-eval-server` | 服务器数据根目录。 |

---

### micro-eval build-plan

从 `eval.yaml` 构建 `RunPlan` 并将解析后的 JSON 输出到 stdout。服务器入队任务时在内部使用；也可用于调试。

**语法**

```
micro-eval build-plan [OPTIONS]
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--workspace ID` | string | _（必填）_ | 用于解析计划的 workspace ID。 |
| `--overrides JSON` | string | `null` | 在 workspace 的 `eval.yaml` 之上应用的字段覆盖 JSON 字符串。 |
| `--subject-root ALIAS=PATH` | string（可重复） | _（无）_ | 登记一个额外的 subject root；见 [Subject roots](#subject-roots)。 |

**示例**

```bash
micro-eval build-plan --workspace ws-abc123 | jq '.cells | length'
```

---

### micro-eval subjects list

以一个 JSON 对象列出生效 roots 下可选的 subject。只读：不写文件、不启动子进程。用它确认配置 `subject` 可引用的确切 `root` 别名与相对路径。

**语法**

```
micro-eval subjects list (--project DIR [--subject-root ALIAS=PATH ...] | --data-root DIR)
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--project PATH` | path | _（无）_ | 本地项目根目录；roots 包含 `project` 加默认用户级目录（或 `--subject-root` 传入项）。 |
| `--data-root PATH` | path | _（无）_ | Team Server 数据根目录：只列出 `serve` 持久化的 roots（不含 `project`）。 |
| `--subject-root ALIAS=PATH` | string（可重复） | _（无）_ | 仅与 `--project` 搭配；替换默认用户级 roots。 |

**输出形状**

```json
{
  "schema_version": "1.0",
  "roots": [{"alias": "claude-user", "available": true, "subject_count": 1, "truncated": false}],
  "subjects": [
    {"id": "claude-user:review-helper", "alias": "claude-user", "relative_path": "review-helper",
     "name": "review-helper", "version": "1.2", "digest": "<64 位 hex>"}
  ],
  "skipped": [{"alias": "claude-user", "relative_path": "dbs-foo", "reason": "symlink"}],
  "skipped_truncated": false,
  "truncated": false
}
```

`subjects` 中每个条目只有六个字段（`id` 为 `<alias>:<relative_path>`）；同一个 skill 经两个 root 引用时按别名各出现一次，`digest` 相同。可见但不可选的条目——软链 skill（包括指向另一个 root 的软链）、`.git` 等保留名、超大或不可读的候选——以自身位置和原因记入 `skipped`，永不输出链接目标。命中已声明 secret 的名称会被脱敏（原因 `redacted`）且不可选；响应无法表示的目录名（控制字符、反斜杠、非 UTF-8 字节）替换为固定占位符 `<invalid-name>`。root 的可用性按登记逐个报告：不存在的 root 显示 `available: false` 和空列表。失败时向 stderr 输出一个 JSON 对象（`{"error", "kind"}`），退出码为 1。

---

### micro-eval harness list

以一个 JSON 对象输出 harness 目录（`claude-code`、`codex-cli`、`echo`、`custom`）。只读：不写文件，不启动子进程。

```
micro-eval harness list --format json
```

输出：`{"schema_version": "1.0", "harnesses": [...]}`。每个 harness 含 `id`、`display_name`、`params`（每项有 `name`、`type`、`default`、`choices`、`minimum`、`maximum`、`description`）、`supported_subject_kinds`、`model_suggestions`、`accepts_model`、`cost_self_report`。`micro-eval validate` 还会逐列打印由 harness 派生的 argv（文本模式为 `Argv: <id>` 行；`--format json` 输出 `columns`，含 `harness`、`model`、有效 `params` 与 `argv`，`custom` 与 argv 式的列 `argv` 为 `null`）。

---

### micro-eval config preview

预览一份配置草稿，不保存。从 stdin 读一个 JSON 对象（JSON 形式的 `eval.yaml` 文档，含 `configurations[]` 或 `matrix`；`matrix` 草稿会被展开，错误路径形如 `matrix.<key>[<index>]`），不写任何文件，输出一个 JSON 对象。它与 `micro-eval validate` 走同一套 loader 与 planner，所以同一份文档的 argv、错误和 warnings 与 validate 的结果一致。任务文件与 subject roots 以 `--project` 为基准解析。

```
micro-eval config preview --project DIR < draft.json
```

| 选项 | 说明 |
|---|---|
| `--project DIR` | 项目根目录；任务文件与 `project` subject root 以它为基准（必填） |
| `--data-root DIR` | Team Server 模式：严格的工作区路径与 server 注册的 subject roots |
| `--subject-root ALIAS=PATH` | subject root，可重复；替换默认的用户级 roots（不能与 `--data-root` 同用） |

输出：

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

`argv` 是脱敏后的派生 argv（`custom` 与 argv 式的列为 `null`）。`differing_dimensions` 对除 baseline 外的每一列，列出与 baseline 列不同的维度（`harness` 或折叠后的 `agent`、`model`、`params`、`subject`、`environment`）；baseline 列自身、以及草稿有错误时为 `null`。baseline 取唯一的 `role: baseline` 列，没有就取第一列。即使别的列有错，已解析成功的列仍会列出。`errors[].path` 是字段路径，如 `configurations[1].params`；空串表示文档级错误。输出中不会出现任何已声明的 secret 值（宿主 `MICRO_EVAL_SECRET_*` 或内联的 `agent.env`）。

退出码：`0` 草稿有效；`3` 草稿有错误（上面的结果在 stdout）；`1` 预览本身失败（stdin 不是 JSON 对象、超过 1 MiB、项目目录无效、内部错误；stderr 输出一个 `{"error", "kind"}` JSON 对象）。`2` 是常规的用法错误。

---

### micro-eval pairwise

两列 run 的盲评后端——并排比较页背后的命令组。两个子命令都从 stdin 读取单个 JSON 对象、向 stdout 输出一个 JSON 对象；失败时向 stderr 输出 `{"error", "kind", "reason"}` 并以退出码 1 结束。消息永不含绝对路径或列身份。请在持有该 run 的项目目录中执行。

**micro-eval pairwise view --run-id RUN_ID**

stdin：`{"evaluator": "<成员名>"}`。stdout：盲评视图——成对的 `left`/`right` 两侧（不透明槽位、位置随机、各为 `{status, cost, text, truncated}`），加上 `total_pairs`、`voted_pairs`、`skipped_pairs`；只要还有 pair 未投，视图不含任何列身份。全部投完后视图切换为已揭示，并包含槽位到 configuration 的映射。

**micro-eval pairwise vote --run-id RUN_ID**

stdin：`{"pair_id": string, "winner": "left"|"right"|"same", "comment": string, "evaluator": "<成员名>", "left_failure_tags": string[], "right_failure_tags": string[]}`（两个标签列表都可省略；每个列表写入该侧所示 cell 的那条人工评分）。标签不合格时以原因 `invalid_failure_tags` 失败且不写入。落两条人工评分记录（胜者 pass、败者 fail；`same` 两条都 pass），带 `evaluator_meta.pairwise_vote`。stdout：不含身份字段的投票响应。同一成员对同一对重复投票以 kind `conflict` 失败。

---

### micro-eval queue status

显示运行队列的当前状态。

**语法**

```
micro-eval queue status [OPTIONS]
```

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--data-root PATH` | path | `~/.micro-eval-server` | 服务器数据根目录。 |

**输出示例**

```
Queue: 2 queued, 1 running, 14 done
Running: job-20260619-001 (workspace: ws-abc123, owner: alice, started 4m ago)
Queued:
  job-20260619-002  ws-def456  bob   enqueued 2m ago
  job-20260619-003  ws-ghi789  carol enqueued 1m ago
```

---

### micro-eval queue cancel

取消排队或运行中的任务。

**语法**

```
micro-eval queue cancel JOB_ID [OPTIONS]
```

**参数**

| 参数 | 描述 |
|------|------|
| `JOB_ID` | 来自 `micro-eval queue status` 的任务标识符。 |

**选项**

| 选项 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `--data-root PATH` | path | `~/.micro-eval-server` | 服务器数据根目录。 |

**描述**

对于**排队中**的任务，取消立即生效。对于**运行中**的任务，将记录取消请求；worker 完成当前 cell 后停止，任务状态变为 `cancelled`。

**退出码**

| 代码 | 含义 |
|------|------|
| `0` | 取消请求已记录。 |
| `1` | 任务 ID 未找到，或任务已处于终态（`done`、`failed`、`cancelled`）。 |

---

## 全局选项

以下选项被所有命令接受：

| 选项 | 描述 |
|------|------|
| `--help` | 显示帮助文本并退出。 |
| `--version` | 打印 `micro-eval` 版本并退出。 |

```bash
micro-eval --version
# micro-eval 0.6.0
```

---

## 环境变量参考

| 变量 | 使用者 | 描述 |
|------|--------|------|
| `MICRO_EVAL_CONFIG` | 所有命令 | 未传入 `--config` 时的默认配置路径。 |
| `MICRO_EVAL_PROJECT_ROOT` | `ui` | UI 读取其 `.micro-eval/` 的根目录。 |
| `MICRO_EVAL_SECRET_*` | `run` | 转发给 agent 子进程的 secrets；从日志中自动脱敏。 |
| `LANGFUSE_PUBLIC_KEY` | `run` | 可选的 Langfuse 可观测性（cost/latency tracing）。 |
| `LANGFUSE_SECRET_KEY` | `run` | 可选的 Langfuse 可观测性。 |
| `LANGFUSE_HOST` | `run` | 可选的 Langfuse host 覆盖。 |

::: danger
永远不要在 `eval.yaml` 中硬编码 secrets。请使用 `MICRO_EVAL_SECRET_*` 环境变量。其值在捕获文本持久化前脱敏；二进制产物不做脱敏，并保留 warning。
:::

---

## 快速参考

```bash
# 生成脚手架
micro-eval init

# 运行前校验
micro-eval validate

# 执行
micro-eval run --max-concurrency 4

# 查找运行 ID
micro-eval list

# 读取报告
micro-eval report --run <RUN_ID> --format html --output report.html

# 打开本地 Web UI
micro-eval ui

# --- 团队服务器（v0.4.0+）---

# 启动团队服务器（Next.js + worker）
micro-eval serve --port 3000

# 管理 workspace
micro-eval workspace create --name "My Eval" --owner alice
micro-eval workspace list
micro-eval workspace update <WORKSPACE_ID> --status archived

# 管理模板（仅 CLI，浏览器中为只读）
micro-eval template create ./my-template --id my-tmpl --name "My Template"
micro-eval template list

# 查看队列
micro-eval queue status
micro-eval queue cancel <JOB_ID>
```
