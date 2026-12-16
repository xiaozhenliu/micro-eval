---
title: Independent Codex Review
doc_type: reference
status: active
created_at: 2026-10-06T12:00+08:00
updated_at: 2026-10-06T12:00+08:00
owner: micro-eval maintainers
source_of_truth: true
tags:
  - review
  - codex
  - governance
related:
  - AGENTS.md
  - docs/agents/issue-tracker.md
  - docs/engineering/security-guidelines.md
---

# Independent Codex Review

This document is the contract for independent Codex review of implementation
changes. It covers how to run a review, what the reviewer may do, what counts
as evidence, when a review is void, and the prompt template that
`scripts/codex-review.sh` reads.

Documentation-only changes are not sent to Codex review (AGENTS.md). The script
refuses a range whose changed files all end in `.md` or `.txt` unless
`--allow-docs-only` is given.

## 1. Environment

The reviewer can read everything and cannot change the reviewed code.

| Object | The reviewer may | Enforced by |
| --- | --- | --- |
| Reviewed code | Read a disposable worktree checked out at the fixed head; run tests there | `scripts/codex-review.sh` creates the worktree under `.local/review/` and removes it afterwards |
| Dependencies | Use the worktree's own `.venv` and, when the range touches `ui/`, its own `ui/node_modules` | Installed by the script before the review (`uv sync --frozen --all-extras`, `npm ci` against the official npm registry) |
| File system | Read any path; write only inside the worktree and temporary directories | Codex `workspace-write` sandbox (`codex exec -s workspace-write`; plain `exec`, because `exec review` imposes its own report format and drops the VERDICT line) |
| Network | None | The sandbox network stays off; nothing the review needs requires it |
| Environment variables | Inherit the default filtered set | The script does not set `shell_environment_policy.inherit`, so Codex keeps excluding variables whose names look like keys, secrets, or tokens |
| Git | Read | The main checkout's `.git` is outside the sandbox's writable area; the post-review check covers the worktree |

## 2. Running a review

```bash
nohup scripts/codex-review.sh --issue GRO-123 --base <base-ref> --head <head-sha> \
  --prompt-file .local/review/GRO-123-prompt.md \
  [--model gpt-6.1-sol] [--effort high] [--keep] [--allow-docs-only] \
  > /tmp/codex-review-GRO-123.log 2>&1 &
```

1. `--prompt-file` is required. It carries what the reviewer cannot fetch on
   its own: the issue's acceptance criteria copied from Linear, a summary of
   the previous round's findings when this is a re-review, and paths of
   evidence files. The script appends it after the template.
2. For a re-review, pass `--issue GRO-123-r2`; the evidence directory still
   resolves to `.local/gro-123/`. Review only the commits that changed
   behaviour since the previous round (`--base` = previously reviewed head).
3. The first line of output is the run directory. A round usually takes 10 to
   20 minutes; poll `<run dir>/verdict.txt`.
4. The run directory `.local/review/<issue>-<timestamp>/` keeps
   `prompt.md`, `command.txt`, `env.txt` (base, head, model, effort, codex
   version, start and end times, exit code), `codex.out`, `codex.err`,
   `review.md` (the report), `refs-before.txt`, `refs-after.txt`,
   `verdict.txt`, and the setup logs.
5. Exit codes: `0` the review finished and the environment check passed;
   `1` argument or environment error; `2` the review is INVALID; `3` codex
   exited non-zero (the report may be incomplete).

## 3. Verdict and invalid reviews

The first line of `verdict.txt` is `VALID` or `INVALID`; the next line is
`VERDICT: PASS`, `VERDICT: FAIL`, or `VERDICT: UNKNOWN` copied from the
report. A review is INVALID, and cannot serve as completion evidence, when:

1. the worktree's `git status --porcelain` is not empty, or
2. the worktree's HEAD is no longer the reviewed head.

A change of refs in the main checkout during the review is only a warning:
the implementer may keep committing while the review runs.

`VERDICT: UNKNOWN` means the report did not start with the required line;
read the report and rerun if it is incomplete.

## 4. Evidence rules

1. Evidence the reviewer cannot reproduce does not count. Statements such as
   "verified manually" in a delivery note are not evidence.
