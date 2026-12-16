<!-- BEGIN:nextjs-agent-rules -->

# This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` (resolved from this file's directory; in monorepos the `next` package may not be visible from the repo root) before writing any code. Heed deprecation notices.

This block is written and re-added by `next dev` — verify at `node_modules/next/dist/server/lib/generate-agent-files.js`. Removing it from a diff only re-creates the uncommitted change; committing it with your work keeps the tree clean.

<!-- END:nextjs-agent-rules -->

# UI 设计规则

适用于 `ui/` 下所有页面与组件。详细基线与 token 表见
`src/components/prototype/DESIGN-RULES.md`（原型阶段暂存处，定稿后迁移）。

## 布局

- 内容宽度固定 `max-w-5xl` 居中，所有页面一致，不允许页面各自定宽。
- 左栏（`w-52`）是纯导航：只放链接，不放动作按钮，不放说明文字。
- 主动作按钮固定在主区右上角。
- 页面分总览态 ⇄ 聚焦态：详情原地展开，不跳页面，选择状态写入 URL。
  需要整屏宽度或单独分享的深层内容（运行报告、评审、产物、配置）用独立路由。

## 字阶与文案

- 标题 `text-2xl`，关键数字 `text-4xl/5xl`，正文 `text-base`，辅助 `text-sm`。
- 禁止用 `text-xs` 呈现正文信息。
- 界面只有「词」没有「句子」；解释性内容归属首次引导、产品视频、tooltip。
  例外：错误、禁用原因、字段校验、进行中状态可用一行以内的短句。
- 界面中英双语：用户可见文案走文案字典（en / zh 键集合一致），默认英文；
  日期、数字按 locale 格式化；API 错误原文与数据值不翻译。

## 颜色（强制）

- **禁止字面色值**（`text-neutral-400`、`bg-blue-600` 等）。一律使用
  语义 token（设计定稿后定义在 `globals.css`）：`bg-bg`、`bg-surface`、`text-text`、
  `text-dim`、`border-border`、`bg-accent`、`text-success`/`info`/`danger`/`warning` 等。
- 新增颜色需求 = 在 token 表中新增语义变量，而不是在组件里写新色值。
- 主题通过 `data-theme` 切换（dark / light / sepia），状态语义色按主题
  单独调对比度。不再新增 `.proto-light` 式覆盖补丁。
- 状态色服从 `docs/engineering/ux-guidelines.md` 的 Decision UX：结论为
  inconclusive / not_comparable 或 snapshot gate 失败时，不用成功 / 失败色标记
  任何一方，不突出胜者；低样本必须与结论并列可见。
