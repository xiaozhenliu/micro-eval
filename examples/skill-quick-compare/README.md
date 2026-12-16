# skill-quick-compare

Offline, deterministic demo of **per-column subject mounting**: the same
skill name in two versions, compared side by side without any model, network
access, or secrets — CI-runnable as-is.

## What it shows

- Two columns that differ **only in their `subject`**: both mount a skill
  directory named `release-notes` into the cell workspace at
  `.claude/skills/release-notes/`, column `a` from `skills/v1/…` (baseline),
  column `b` from `skills/v2/…` (candidate).
- The agent is the **echo harness fixture**
  (`workspace/scripts/echo-subject-agent.py`, a byte-identical copy of
  `tests/fixtures/echo-subject-agent.py`): it prints the mounted file list
  and every `MARKER:` line from the mounted `SKILL.md`. Column `a` therefore
  prints `MARKER: release-notes-v1`, column `b` prints
  `MARKER: release-notes-v2` — a missing mount prints no marker and fails
  the task's `contains` expectation.
- Subject evidence in the run record: `run.json` stores per-column subject
  declarations in `same_start_snapshot.subjects` and per-cell
  `subject_mount`; `manifest.json` stores one `kind=subject_mount` evidence
  item per cell. All of them carry only a root alias, a relative path, and a
  content digest — never a host path.

## Run it

```bash
uv run python examples/run-example.py --example skill-quick-compare
# or directly:
python examples/skill-quick-compare/run.py
```

The runner validates the config, executes the two cells, prints the text and
HTML reports, and then asserts the subject evidence above (exit code 1 if
any check fails). Use `--skip-run` to re-check an existing run, `--ui` to
open the web UI afterwards.

## How this maps to the browser quick compare

The Team Server quick compare form generates the same column shape — two
columns identical except `subject` — with three differences that keep this
example offline:

| | Browser quick compare | This example |
| --- | --- | --- |
| Agent | Claude Code (`claude -p …`) | echo harness fixture |
| Subject roots | Server-side user-level roots (`claude-user`, `agents-user`, …) | `project` (the example directory itself) |
| Task workspace | `blank` | `files` (copies `workspace/` so the harness script is present in every cell) |

`MICRO_EVAL_TEST_HARNESS: echo-subject` in each column's `agent.env` is a
**test-harness marker only**: it silences the "agent command is not claude"
validation warning for subject-mounted columns (the transitional I9.1 rule
that every `kind: skill` column mounts Claude Code style). Real agents must
not set it, and it changes nothing about mounting or evidence.

The v1/v2 skill directories are example content of their own — they are not
copies of the test fixtures, which carry internal marker values.