2. Checks that need real credentials or network (real Claude Code or Codex
   runs, external services) are run by the implementer outside the review.
   Their evidence is machine output — command line, tool versions, timestamp,
   output files — stored in `.local/<issue lowercase>/` (for example
   `.local/gro-123/`) and referenced in the delivery note. `.local/` is not
   tracked, so the script copies that directory into the worktree; evidence
   kept anywhere else is invisible to the reviewer.
3. The reviewer checks that such evidence names the reviewed head and is newer
   than the head commit.

## 5. Prompt template

`scripts/codex-review.sh` reads the text between the two markers below,
replaces `{{ISSUE}}`, `{{BASE}}`, and `{{HEAD}}`, and appends the
`--prompt-file` content. Edit the prompt only here.

<!-- review-prompt:start -->
```text
You are the independent reviewer for micro-eval issue {{ISSUE}}. Review exactly `git diff {{BASE}}..{{HEAD}}`. The current directory is a clean checkout of {{HEAD}}. You have no relation to the implementing agent; do not reuse its conclusions.

Environment: you may read any file and run tests and other read-only commands. The sandbox confines writes to this worktree and the network is off. Do not modify tracked files, commit, check out other refs, or install dependencies. After the review a script checks that `git status --porcelain` is empty and HEAD is still {{HEAD}}; otherwise the review is void. Dependencies are already installed: `.venv`, and `ui/node_modules` when the diff touches `ui/`.

Check the diff against, in this order:
1. The acceptance criteria of {{ISSUE}} in the issue-specific material at the end of this prompt. The authoritative copy lives in Linear, which you cannot reach; treat the appended text as the source.
2. AGENTS.md, and the contract sections the diff touches: docs/superpowers/specs/architecture.md, docs/superpowers/specs/testing.md, docs/superpowers/specs/team-server.md. These exist only on the development branch; if a file is absent, say so. Also the docs/engineering/ guideline that matches the changed area (see docs/engineering/README.md).
3. Security: docs/engineering/security-development-guidelines.md, plus security-user-run-guidelines.md when the diff touches runs, workspaces, secrets, artifacts, network, or evidence, and security-service-guidelines.md when it touches the CLI, local UI/API, reports, or release packages. State explicitly how the diff handles secrets redaction, workspace boundaries, and shell interpolation.
4. The diff itself, and whether tests cover the branches it introduces.
5. Evidence copied into `.local/` (if any): it must name head {{HEAD}} and be newer than the head commit.

Evidence rule: evidence you cannot reproduce does not count. Delivery-note statements such as "verified manually" are not evidence. Checks that need credentials or network are not yours to run; verify the implementer's machine output instead, and report missing or mismatched output as missing evidence.

Running checks: Python with `.venv/bin/python -m pytest -q -p no:rerunfailures` (the rerunfailures plugin binds a localhost port, which the sandbox refuses; narrow to paths when the full suite is too slow, and say exactly what you ran). Failures caused by the sandbox itself — `sandbox-exec: sandbox_apply: Operation not permitted` from os_policy tests, or refused localhost binds — are environment limits, not defects; list them under checks you could not run. When `ui/` changed: `cd ui && npx vitest run`, `npx tsc --noEmit`, and `npm run lint`. Do not use rtk wrappers or a pytest from elsewhere on PATH. `npm run build` may need network; if it fails for that reason, say so instead of reporting a defect.

Report:
- Write the report in Simplified Chinese.
- The first line is exactly `VERDICT: PASS` or `VERDICT: FAIL`. FAIL requires at least one blocking finding.
- Report only problems that are reproducible, cite file and line, and contradict a written clause (acceptance criterion, AGENTS.md, spec, engineering or security guideline). Order them by severity (P0, P1, P2) and give reproduction steps. Style preferences and hypothetical risks are not findings.
- Problems that already existed before {{BASE}} do not count toward the verdict; list important ones separately under 既有问题.
- If the issue-specific material lists findings from a previous round, give a table that rechecks each one (fixed / not fixed / partially fixed, with evidence).
- If nothing blocks, write 未发现阻断问题.
- End with the commands you ran, verbatim, and the checks you could not run with the reason.
```
<!-- review-prompt:end -->
