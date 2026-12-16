# eval.yaml Schema 参考

每个 micro-eval 项目都由一个 `eval.yaml` 文件驱动。该文件声明评测对象（任务）、评测方式（配置）以及结果可信的条件（守护规则、评测契约）。

::: tip 文件位置
按惯例，`eval.yaml` 位于项目根目录，与 tasks 目录并列。运行 `micro-eval init` 可生成带注释的起始文件。
:::

## 最小示例

```yaml
project_name: my-agent-eval
description: Compare v1 vs v2 of my coding agent

configurations:
  - id: v1-baseline
    name: "Agent v1 (baseline)"
    role: baseline
    agent:
      command: ["python", "agent_v1.py"]

  - id: v2-candidate
    name: "Agent v2 (candidate)"
    role: candidate
    agent:
      command: ["python", "agent_v2.py"]

tasks_dir: tasks
```

## 完整注释示例

```yaml
project_name: coding-agent-eval
description: "Phase 3 evaluation: tool-use improvements"

configurations:
  - id: gpt4o-baseline
    name: "GPT-4o (baseline)"
    role: baseline
    repetitions: 3
    agent:
      name: coding-agent
      command: ["uv", "run", "agent.py", "--model", "gpt-4o"]
      input_mode: stdin
      output_mode: stdout
      timeout_s: 120.0
      env:
        LOG_LEVEL: "info"
      required_secrets:
        - MICRO_EVAL_SECRET_OPENAI_KEY
    parameters:
      temperature: 0.0

  - id: sonnet-candidate
    name: "Claude Sonnet (candidate)"
    role: candidate
    repetitions: 3
    agent:
      name: coding-agent
      command: ["uv", "run", "agent.py", "--model", "claude-sonnet-4-5"]
      input_mode: stdin
      output_mode: stdout
      timeout_s: 120.0
      required_secrets:
        - MICRO_EVAL_SECRET_ANTHROPIC_KEY
    # 该列唯一的实验变量：一个 skill 目录，
    # 挂载到每个 cell workspace 的 .claude/skills/my-skill/。
    subject:
      kind: skill
      root: project
      path: skills/my-skill
      version: "1.2"

tasks_dir: tasks
output_dir: .micro-eval/runs

guardrails:
  max_concurrency: 4
  timeout_s: 300.0
  output_cap_bytes: 10485760
  artifact_cap_bytes: 52428800
  stop_on_cell_error: false
  randomize_execution_order: false

evaluation:
  comparison_subject: "tool-use accuracy on file tasks"
  task_set_version: "v1.2"
  success_criteria:
    - "exit code 0 on all tasks"
    - "no regressions vs baseline"
  decision_threshold: 0.05
  inconclusive_policy: warn
  min_repetitions: 3
  required_evaluators:
    - validator
    - judge
  denominator_policy: include_failed

trace:
  enabled: true
  provider: langfuse

judge:
  enabled: true
  provider: deepeval
  model: gpt-4o
  temperature: 0.0
  pass_threshold: 0.7
  required_secrets:
    - MICRO_EVAL_SECRET_OPENAI_KEY
```

---

## 顶层字段

