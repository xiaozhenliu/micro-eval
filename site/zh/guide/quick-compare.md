# 快速比较

快速比较是回答一个问题的最快路径：**挂载某个 skill 会改变 agent 在我的 prompt
上的表现吗？** 为两侧各选一个 skill（或"不挂"），写一个 prompt，按运行——服务端会
生成一个标准项目、用 Claude Code 跑两列，并在完成后把你带到并排盲评页，先投票再
揭示身份。

整个旅程都在浏览器里完成，不需要手写任何 YAML。

## 启动服务器

启动服务器时用 `--data-root` 指定项目和结果的存放目录。下面的回环绑定适合
个人自用。供整个
团队访问的服务器可改绑 `0.0.0.0`，但要清楚暴露面：服务器**没有身份认证**，
且默认 subject roots 会把你个人用户级 skill 的名称与内容摘要列给**所有能
访问该服务器的人**，他们也可以直接运行这些 skill。请只在可信内网绑定
`0.0.0.0`（或改用 `--subject-root` 指向共享目录）；成员打开页面所需的
Host 白名单说明见[团队服务器](/zh/guide/team-server)：

```bash
uv run micro-eval serve --data-root /path/to/shared-eval-data --host 127.0.0.1
```

::: info 用户级 CLAUDE.md 会进入两列
数据根目录位于 home 目录下时（默认的 `~/.micro-eval-server` 就是），Claude Code
会从每个 cell 沿目录树向上，同时读取你的用户级 `~/.claude/CLAUDE.md`。两列读到
的是同一份文件，比较依然公平，这也和你在本机其他地方运行 Claude Code 的行为一致。
数据根目录在 `$HOME` 之外时不会读取它。两种情况下用户级 skill 都不会加载。
:::

默认情况下，服务器会提供常见用户级目录里的所有 skill：
`~/.claude/skills`（`claude-user`）、`~/.agents/skills`（`agents-user`）和
`~/.codex/skills`（`codex-user`）。服务器上的 workspace 目录本身不会出现在
这里——快速比较只从注册的用户级（或显式指定的）roots 中选择。不存在的目录
会被跳过并记录在日志里。完整参数见
[团队服务器](/zh/guide/team-server)，包括用 `--subject-root ALIAS=PATH`
以一组共享目录替换默认的用户级目录。

软链条目不可选（会以原因列在 "Skipped subjects" 下）——同一个 skill 通常可以在
它指向的来源目录下直接选到，换一个 root 选即可。

## 旅程

1. **设置成员名**（右上角）。投票会归因到成员。
2. **选择 A 侧和 B 侧。** 每侧从列表中选一个 skill，或选 `None`（不挂载）。
   至少一侧要挂 skill——两侧都不挂时两列完全相同，表单会拒绝提交。两侧选
   **同一个** skill 是允许的，页面会提示这种运行只能看到运行间波动。
