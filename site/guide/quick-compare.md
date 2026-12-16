# Quick Compare

Quick compare is the fastest way to answer one question: **does mounting a
skill change how an agent performs on my prompt?** Pick a skill (or "none")
for each side, write one prompt, press Run — the server generates a standard
project, runs both columns with Claude Code, and drops you on a blind
side-by-side page to vote before identities are revealed.

The whole journey lives in the browser; no YAML is written by hand.

## Start the server

Start the server with `--data-root` pointing at the directory where projects
and results should live. The loopback binding below suits a personal server.
For a server your whole team reaches, bind `0.0.0.0` instead — but know the
exposure: the server has **no authentication**, and with the default subject
roots the names and content digests of your personal user-level skills are
listed for, and runnable by, **everyone who can reach the server**. Bind
`0.0.0.0` only on a trusted intranet (or point `--subject-root` at shared
directories), and see [Team Server](/guide/team-server) for the Host
allowlist members need to open the page:

```bash
uv run micro-eval serve --data-root /path/to/shared-eval-data --host 127.0.0.1
```

::: info Your user-level CLAUDE.md reaches both columns
When the data root lies inside your home directory (the default
`~/.micro-eval-server` does), Claude Code walks up the directory tree from
each cell and also loads your user-level `~/.claude/CLAUDE.md`. Both columns
receive the same file, so the comparison stays fair, and this matches how
Claude Code behaves anywhere else on your machine. With a data root outside
`$HOME` the file is not loaded. User-level skills are excluded either way.
:::

By default the server offers every skill it can find in the usual user-level
locations: `~/.claude/skills` (`claude-user`), `~/.agents/skills`
(`agents-user`), and `~/.codex/skills` (`codex-user`). The server's
workspace directories themselves are not offered here — quick compare always
picks from the registered user-level (or explicitly flagged) roots. Missing
directories are skipped and noted in the log. See
[Team Server](/guide/team-server) for the full flags, including
`--subject-root ALIAS=PATH` to offer a different set of shared directories
instead of the user-level defaults.

Symlinked entries are not selectable (they appear under "Skipped subjects"
with a reason) — the same skill is usually reachable directly through the
directory it points from, so pick it from that other root.

## The journey

1. **Set your name** (top right). Votes are attributed to members.
2. **Pick side A and side B.** Each side is a skill from the list, or
   `None` for "nothing mounted". At least one side must carry a skill —
   two bare columns would be identical, and the form refuses the request.
   Picking the *same* skill on both sides is allowed; the page warns that
   such a run only shows run-to-run variation.
3. **Write one prompt.** It is delivered verbatim to both columns; up to
   64 KiB of UTF-8 text.