| 字段 | 类型 | 默认值 | 是否必填 | 描述 |
|---|---|---|---|---|
| `project_name` | `string` | `"unnamed"` | 否 | 人类可读的项目标签，显示在报告和 UI 中。 |
| `description` | `string` | `""` | 否 | 显示在运行摘要和报告头部的自由文本描述。 |
| `configurations` | `ConfigurationSpec[]` | — | **是** | 一个或多个待评测的 agent 配置，至少需要一条。 |
| `defaults` | [`ProjectDefaults`](#environment-列级隔离) | `null` | 否 | 项目级默认值。目前只有 `defaults.environment`，作为所有没有自己 `environment` 的列的后备值。 |
| `tasks` | `string[]` | `[]` | 否 | 显式指定的 task YAML 文件路径列表。当与 `tasks_dir` 同时设置时优先生效。 |
| `tasks_dir` | `string` | `"tasks"` | 否 | 扫描 `*.yaml` task 文件的目录。当 `tasks` 非空时忽略此字段。 |
| `output_dir` | `string` | `".micro-eval/runs"` | 否 | 运行结果的写入目录。必须是不含 `..` 段的相对路径。 |
| `guardrails` | [`Guardrails`](#guardrails) | *(见下文)* | 否 | 应用于运行矩阵中每个 cell 的资源与安全限制。 |
| `evaluation` | [`EvaluationContract`](#evaluationcontract) | *(见下文)* | 否 | 结果比较方式及决策判定条件。 |
| `trace` | [`TraceConfig`](#traceconfig) | *(见下文)* | 否 | 用于捕获执行 trace 的可观测性设置。 |
| `judge` | [`JudgeConfig`](#judgeconfig) | *(见下文)* | 否 | 用于自动评分的 LLM-as-judge 配置。 |

---

## ConfigurationSpec

一个 configuration 对应结果矩阵中的一列——它完整指定了 agent 程序、参数，以及每个任务需要重复执行的次数。

```yaml{4,9-11,13-17}
configurations:
  - id: my-agent-v2          # 必填，路径安全的标识符
    name: "My Agent v2"      # 必填，显示名称
    role: candidate          # baseline 或 candidate
    repetitions: 3           # 每个 task 运行 3 次
    agent:
      command: ["python", "agent.py"]
    parameters:
      temperature: 0.2       # 通过环境变量或 stdin 元数据传递给 agent
      max_tokens: 1024
    subject:                 # 实验变量：要挂载的被测对象
      kind: skill
      root: project          # subject root 别名；默认 "project"
      path: skills/my-skill  # 该 root 内的相对路径
      version: "1.2"         # 仅作说明；以 SKILL.md frontmatter 为准
```

| 字段 | 类型 | 默认值 | 是否必填 | 描述 |
|---|---|---|---|---|
| `id` | `string` | — | **是** | 该 configuration 的唯一标识符。允许字符：`A-Z a-z 0-9 _ . : -`。用于文件路径和报告键名。 |
| `name` | `string` | — | **是** | 显示在 UI 和报告中的名称。 |
| `role` | `string \| null` | `null` | 否 | 将此 configuration 声明为 `baseline` 或 `candidate`。决策逻辑用于计算回退/改进。 |
| `repetitions` | `integer` | `1` | 否 | 该 configuration 下每个 task 的执行次数，范围 `1` 到 `100`。较高的值可降低方差。一次 run 的 cell 总数（task 数 × repetitions，对所有列求和）最多 2000，超出会报校验错误。 |
| `harness` | `string \| null` | `null` | 否 | 组件目录项：`claude-code`、`codex-cli`、`echo` 或 `custom`。省略表示 argv 式的列，按 `custom` 读取。见 [Harness 组件](#harness-组件)。 |
| `model` | `string \| null` | `null` | 否 | `claude-code`、`codex-cli` 的自由文本模型名（1-200 字符，不含控制字符）。`echo`、`custom` 不接受。 |
| `params` | `dict` | `{}` | 否 | harness 参数，按该 harness 的参数表校验。`claude-code` 与 `codex-cli` 有参数。 |
| `agent` | [`AgentSpec`](#agentspec) | — | `custom` 时**是** | agent 程序规格。`claude-code`、`codex-cli` 与 `echo` 的由系统派生，只可设置 `env`、`timeout_s`、`required_secrets`、`name`。 |
| `subject` | [`SubjectSpec`](#subjectspec) | `null` | 否 | 被测对象：在 agent 启动前挂载到 cell workspace 的 skill 目录。省略（或设为 `null`）表示不挂载。 |
| `environment` | [`EnvironmentSpec`](#environment-列级隔离) | `null` | 否 | 这一列自己的隔离等级、信任等级、网络策略和资源限制。没写的字段依次继承 `defaults.environment`、任务 `workspace` 上的旧字段。 |
| `mount` | [`MountSpec`](#custom-列的挂载规则) | `null` | 否 | 只用于 `harness: custom`（或旧 argv 式列）：声明你自己的程序从哪里读取每种 subject。其他 harness 写它会校验报错（`mount is only allowed for harness: custom`）。 |
| `skills_profile` | `dict` | `{}` | 否 | **已废弃。** 仅作说明的键值对，从未真正传递给 agent。非空值会产生校验警告；请改用 `subject` 声明。 |
| `parameters` | `dict` | `{}` | 否 | 该 configuration 的任意键值参数。存储在运行元数据中；agent 通过 stdin task 元数据或环境变量接收。 |

### Harness 组件

```yaml
configurations:
  - id: sonnet-plan
    harness: claude-code
    model: sonnet
    params:
      max_turns: 20
      permission_mode: plan
      allowed_tools: [WebSearch]
```

| Harness | 派生 argv（始终是列表，不经 shell） | 参数 |
|---|---|---|
| `claude-code` | `claude -p --setting-sources project --output-format json`，再依次追加 `--model=<model>`、`--permission-mode <mode>`、`--max-turns <n>`、`--allowedTools <a,b>` | `max_turns`（整数 1-200，默认 10）、`permission_mode`（`acceptEdits` 默认、`default`、`plan`）、`allowed_tools`（`WebSearch`、`WebFetch`、`Bash` 的子集） |
| `codex-cli` | `codex exec -c approval_policy="never" -s <sandbox>`，再追加 `--model=<model>`、`--skip-git-repo-check --ephemeral --color never -o {output_file} -`（prompt 从 stdin 读入） | `sandbox`（`workspace-write` 默认、`read-only`） |
| `echo` | `{python} -m micro_eval.harness.echo_agent`（把任务提示原样输出，结果确定） | 无 |
| `custom` | 你写的 `agent.command` | 无 |

- `agent.command`、`input_mode`、`output_mode` 只允许用于 `harness: custom`；其他 harness 写了会校验失败（`agent.command is only allowed for harness: custom`），值与派生值相同也一样。`params` 必须是映射（省略或 `null` 表示默认值）。未知参数、未知 harness id 都是错误；未知参数名一律不显示，错误信息只给出它的位置和允许的参数名。没有 `harness` 的旧列按 `custom` 读取。
- `model` 作为单个 `--model=<value>` 元素传入，所以像 `--dangerously-skip-permissions` 这样的值只会是模型名，不会被当成选项。`echo` 与 `custom` 不接受 `model`。
- `claude-code` 的 cell 输出取 stdout JSON 的 `result` 字段；脱敏后的原始 JSON 以紧凑形式存为产物 `harness-output.json`；超过 `artifact_cap_bytes` 时文件留空，并在 manifest 记 `warning=skipped_oversized`。stdout 不是带字符串 `result` 的 JSON 对象（或超时）时，原样显示 stdout。
- `codex-cli`（已用 `codex-cli 0.160.0` 验证）的 cell 输出取 Codex 经 `-o` 写出的文件；Codex 打到 stdout 和 stderr 的内容只作为 `stdout.txt` / `stderr.txt` 证据保存，文件缺失时报 `output_file_missing`。成本记为不可用。不提供 `danger-full-access`；需要的话请用 `custom` 列并自行承担风险。`codex-cli` 列可以挂载 `skill` 或 `instructions` subject，并在隔离的 Codex home 里运行，见 [Codex CLI：隔离 home 与 subject](#codex-cli-隔离-home-与-subject)。
- model 或 params 的值等于已声明的 secret 时，计划失败（`declared_secret_in_component`）。`allowed_tools` 含 `Bash` 且任务隔离为 `logical` 时，validate 给出 warning。
- `micro-eval validate` 逐列打印派生 argv；同一份 argv（已脱敏）写入 plan 和 `manifest.json` 的 `derived_argv`。
- 用 `micro-eval harness list --format json` 查看目录。
- 用 `micro-eval config preview --project <dir>`，把草稿以 JSON 从 stdin 传入，可看到每列的派生 argv、带字段路径的错误，以及与 baseline 列不同的维度，不会保存任何内容。

#### Codex CLI：隔离 home 与 subject

`codex-cli` 列上各 subject 的挂载位置：

| Subject kind | 挂载位置 | 说明 |
|---|---|---|
| `skill` | cell workspace 里的 `.agents/skills/<name>/` | Codex 读取项目级 skill 的位置（用 `codex-cli 0.160.0` 实测确定）。 |
| `instructions` | cell workspace 里的 `AGENTS.md` | 已有 `AGENTS.md` 时替换，规则与 Claude Code 的 `CLAUDE.md` 相同：`subject_mount` 记录 `replaced` 与 `replaced_sha256`，替换本身不算 agent 的改动，`AGENTS.md` 是软链时该 cell 报错且不跟随。 |
| `prompt` | 不支持 | `codex exec` 没有系统提示参数；校验失败：`harness codex-cli does not support subject kind 'prompt'`。 |

受保护名 `.agents` 下，只有 skill 自己的目标目录 `.agents/skills/<name>/` 允许引擎写入；agent 写入的文件、subject 自身内容、远程传输的跳过规则仍然把 `.agents`、`.codex` 当作受保护名。

每个 `codex-cli` cell 都在隔离的 Codex home 里运行，这样任何一列都看不到你的用户级 skill：

1. `CODEX_HOME` 指向 cell 私有目录（权限 0700），里面只有你的 Codex 登录文件 `auth.json` 的副本（权限 0600）；`HOME` 指向一个私有的空目录。两者都放在 cell 的私有输出暂存目录里，cell 结束时删除，不出现在任何产物、manifest、证据、日志或 stderr 摘要中（捕获的输出、工作区 diff、结果和错误信息里，它们的路径以及登录文件副本里每个较长的字符串值（包括 Codex 在 cell 中刷新出的新令牌）都会被脱敏）。登录文件取自你环境里设置的 `$CODEX_HOME/auth.json`，没设置则取 `~/.codex/auth.json`；只读取一次，有大小上限，不跟随软链。你的 `config.toml` 和全局 `~/.codex/AGENTS.md` 也不会被复制，所以请在列上设置 `model`。因此用户级 skill（`~/.codex/skills`、`~/.agents/skills`）对所有列都不可见；Codex 内置的系统 skill 可见，且每一列相同。
2. 副作用：agent 运行的工具读不到 `~/.gitconfig`、包管理器缓存等 home 目录里的配置。依赖这些配置的任务可能失败，影响对每一列相同。validate 和每个 cell 都会写明这一点：

   > codex-cli runs with an isolated CODEX_HOME (only a copy of auth.json) and an empty HOME: user-level skills are not visible to any column, and tools the agent runs cannot read ~/.gitconfig, package-manager caches or other home-directory config

3. 如果 Codex 在 cell 内刷新了登录令牌，micro-eval **不会**把新令牌写回 `~/.codex/auth.json`，也从不修改这个文件，只在该 cell 的快照门 caveats 里加一条 warning：

   > codex-cli: Codex changed its login file during this cell; the new token was not written back to your original login file, so you may need to run `codex login` again

   之后如果 `codex` 命令提示登录过期，请重新运行 `codex login`。
4. 找不到登录文件时，cell 不带登录文件运行（环境里的 API key 仍可能完成认证），该 cell 带这条 warning：

   > codex-cli: no Codex login file was found; the cell runs without one (an API key from the environment can still authenticate)

   登录文件是软链、不是普通文件、太大或读不出来时同样不复制，带这条 warning：

   > codex-cli: the Codex login file could not be read safely; the cell runs without it

`codex-cli` 列可以在 macOS（Seatbelt）上用 `isolation_level: os_policy`：沙箱可以读写该 cell 的隔离 home（它们位于本来就可写的 cell 输出暂存目录内），除此之外不放宽；profile 另外加了两条 Codex 启动所需的、针对 macOS 偏好设置服务的只读权限。远程 provider（Modal、E2B）不支持 Codex subject：远程传输会跳过 `.agents`，所以带 `subject` 的 `codex-cli` 列会在挂载期失败：`subject <root>:<path>: the harness of this column cannot mount subjects on remote providers`。不带 `subject` 的 `codex-cli` 列在远程 provider 上运行于全新的远程沙箱，里面本来没有你的用户级 skill，所以不创建隔离 home。

### `matrix:`（生成列）

不必逐列手写，声明 `matrix:` 后 loader 会把它展开成 `configurations:`。展开结果与手写文件完全相同（digest、plan、manifest 都一样）。同一个文件里不能同时出现 `matrix:` 和 `configurations:`。

```yaml
matrix:
  harnesses: [claude-code]
  models: [null, claude-sonnet-5-5]       # null 表示 harness 默认模型
  subjects:
    - null                                # 不挂载
    - {kind: skill, root: project, path: skills/frontend-design}
    - {kind: skill, root: project, path: skills/frontend-design-v2}
  params: [{id: turns10, max_turns: 10}]
  repetitions: 3
```

| 键 | 含义 |
|---|---|
| `harnesses` | 必填。harness id（`claude-code`、`codex-cli`、`echo`）。这里不能写 `custom`，custom 列请写在 `configurations:` 下。 |
| `models` | 模型字符串或 `null`。 |
| `subjects` | `null` 或 [`SubjectSpec`](#subjectspec) 映射；可选的 `id` 键给这个取值起名。 |
| `params` | 参数映射；可选的 `id` 键给这个取值起名。多于一个取值时每个都必须写 `id`。 |
| `environments` | 能识别但**暂不支持**：写任何非空值都是校验错误。 |
| `repetitions` | 1 到 100 的整数，用于每一列（默认 1）。 |

- 每种取值组合生成一列；省略的键只有一个默认取值。第一个组合是 `baseline`，其余是 `candidate`。
- 列 id：按 harness、model、subject、params 的顺序，把各取值的 id 用 `-` 连接。只有一个取值的键不进 id；所有键都只有一个取值时，id 就是 harness id。model 的 id 是把不安全字符换成 `-` 的模型文本（`null` 为 `default`）；subject 的 id 是目录名（`null` 为 `none`）；你写了 `id` 就用你写的。
- id 必须路径安全且不重复。冲突（例如不同目录下的两个同名 subject）会报错并指出冲突的两个组合；给这些取值写显式 `id` 即可。
- 最多 100 列。未知键是错误（错误信息只给出键的位置，不回显键的文字）。
- `micro-eval validate` 和 `micro-eval config preview` 会显示展开后的列及其 argv。Web 表单不编辑使用 `matrix:` 的文件，请在“高级”页签编辑。

### Environment 列级隔离

列上的 `environment` 与整个项目的 `defaults.environment` 使用同样的四个可选字段：

```yaml
defaults:
  environment: {network_policy: none}
configurations:
  - id: local
    harness: claude-code
  - id: sandboxed
    harness: claude-code
    environment: {isolation_level: os_policy, network_policy: full}
```

| 字段 | 取值 | 说明 |
|---|---|---|
| `isolation_level` | `logical`、`os_policy`、`container`、`vm` | 与任务 `workspace` 的同名字段取值相同。 |
| `trust_level` | `trusted`、`semi_trusted`、`untrusted`、`adversarial` | 与任务 `workspace` 的同名字段取值相同。 |
| `network_policy` | `full`、`allowlist`、`none` | 与任务 `workspace` 的同名字段取值相同。 |
| `resource_limits` | `{memory_mb, cpu_cores}` | 只有 `container` provider（Modal）会执行。在 `logical`、`os_policy` 或 `vm` 上写限制是校验错误，不会被静默忽略。 |

每个字段分别查找：列、`defaults.environment`、任务 `workspace` 上的旧隔离字段、`logical`。旧任务文件照常工作。列或 `defaults.environment` 覆盖了任务文件里写的不同值时，`validate` 会提示。

- 任务的 `setup` 在这一列自己的环境里执行。setup 在那里失败是单独的失败类型 `setup_failed`，在矩阵和结论里与 agent 失败分开显示。agent 在这个 cell 里没有运行，所以它在两种分母策略下都不计入通过率（也不计入样本数）；某一列的 cell 全部 setup 失败时，不给出结论。
- `run.json`（`same_start_snapshot.environments`）和 `manifest.json`（`environments`）按列和任务记录有效环境。
- 两列只有 `environment` 不同时，可比性维度报告 `environment`。
- 会话式任务只能用 `logical`；某一列解析出别的等级是校验错误。
- `matrix.environments` 暂未支持，请在每一列上写 `environment`。

### SubjectSpec

声明挂载到每个 cell workspace 的目录，位置为 `.claude/skills/<name>/`
（Claude Code 的项目级 skill 目录；`codex-cli` 列为 `.agents/skills/<name>/`），`<name>` 是 subject 目录的 basename。
挂载发生在 workspace setup 之后、agent 启动之前；挂载不会覆盖已存在的路径。
subject 只能来自已注册的 [subject
root](/zh/guide/team-server#subject-roots)；所有校验都在计划期、任何 cell
运行之前完成——未知 root 别名、绝对路径或穿越路径、root 以下任何层级的软链，
以及传输时会被静默跳过的条目都会被拒绝。

| 字段 | 类型 | 默认值 | 是否必填 | 描述 |
|---|---|---|---|---|
| `kind` | `"skill" \| "prompt" \| "instructions"` | — | **是** | `skill` 把 skill 目录挂载到 `.claude/skills/<name>/`。`prompt` 把一个 UTF-8 文件复制到 cell 私有的输出暂存目录，并传给 `--append-system-prompt-file`（不进 workspace，也不进 agent diff）。`instructions` 把一个 UTF-8 文件写成 `<workspace>/CLAUDE.md`（`codex-cli` 为 `AGENTS.md`），已有同名文件则替换。`prompt` 需要 `harness: claude-code`（或带 `mount.prompt` 规则的 custom 列）；`instructions` 需要 `claude-code` 或 `codex-cli`（或带 `mount.instructions` 规则的 custom 列）；其他 harness 声明它们会校验报错。custom 列挂载它自己的 [`mount`](#custom-列的挂载规则) 所声明的 kind。`codex-cli` 上 `skill` 挂载到 `.agents/skills/<name>/`，见 [Codex CLI：隔离 home 与 subject](#codex-cli-隔离-home-与-subject)。 |
| `root` | `string` | `"project"` | 否 | `path` 所解析的 subject root 别名。`project`（评测项目所在目录）始终存在；其他别名来自 `--subject-root` 或服务器注册的 roots。 |
| `path` | `string` | — | **是** | root 内的 POSIX 相对路径。不得以 `/` 开头、不含 `..` 段、不含 Windows 盘符前缀、不含控制字符，也不含 `.micro-eval`/`.git` 段；解析后的路径必须留在 root 内且不经过软链。 |
| `version` | `string \| null` | `null` | 否 | 仅作说明。skill 以 `SKILL.md` frontmatter 中的 `version` 为准，不一致时产生校验警告；`prompt` / `instructions` 没有 frontmatter，只记录声明值。 |

运行记录以证据形式保存挂载的 subject——kind、root 别名、相对路径、名称、版本、
内容摘要、文件数与字节数——按 configuration 存于
`same_start_snapshot.subjects`，按 cell 存于结果的 `subject_mount`（含
cell 内相对的 `mount_path`），并在 manifest 中为每个 cell 记录一条
`kind=subject_mount` 证据。证据从不含文件内容或主机路径。subject 内容在计划期
与 cell 启动之间发生变化时，该 cell 的快照门与 decision 会降级为
`not_comparable`。

`prompt` 与 `instructions` 的 subject 必须是单个普通 UTF-8 文件，大小不超过
`guardrails.artifact_cap_bytes`，路径解析规则与 skill 相同；软链、目录、超大文件或
非 UTF-8 内容在校验阶段就会被拒绝（错误信息不回显文件内容）。内容摘要包含 kind，
所以同一段文字作为 prompt 和作为 instructions 算两个不同变量。`instructions`
替换已有的 `CLAUDE.md` 时（`git_repo` 任务常见），该 cell 的 `subject_mount` 记录
`replaced: true` 与 `replaced_sha256`（旧内容的摘要，不记录内容）。替换本身不算
agent 的改动，不会出现在 agent diff 里；agent 之后对该文件的修改照常计入。
若 `CLAUDE.md` 是软链或父目录不是真实目录，该 cell 报错，不跟随。计划里记录的派生
argv 显示的是占位符 `{subject_file}`，不是主机路径。

::: warning 过渡期 harness 规则
没有 `harness` 的旧 argv 式列，且没有 `mount` 时，所有 `kind: skill` 的 subject 仍然挂载到
Claude Code 的 skill 位置，无论 agent 命令是什么；这类列声明 `prompt` 或 `instructions`
会校验报错（`subject kind '<kind>' is not supported on a custom column; only 'skill' is supported there`）。
若 `agent.command[0]` 不是 `claude`（即可能不读取 `.claude/skills/` 的 agent），校验会给出
warning 而不是报错，以保证既有的 argv-only 配置仍然合法。custom 列显式写
`mount: {skill: {target_dir: .claude/skills}}` 时行为与隐式规则完全相同，同样给出这条 warning。
确定性 echo fixture 通过设置 `agent.env.MICRO_EVAL_TEST_HARNESS: echo-subject` 抑制该 warning；
这个键只是测试标记，不改变挂载与证据。
:::

### custom 列的挂载规则

内置 harness 自己知道从哪里读取 subject。`harness: custom` 的列运行的是你自己的程序，所以由你用
`mount` 声明位置；每种 subject kind 对应一条可选规则：

```yaml
configurations:
  - id: wrapper
    harness: custom
    agent:
      command: ["python", "/abs/path/run-agent.py", "--prompt-file", "{subject_file}"]
    subject: {kind: prompt, path: subjects/tone.md}
    mount:
      skill: {target_dir: .agent/skills}       # skill 复制到 <workspace>/<target_dir>/<name>/
      instructions: {target_file: AGENT.md}    # 文件写到 <workspace>/<target_file>
      prompt: {}                               # 暂存文件经 {subject_file} 传入
```

| 规则 | 字段 | 行为 |
|---|---|---|
| `skill` | `target_dir` | skill 目录复制到 `<workspace>/<target_dir>/<name>/`。`target_dir` 不存在时会创建；已存在同名 `<name>` 目录不会被覆盖（cell 报错）。 |
| `instructions` | `target_file` | 文件写到 `<workspace>/<target_file>`，已有普通文件则替换，`replaced` / `replaced_sha256` 证据与 diff 基准和 Claude Code 的 `CLAUDE.md` 相同。它的父目录必须已在 workspace 中存在，否则该 cell 报错。 |
| `prompt` | 无（写 `{}`） | 文件复制到 cell 私有的输出暂存目录（不进 workspace，也不进 agent diff）。路径只通过 `agent.command` 里恰好等于 `{subject_file}` 的那个元素交给你的程序；占位符在执行时才替换，所以计划、manifest 和证据里只有占位符，没有主机路径。 |

规则：

- `mount` 只允许用在 `harness: custom` 的列和没有 `harness` 的旧 argv 式列（它们本来就按 custom 读取）。写在内置 harness 的列上报 `configuration '<id>': mount is only allowed for harness: custom`。未知键报 `mount has an unknown field (allowed: skill, instructions, prompt)`（`mount.skill` / `mount.instructions` / `mount.prompt` 同理），不会回显键名。空的 `mount: {}` 等同于没写。
- `target_dir`、`target_file` 必须是相对 POSIX 路径：不能以 `/` 或 `~` 开头，不含反斜杠，不含 `..`、`.` 或空段，最长 512 个字符，每一段只允许 POSIX 可移植文件名字符 `A-Z a-z 0-9 . _ -`（所以不能有 `:`、空格、控制字符和非 ASCII 字符），且任何一段都不能叫 `.git`、`.micro-eval`、`.scratch`、`.codex`、`.agents`，不区分大小写（引擎的受保护名；macOS 和 Windows 上 `.GIT` 就是 `.git`；`.claude/skills` 可以）。错误信息不回显出错的值：`mount.skill.target_dir must be a non-empty relative POSIX path`、`... must be a relative path (no leading '/', no '~', no backslash)`、`... must not contain empty, '.', or '..' segments`、`... may only use the characters A-Z, a-z, 0-9, '.', '_' and '-' in each segment`、`... must be at most 512 characters`、`... must not use a protected directory name (.git, .micro-eval, .scratch, .codex, .agents)`（文件规则对应 `mount.instructions.target_file`）。写入时引擎会再检查一遍同样的边界（受保护名不论大小写，该 cell 都报 `mount target uses a protected directory name`）：每一级已存在的父目录都以不跟随 symlink 的方式打开，父目录或目标是 symlink 时该 cell 报 `mount target '<path>' is unsafe`，且不会在 cell workspace 之外写任何东西。
- custom 列声明了 `subject`，就必须有对应 kind 的规则，否则校验报 `configuration <id>: subject kind '<kind>' needs a mount rule; declare mount.<kind> on this custom column`。别的 kind 的规则不算；列用不到的规则可以保留。
- `{subject_file}` 必须是 `agent.command` 的一个完整元素。元素只是包含它（`--prompt={subject_file}`）报 `agent.command may use {subject_file} only as a whole argument, not inside a longer argument`。有 `mount.prompt` 规则却没有该元素报 `mount.prompt requires agent.command to contain {subject_file} as a separate argument`。`harness: custom` 的列在没有 `prompt` subject 与 `mount.prompt` 的情况下使用 `{subject_file}`，报 `agent.command uses {subject_file} but the column does not declare a prompt subject with a mount.prompt rule`；因此不带 prompt 的 baseline 列需要自己的、不含该元素的 `agent.command`，两列在可比性检查里也会在 `harness` 维度上不同。
- `prompt` 与 `instructions` 只支持本地：在 Modal 和 E2B provider 上该 cell 报 `kind '<kind>' is not supported on remote providers`，agent 不启动。`skill` 规则在远程与 `.claude/skills` 一样可用，因为允许的目标名都不会被远程传输跳过。
- 声明的 `mount` 会进入 custom 列的 `harness` 维度摘要和 replay digest，所以改目标目录是可见的差异。只是把隐式规则写出来的旧 argv 式列（`mount: {skill: {target_dir: .claude/skills}}`）所有摘要保持不变。

### AgentSpec

定义 agent 可执行文件以及 micro-eval 与其通信的方式。

::: warning 仅支持 argv 执行
`command` 始终以 argv 列表的形式传递给 `subprocess`，绝不会插值到 shell 字符串中。不要在 `command` 中使用 shell 特性（管道、重定向、通配符）。这是安全要求，不是便利性限制。
:::

```yaml
agent:
  name: my-agent
  command: ["uv", "run", "src/agent.py", "--json-output"]
  input_mode: stdin          # 或：file
  output_mode: stdout        # 或：file、directory
  timeout_s: 120.0
  env:
    LOG_LEVEL: debug
  required_secrets:
    - MICRO_EVAL_SECRET_OPENAI_KEY
```

| 字段 | 类型 | 默认值 | 是否必填 | 描述 |
|---|---|---|---|---|
| `name` | `string` | — | 否 | 人类可读的 agent 名称，用于展示。 |
| `command` | `string[]` | — | **是** | 启动 agent 的 argv 列表，不能为空。第一个元素必须是可执行文件。 |
| `input_mode` | `"stdin" \| "file"` | `"stdin"` | 否 | task prompt 的传递方式。`stdin`：写入进程标准输入。`file`：写入临时文件，文件路径作为最后一个 argv 元素传入。 |
| `output_mode` | `"stdout" \| "file" \| "directory"` | `"stdout"` | 否 | agent 写入结果的位置。`stdout`：从标准输出捕获。`file`：agent 写入已知文件路径。`directory`：agent 将多个 artifact 写入某目录。 |
| `timeout_s` | `float` | `300.0` | 否 | agent 执行超时时间（秒），必须大于 `0`；当前 executor 实际使用此超时。 |
| `env` | `dict` | `{}` | 否 | 注入 agent 子进程的额外环境变量，值必须为字符串。不要在此处放置 secret——请使用 `required_secrets`。 |
| `required_secrets` | `string[]` | `[]` | 否 | agent 所需的 secret 名称列表。每个名称必须以 `MICRO_EVAL_SECRET_` 开头。micro-eval 从宿主环境读取并注入子进程，绝不记录或存储到输出文件中。 |

#### input_mode 详解

::: code-group

```yaml [stdin（默认）]
agent:
  command: ["python", "agent.py"]
  input_mode: stdin
# Task prompt 以纯文本形式写入 agent 的标准输入。
# Agent 读取 sys.stdin 并将结果写入 stdout。
```

```yaml [file]
agent:
  command: ["python", "agent.py"]
  input_mode: file
# Task prompt 写入临时文件。
# 文件路径作为最后一个 argv 元素追加。
# 例如：python agent.py /tmp/micro-eval-task-abc123.txt
```

:::

#### output_mode 详解

::: code-group

```yaml [stdout（默认）]
agent:
  output_mode: stdout
# Agent 结果从 stdout 捕获。
# Stderr 单独捕获用于诊断，不参与评分。
```

```yaml [file]
agent:
  output_mode: file
# Agent 将输出写入通过
# MICRO_EVAL_OUTPUT_FILE 环境变量提供的文件路径。
```

```yaml [directory]
agent:
  output_mode: directory
# Agent 将多个 artifact 写入
# MICRO_EVAL_OUTPUT_DIR 指向的目录，所有文件均被收集为 artifact。
```

:::

---

## Guardrails

Guardrails 限制 `Tasks × Configurations × Repetitions` 矩阵中每个 cell 的资源使用，并控制执行安全性。

```yaml
guardrails:
  max_concurrency: 4
  timeout_s: 300.0
  output_cap_bytes: 10485760    # 10 MB
  artifact_cap_bytes: 52428800  # 50 MB
  stop_on_cell_error: false
  randomize_execution_order: false
```

| 字段 | 类型 | 默认值 | 是否必填 | 描述 |
|---|---|---|---|---|
| `max_concurrency` | `integer` | `4` | 否 | 并行执行的最大 cell 数，最小值为 `1`。控制 asyncio 有界并发。 |
| `timeout_s` | `float` | `300.0` | 否 | 记录的 guardrail 值。当前执行使用 `agent.timeout_s`，不使用此全局值。 |
| `output_cap_bytes` | `integer` | `10485760` | 否 | 每 cell 从 stdout/stderr 捕获的最大字节数（10 MB），超出部分将被截断。 |
| `artifact_cap_bytes` | `integer` | `52428800` | 否 | 产物持久化上限（50 MiB）；output mode 和 provider 传输上限可能更低。 |
| `stop_on_cell_error` | `boolean` | `false` | 否 | 记录的策略意图。当前调度在 cell 错误后继续执行；该标志不会停止 run。 |
| `randomize_execution_order` | `boolean` | `false` | 否 | 为 `true` 时，cell 以随机顺序执行。适用于检测顺序相关的不稳定性。 |

::: tip 调整并发数
对于本地 agent，将 `max_concurrency` 设置为可用 CPU 核心数；若 agent 频繁调用外部 API 且需要避免限速，可适当降低该值。
:::

---

## EvaluationContract

评测契约声明运行产出可信决策的条件，在所有 cell 完成后进行检查。

```yaml{6-8}
evaluation:
  comparison_subject: "file editing accuracy"
  task_set_version: "v2.0"
  success_criteria:
    - "exit code 0 on all tasks"
    - "no regressions vs baseline"
  decision_threshold: 0.05
  inconclusive_policy: warn
  min_repetitions: 3
  required_evaluators:
    - validator
    - judge
  denominator_policy: include_failed
```

| 字段 | 类型 | 默认值 | 是否必填 | 描述 |
|---|---|---|---|---|
| `comparison_subject` | `string \| null` | `null` | 否 | 比较对象的人类可读描述，显示在报告中。 |
| `task_set_version` | `string` | — | 否 | task 集合的版本标签。存储在运行元数据中，用于趋势分析中检测不可比的运行。 |
| `success_criteria` | `string[]` | `[]` | 否 | 人类可读的成功评测标准，作为文档存储在运行记录中。 |
| `budget` | `{budget_usd: number} \| null` | `null` | 否 | 可选的单次运行成本上限。`budget_usd` 必须是大于 0 的有限数；`null` 或不写表示不限制。旧文件里的其他键会被忽略，并给出迁移警告。见[成本预算](/zh/guide/execution#成本预算)。 |
| `decision_threshold` | `float \| null` | `null` | 否 | task 级 candidate 减 baseline 的通过率差阈值，合法范围为 `(0, 1]`；`null` 禁用自动 winner 判定。 |
| `inconclusive_policy` | `"warn" \| "block"` | `"warn"` | 否 | 记录的策略意图（`warn` 或 `block`）。当前不改变受保护条件约束的 verdict 或 CLI 退出状态。 |
| `min_repetitions` | `integer` | `1` | 否 | 每个 task 两侧所需的最少分母样本数。样本不足时决策为 inconclusive。 |
| `required_evaluators` | `string[]` | `["validator"]` | 否 | 要求的 evaluator ID。自动比较当前仅支持 `["validator"]`；其他 contract 产生 `needs_human_review`。 |
| `denominator_policy` | `"include_failed" \| "exclude_failed"` | `"include_failed"` | 否 | 计算通过率时失败的 cell（超时、报错）是否计入分母。`include_failed` 更为保守。 |
| `tested_dimensions` | `string[]` | `[]` | 否 | 你有意同时改变的维度（`harness`、`model`、`params`、`agent`、`subject`、`environment`）。baseline 与 candidate 在多个维度上不同时，除非全部列在这里，否则 run 为 `not_comparable`。见[决策](/zh/guide/decision#哪些维度不同)。 |

### 决策状态

运行完成后，micro-eval 会计算出以下决策状态之一：

| 状态 | 含义 |
|---|---|
| `improved` | candidate 显著优于 baseline（delta ≥ 阈值）。 |
| `regressed` | candidate 显著弱于 baseline（delta ≤ −阈值）。 |
| `mixed` | 部分 task 改善，部分回退，没有明确胜者。 |
| `inconclusive` | delta 在阈值范围内，需要更多数据。 |
| `not_comparable` | 运行条件不同（task 集版本、workspace 等不一致）。 |
| `needs_human_review` | 自动评分不足，需要人工标注。 |

---

## TraceConfig

控制用于可观测性的执行 trace。使用 `provider: langfuse` 时，请将 Langfuse 凭证配置为 `MICRO_EVAL_SECRET_*` 环境变量。

```yaml
trace:
  enabled: true
  provider: langfuse   # 或：process
```

| 字段 | 类型 | 默认值 | 是否必填 | 描述 |
|---|---|---|---|---|
| `enabled` | `boolean` | `false` | 否 | 启用 trace 收集。为 `false` 时不输出任何 trace 数据。 |
| `provider` | `"process" \| "langfuse"` | `"process"` | 否 | trace 后端。`process`：在本地捕获时序和 I/O 数据。`langfuse`：将 trace 流式传输到 Langfuse 实例（需要 `LANGFUSE_*` 环境变量）。 |

::: tip Langfuse 凭证
在运行前于 shell 环境中设置以下变量：
```bash
export LANGFUSE_PUBLIC_KEY=pk-lf-...
export LANGFUSE_SECRET_KEY=sk-lf-...
export LANGFUSE_HOST=https://cloud.langfuse.com
```
micro-eval 会自动读取并注入，绝不会写入输出文件。
:::

---

## JudgeConfig

配置用于自动评分的 LLM-as-judge。judge 在确定性验证器之后运行，为每个 cell 生成 0 到 1 之间的 `pass_score`。

::: warning Judge 为可选功能
judge 会增加延迟和成本。仅在确定性验证（`exit_code`、`contains`、`file_exists`、`command`）不足以满足 task 评分标准时才启用。
:::

```yaml
judge:
  enabled: true
  provider: deepeval
  model: gpt-4o
  temperature: 0.0
  pass_threshold: 0.7
  required_secrets:
    - MICRO_EVAL_SECRET_OPENAI_KEY
```

| 字段 | 类型 | 默认值 | 是否必填 | 描述 |
|---|---|---|---|---|
| `enabled` | `boolean` | `false` | 否 | 启用 LLM judge。为 `false` 时仅运行确定性验证。 |
| `provider` | `"deepeval" \| "deepeval_conversational"` | `"deepeval"` | 否 | 使用的评分库。`deepeval` 运行下文描述的单轮 GEval judge；`deepeval_conversational` 改为运行多轮会话模拟与评分——详见[会话评测](/zh/guide/conversational-evaluation)。 |
| `model` | `string` | — | 否 | 传给 judge provider 的模型标识符（如 `"gpt-4o"`、`"claude-sonnet-4-5"`）。 |
| `temperature` | `float` | `0.0` | 否 | judge 模型的采样温度，推荐使用 `0.0` 以获得确定性评分。 |
| `pass_threshold` | `float` | `0.5` | 否 | judge 判定 cell 通过的最低分数（0–1），低于该阈值的 cell 计为 judge-fail。 |
| `required_secrets` | `string[]` | `[]` | 否 | judge 所需的 secret（如 judge 模型的 API key）。每个名称必须以 `MICRO_EVAL_SECRET_` 开头。 |

### 评测流水线

评测分三个阶段依次运行：

```
┌─────────────────────────────────────────┐
│  Stage 1: Deterministic Validator       │
│  exit_code · contains · file_exists     │
│  command                                │
│  → pass / fail (binary, fast, free)     │
└──────────────────┬──────────────────────┘
                   │
                   ▼
┌─────────────────────────────────────────┐
│  Stage 2: LLM Judge (optional)          │
│  deepeval custom metric                 │
│  → pass_score ∈ [0, 1]                  │
└──────────────────┬──────────────────────┘
                   │
                   ▼
┌─────────────────────────────────────────┐
│  Stage 3: Human Annotation (optional)   │
│  via Web UI annotation interface        │
│  → overrides or supplements judge score │
└─────────────────────────────────────────┘
```

---

## Workspace 类型

Workspace 配置位于各个 task 文件中，但隔离级别是 micro-eval 启动每个 cell 方式的属性。四种隔离级别如下：

| 级别 | 值 | 描述 |
|---|---|---|
| 逻辑隔离 | `logical` | 每个 cell 使用独立的 git worktree。速度快，无 OS 级隔离。默认值。 |
| OS 策略 | `os_policy` | Seatbelt（macOS）或 Bubblewrap（Linux）。不可用时降级为 `logical` 并附带警告。 |
| 容器 | `container` | Modal 远程容器。需要 SDK 与凭据；不会回退本机。 |
| 虚拟机 | `vm` | E2B 远程 VM。需要 SDK 与凭据；不会回退本机。 |

三种 task workspace 类型如下：

| 类型 | 描述 |
|---|---|
| `blank` | 空目录，agent 启动时无任何文件。 |
| `files` | 执行前复制一组文件到 workspace。 |
| `git_repo` | 检出到指定 commit 的 git 仓库，支持多源 fixture 和 toolchain 指纹。 |

---

## Secret 处理

::: danger 禁止在 eval.yaml 中写入 secret
不要将 secret 值写入 `eval.yaml`，该文件会被纳入版本控制。使用 `required_secrets` 声明所需的 secret，并在运行前以环境变量的形式设置。
:::

所有 secret 环境变量必须使用 `MICRO_EVAL_SECRET_` 前缀：

```bash
# 在运行 micro-eval 前设置
export MICRO_EVAL_SECRET_OPENAI_KEY=sk-...
export MICRO_EVAL_SECRET_ANTHROPIC_KEY=sk-ant-...
export LANGFUSE_SECRET_KEY=sk-lf-...
```

micro-eval 的处理流程：
1. 启动时从宿主环境读取已声明的 secret。
2. 在启动任何 cell 之前验证所有 `required_secrets` 均已存在。
3. 直接注入子进程环境——从不通过 shell 插值传递。
4. 捕获的 stdout、stderr 和文本产物在持久化前按 secret 值脱敏。二进制产物保留原始字节，不做文本脱敏，并记录 warning。

---

## 验证

运行 `micro-eval validate` 可在启动运行前根据 Pydantic schema 检查 `eval.yaml`：

```bash
micro-eval validate
# 或指定特定文件：
micro-eval validate --config path/to/eval.yaml
```

常见验证错误：

| 错误 | 修复方法 |
|---|---|
| `configurations: field required` | 在 `configurations` 下添加至少一条配置。 |
| `id: string does not match pattern` | Configuration `id` 只能使用 `A-Za-z0-9_.:- ` 字符。 |
| `command: must be non-empty` | `agent.command` 必须是至少含一个元素的列表。 |
| `required_secrets: must use MICRO_EVAL_SECRET_* prefix` | 将 secret 名称改为以 `MICRO_EVAL_SECRET_` 开头。 |
| `output_dir: must be relative with no .. segments` | 将 `output_dir` 改为不含 `..` 的相对路径。 |
| `timeout_s: must be > 0` | 将 `timeout_s` 设置为正数。 |