3. **写一个 prompt。** 它会原样发给两列；UTF-8 文本最多 64 KiB。
4. 可选为每一侧选择**工具档位**（默认 `edit`）。高于 `edit` 的档位会显示警告，
   按 Run 前必须勾选确认；见[工具权限档位](#工具权限档位)。
5. 可选勾选 **Run 3 times**——每列跑 3 次（共 6 个 cell），你要投 3 对票，
   判定需要明显差距（例如 3:0，或 2 胜 1 平）。它会消耗更多配额；墙钟时间受排队
   和模型波动影响，不保证恰好是单次的 3 倍。
6. 按 **Run**。浏览器跟随 job；结束后自动进入盲评页。

## 服务端生成了什么

快速比较创建一个普通 workspace（名称为 `quick-<UTC 时间戳>`，属于当前成员），
里面是一份标准 `eval.yaml`：

- id 为 `a` 和 `b` 的两列，**除挂载的 subject 和工具档位外完全相同**，且两样
  最多只能有一样不同——相同的 agent、相同的任务、相同的设置。
- 两列都用组件字段声明：`harness: claude-code`，不写 `model`（用 Claude Code 的默认
  模型），`params: {max_turns: 10, permission_mode: acceptEdits, allowed_tools: [...]}`，
  其中工具清单是该列档位的工具（`edit` 为空）；每个 cell 15 分钟超时。命令行由这些
  字段派生为 `claude -p --setting-sources project --output-format json
  --permission-mode acceptEdits --max-turns 10`，档位高于 `edit` 时再追加
  `--allowedTools`。params 来自服务端常量，浏览器不构造它，文件里也不写 argv。cell
  输出取 Claude Code 返回 JSON 的 `result`，并记录它自报的成本。此前生成的旧项目保留
  手写 argv，仍能打开、运行并显示档位。
- `--setting-sources project` 让两列都不加载用户级 `~/.claude` 的 **skill 与
  设置**，两列之间唯一的差别就是挂载的 skill。它不覆盖指令文件：数据根目录
  位于 home 目录下时，两列还会读到同一份用户级 `~/.claude/CLAUDE.md`（见上方
  说明）。
- 一个只有 prompt 的任务，blank workspace，没有 expectations——唯一的评委是你。
- 挂 `None` 的一侧是 `baseline`；两侧都挂 skill 时 `a` 列是 baseline。列 id 不换，
  只有角色会变。
- `evaluation.decision_threshold: 0.5`：重复 1 次时一票即可判
  `improved`/`regressed`（投 "Same" 则为 `inconclusive`）；重复 3 次时需要明显
  差距。

## 工具权限档位

这里的 Claude Code 是无人值守运行的，没有事先授予的工具权限一律被拒绝。默认
档位（`edit`）下，一列只能改文件，不能联网或执行命令。依赖联网或命令的 skill
（例如调研类的 `agent-reach`）因此测不出效果。所以每一侧各有自己的档位：

| 档位 | agent 可以做什么 | 追加到 argv |
| --- | --- | --- |
| `edit`（默认） | 只能改文件，argv 不变。 | 无 |
| `web` | 额外允许 WebSearch 和 WebFetch。agent 可以从这台机器访问任意网址，包括内网地址。 | `--allowedTools WebSearch,WebFetch` |
| `shell` | 额外允许 Bash。agent 可以执行命令、读取本机文件；它在限制写入的 OS 沙箱内运行。 | `--allowedTools WebSearch,WebFetch,Bash` |

规则：

- **两侧最多只能有一样不同**：挂载的 skill，或者档位。skill 相同、档位不同，比较的是
  权限本身；skill 不同、档位相同，比较的是 skill。两样都改会被拒绝，因为看不出差别
  来自哪一样。
- **服务器操作者设置上限。** `micro-eval serve --quick-compare-max-tools
  {edit,web,shell}`（默认 `edit`）是请求可用的最高档位。表单读取它并禁用更高档位；
  服务端无论浏览器怎么发，都对两侧分别校验。它只能由启动服务的人设置，因为 Team
  Server 没有身份认证。见 [Team Server](/zh/guide/team-server#quick-compare-tool-ceiling)。
- **确认。** 任一侧高于 `edit` 时，表单显示警告，按 Run 前必须勾选确认；缺少确认时
  服务端拒绝请求。`shell` 档在本机没有可用沙箱时还有第二次警告（agent 将以你的用户
  权限执行命令，可读写 home 目录下任何文件），确认后才会启动。micro-eval 不会自己
  降低隔离。
- **隔离写在哪里。** 两侧共用的隔离与网络设置（`shell` 档为 `os_policy` 加 `network_policy: full`）写入生成的 `eval.yaml` 的 `defaults.environment`，而不是任务里，之后可以按列修改（见 [Environment](/zh/reference/eval-yaml#environment-列级隔离)）。

::: danger `shell` 档沙箱不做什么
macOS 上 Seatbelt 沙箱只限制**写入**：只允许写 cell 的 workspace 和它的输出暂存
目录。它**不限制读取**：agent 仍可读取宿主文件和凭据，网络也是开放的。Linux
Bubblewrap 在此档位**未经验证**（它不挂载 home 目录，Claude 的登录凭据可能读不到），
decision 会如实写明。只在信任的 skill、prompt 和你愿意承担风险的机器上使用 `shell`。
:::

揭示之后，页面显示每列的档位和该档位带来的 caveat（`web` / `shell` 的网络与文件
暴露、沙箱 provider、Linux 未验证，或无沙箱运行及你是否确认过）。投完票之前**不显示**
档位，因为两列档位不同会暴露哪列是哪一侧。只有档位不同时，decision 和
recommended action 以 "This comparison tests tool permissions, not a skill." 开头。
manifest 为每个 cell 记录同样的事实，作为 `tool_permissions` 证据（档位、允许的
工具、实际生效的隔离与网络、沙箱 provider 与 profile、是否无沙箱、确认记录）。

## 盲评投票

并排页一次显示一对：左右两列输出，各带成本，显示为 `Cost unavailable`（快速比较
不记录单 cell 成本；见[成本来源](/zh/guide/execution)）。正常跑完的列不显示状态标签
（正常退出不代表回答质量好）；运行失败、出错或超时的列会显示 `Did not pass checks`、
`Run error` 或 `Timed out`。页首有一句提示，请读完两列输出后再投票。每对的左右位置随机。

在所有 pair 投完之前，页面**不显示任何列身份**——没有列名、subject 或命令，也不
提供通往运行详情的链接。投 **Left is better**、**Right is better** 或
**Same**，可以附一条两条记录共享的评论。

- 每次投票落两条人工评分记录（胜者 pass、败者 fail；"Same" 两条都 pass），
  带有 pairwise 投票元数据和成员身份。
- 同一成员对同一对重复投票会被拒绝（409）。
- 最后一对投完后揭示身份与 decision 摘要，已记录的 decision 会把你的投票作为
  人工评分重新计算。

::: warning 输出本身也可能暴露身份
盲化是页面级规则：UI 隐藏元数据，但如果输出内容写了"我使用了 skill X"，它自己就
揭示了所在列。请依据输出内容评判，而不是元数据。
:::

## Edit as full project

揭示后，**Edit as full project** 打开所生成 workspace 的配置表单——和其他项目用
的是同一个编辑器。两点说明：

- 快速比较的列在表单里显示为 Claude Code 列，参数与 Subject 已填好，Preview 区域
  显示派生出的命令行。旧版本保存、只有 argv 的项目显示为 **Custom**，argv 保持不变。
  打开一列后不改动直接保存，不会改变 `eval.yaml`。
- 从 workspace 页面重新入队走的是普通 job 流程，结束后进入运行矩阵页，而不是盲评
  页。

## 离线示例

`examples/skill-quick-compare` 以离线方式运行同样的列结构——同一个 skill 名的两
个版本分别挂到两列，由确定性的 echo fixture（而非 Claude Code）执行，结束时做
subject 证据检查：

```bash
uv run python examples/run-example.py --example skill-quick-compare
```

它演示了什么、与浏览器旅程有何差别，见[示例总览](/zh/examples/)。