4. Optionally pick a **tool tier** for each side (default `edit`). Anything
   above `edit` shows a warning you must tick before Run; see
   [Tool permission tiers](#tool-permission-tiers).
5. Optionally check **Run 3 times** — each column runs three times (6 cells
   total), you vote on three pairs, and the decision needs a clear margin
   (for example 3:0, or 2 wins plus 1 tie). It uses more quota; wall-clock
   time depends on queueing and model variance and is not guaranteed to be
   3× a single run.
6. Press **Run**. The browser follows the job; when it finishes you land on
   the blind comparison page automatically.

## What the server generates

Quick compare creates a normal workspace (name `quick-<UTC timestamp>`,
owned by you) holding a standard `eval.yaml`:

- Two columns with ids `a` and `b` that are **identical except for the
  mounted subject and the tool tier**, and at most one of the two may differ
  — same agent, same task, same settings.
- Both columns are declared with component fields: `harness: claude-code`,
  no `model` (Claude Code's default model), and
  `params: {max_turns: 10, permission_mode: acceptEdits, allowed_tools: [...]}`
  with the tools of the column's tier (empty for `edit`); the timeout is 15
  minutes per cell. The command line is derived from these fields as
  `claude -p --setting-sources project --output-format json
  --permission-mode acceptEdits --max-turns 10`, plus `--allowedTools` when
  the tier is above `edit`. The params come from server constants; the
  browser never constructs them, and no argv is written into the file. The
  cell output is the `result` of Claude Code's JSON, and its reported cost is
  recorded. Projects generated before this change keep their hand-written
  argv and still open, run and show their tier.
- `--setting-sources project` keeps user-level `~/.claude` **skills and
  settings** out of both columns, so the only difference between them is the
  mounted skill. Instruction files are not covered: when the data root lies
  inside your home directory, both columns also load the same user-level
  `~/.claude/CLAUDE.md` (see the note above).
- One prompt-only task with a blank workspace and no expectations — the
  only judge is you.
- The side mounted with `None` is the `baseline`; when both sides carry a
  skill, column `a` is the baseline. Column ids never swap, only roles do.
- `evaluation.decision_threshold: 0.5`: with one repetition a single vote
  decides `improved`/`regressed` (a "Same" vote leaves it `inconclusive`);
  with three repetitions a clear margin is required.

## Tool permission tiers

Claude Code runs unattended here, so any tool permission that is not granted
up front is refused. By default (`edit`) a column can only edit files and
cannot browse the web or run commands. Skills that depend on the web or on
commands (a research skill such as `agent-reach`) then cannot show their
effect. Each side therefore has its own tier:

| Tier | What the agent may do | Added to argv |
| --- | --- | --- |
| `edit` (default) | Edit files only. Argv is unchanged. | nothing |
| `web` | Also WebSearch and WebFetch. The agent can reach any URL from this machine, including intranet addresses. | `--allowedTools WebSearch,WebFetch` |
| `shell` | Also Bash. The agent can run commands and read files on this machine; it runs inside an OS sandbox that restricts writes. | `--allowedTools WebSearch,WebFetch,Bash` |

Rules:

- **The two sides may differ in at most one thing**: the mounted skill or
  the tier. Same skill, different tiers compares the permission itself;
  different skill, same tier compares the skill. Changing both is refused,
  because you could not tell which one caused the difference.
- **The server operator sets a ceiling.** `micro-eval serve
  --quick-compare-max-tools {edit,web,shell}` (default `edit`) is the
  highest tier a request may use. The form reads it and disables higher
  tiers; the server enforces it on both sides regardless of the browser. It
  is set only by the person who starts the server, because the Team Server has
  no authentication. See [Team Server](/guide/team-server#quick-compare-tool-ceiling).
- **Confirmation.** If either side is above `edit`, the form shows a warning
  and you must tick the confirmation before Run; the server refuses the
  request without it. For `shell` on a machine without a usable sandbox
  there is a second warning (the agent would then run commands with your
  user permissions, able to read and write anywhere in your home
  directory), and the run only starts after you confirm that too.
  micro-eval never lowers the isolation by itself.
- **Where the isolation is written.** The isolation and network setting both sides share (for `shell`, `os_policy` with `network_policy: full`) is written to `defaults.environment` of the generated `eval.yaml`, not to the task, so you can edit it per column afterwards (see [Environment](/reference/eval-yaml#environment-per-column-isolation)).

::: danger What the `shell` sandbox does not do
On macOS the Seatbelt sandbox limits **writes** to the cell workspace and its
output staging directory. It does **not** limit reads: the agent can still
read host files and credentials, and the network is open. Linux Bubblewrap
is **not verified** for this tier (it does not mount your home directory, so
Claude's login may not be found); the decision says so. Use `shell` only
with skills and prompts you trust, on a machine you accept that for.
:::

After the reveal, the page shows the tier of each column and the caveats the
tier brings (`web` / `shell` network and file exposure, sandbox provider,
unverified Linux, or an unsandboxed run with whether you confirmed it).
Tiers are **not** shown before you finish voting, since a differing tier
would give away which column is which. When only the tier differs, the
decision and recommended action begin with "This comparison tests tool
permissions, not a skill." The manifest records the same facts per cell as
`tool_permissions` evidence (tier, allowed tools, effective isolation and
network, sandbox provider and profile, unsandboxed flag, confirmations).

## Blind voting

The comparison page shows one pair at a time: left and right outputs, each
with its cost, shown as `Cost unavailable` (quick compare runs record no
per-cell cost; see [cost provenance](/guide/execution)). A column that
finished normally shows no status label, since a clean exit says nothing
about answer quality; a failed, errored or timed-out run shows a label such as
`Did not pass checks`, `Run error` or `Timed out`. A line at the top asks you
to read both outputs and then vote. Left/right positions are randomized per
pair.

Before every pair is voted, the page shows **no column identities** — no
column names, subjects, or commands, and no links to the run details. Vote
**Left is better**, **Right is better**, or **Same**, optionally with a
comment shared by both records.

- Each vote lands as two human evaluation records (the winner passes, the
  loser fails; "Same" passes both) carrying the pairwise vote metadata and
  your member identity.
- Voting twice on the same pair as the same member is refused (409).
- After the last pair the identities and the decision summary are revealed,
  and the recorded decision is recomputed with your votes as human
  evaluations.

::: warning Output can still reveal identity
Blindness is a page-level rule: the UI hides identities, but an output that
says "I used skill X" reveals its column by its own content. Judge the
outputs, not the metadata.
:::

## Edit as full project

After the reveal, **Edit as full project** opens the generated workspace's
configuration form — the same editor as any other project. Two notes:

- Quick compare columns show up in the form as Claude Code columns with
  their parameters and Subject filled in, and the Preview area shows the
  derived command line. Projects saved by older versions that only have an
  argv appear as **Custom** with the argv unchanged. Opening a column and
  saving it without a change does not alter `eval.yaml`.
- Re-enqueueing from the workspace page follows the normal job flow and
  lands on the run matrix, not the blind page.

## Offline example

`examples/skill-quick-compare` runs the same column shape offline — the
same skill name in two versions mounted per column, executed by a
deterministic echo fixture instead of Claude Code, with subject-evidence
checks at the end:

```bash
uv run python examples/run-example.py --example skill-quick-compare
```

See the [example overview](/examples/) for what it demonstrates and how it
differs from the browser journey.
