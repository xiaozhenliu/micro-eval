#!/usr/bin/env bash
# codex-review.sh — independent Codex review of a fixed commit range (contract: docs/agents/review.md).
#
# Steps, in order:
#   1. Create .local/review/<issue>-<timestamp>/, check out the reviewed head as a disposable
#      detached worktree, and install its own dependencies there (uv sync --frozen --all-extras;
#      npm ci in ui/ when the diff touches ui/). The reviewer never runs in the live dev checkout.
#   2. Copy the issue's evidence directory .local/<issue lowercase>/ into the worktree, if any.
#   3. Build the prompt from the template in docs/agents/review.md plus --prompt-file
#      (the issue's acceptance criteria, previous-round findings, evidence paths).
#   4. Run `codex exec` inside the worktree with the workspace-write sandbox and the sandbox
#      network left off; dependencies were installed before the review started. Plain `exec`,
#      not `exec review`: the review subcommand imposes its own report format and drops the
#      template's VERDICT line (2026-10-06 trial run).
#   5. Afterwards verify the worktree has no changes and HEAD is still the reviewed head;
#      otherwise the review is INVALID. Keep prompt, command, env, codex output, report and
#      verdict in the run directory; remove the worktree unless --keep or INVALID.
#
# Usage:
#   scripts/codex-review.sh --issue GRO-123 --base <ref> --head <ref> --prompt-file FILE
#                           [--model gpt-6.1-sol] [--effort high] [--keep] [--allow-docs-only]
#
#   The first line printed is the run directory. A review takes 10-20 minutes; run it with
#   nohup and poll <run dir>/verdict.txt.
#   Exit codes: 0 review finished and the environment check passed (read the VERDICT line in
#   verdict.txt); 1 argument or environment error; 2 review INVALID; 3 codex exited non-zero.
set -u

ISSUE=""; BASE=""; HEAD_REF=""; PROMPT_FILE=""; MODEL="gpt-6.1-sol"; EFFORT="high"
KEEP=0; ALLOW_DOCS_ONLY=0

usage() { sed -n '2,26p' "$0"; exit 1; }
die() { echo "codex-review: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --issue) ISSUE="${2:-}"; shift 2 || usage ;;
    --base) BASE="${2:-}"; shift 2 || usage ;;
    --head) HEAD_REF="${2:-}"; shift 2 || usage ;;
    --prompt-file) PROMPT_FILE="${2:-}"; shift 2 || usage ;;
    --model) MODEL="${2:-}"; shift 2 || usage ;;
    --effort) EFFORT="${2:-}"; shift 2 || usage ;;
    --keep) KEEP=1; shift ;;
    --allow-docs-only) ALLOW_DOCS_ONLY=1; shift ;;
    -h|--help) usage ;;
    *) echo "codex-review: unknown argument $1" >&2; usage ;;
  esac
done
[ -n "$ISSUE" ] && [ -n "$BASE" ] && [ -n "$HEAD_REF" ] && [ -n "$PROMPT_FILE" ] || usage

# The issue id becomes a path component and model/effort become TOML values: allow only safe characters.
[[ "$ISSUE" =~ ^[A-Za-z]+-[0-9]+(-r[0-9]+)?$ ]] || die "--issue must look like GRO-123 or GRO-123-r2: $ISSUE"
[[ "$MODEL" =~ ^[A-Za-z0-9._-]+$ ]] || die "invalid --model: $MODEL"
[[ "$EFFORT" =~ ^(minimal|low|medium|high|xhigh)$ ]] || die "invalid --effort: $EFFORT"
[ -r "$PROMPT_FILE" ] || die "cannot read --prompt-file $PROMPT_FILE"
PROMPT_FILE=$(cd "$(dirname "$PROMPT_FILE")" && pwd)/$(basename "$PROMPT_FILE")

ROOT=$(git rev-parse --show-toplevel 2>/dev/null) || die "not inside a git repository"
cd "$ROOT" || exit 1
for tool in git codex uv python3; do
  command -v "$tool" >/dev/null 2>&1 || die "missing $tool"
done

BASE_SHA=$(git rev-parse --verify --quiet "${BASE}^{commit}") || die "cannot resolve base: $BASE"
HEAD_SHA=$(git rev-parse --verify --quiet "${HEAD_REF}^{commit}") || die "cannot resolve head: $HEAD_REF"
TEMPLATE_DOC="$ROOT/docs/agents/review.md"
[ -r "$TEMPLATE_DOC" ] || die "missing prompt template $TEMPLATE_DOC"

CHANGED=$(git diff --name-only "$BASE_SHA" "$HEAD_SHA")
[ -n "$CHANGED" ] || die "no changes between $BASE_SHA and $HEAD_SHA"
# AGENTS.md: documentation-only changes are not sent to Codex review.
if ! printf '%s\n' "$CHANGED" | grep -qvE '\.(md|txt)$'; then
  [ "$ALLOW_DOCS_ONLY" -eq 1 ] || die "the range only changes documentation; AGENTS.md says not to send it to Codex review (override with --allow-docs-only)"
fi
NEEDS_UI=0
if printf '%s\n' "$CHANGED" | grep -q '^ui/'; then
  NEEDS_UI=1
  command -v npm >/dev/null 2>&1 || die "the range touches ui/ but npm is missing"
fi

REVIEW_ROOT="$ROOT/.local/review"
RUN_DIR="$REVIEW_ROOT/${ISSUE}-$(date +%Y%m%d-%H%M%S)"
WT="$RUN_DIR/worktree"
[ ! -e "$RUN_DIR" ] || die "run directory already exists: $RUN_DIR"
mkdir -p "$RUN_DIR" || exit 1
echo "$RUN_DIR"

# Delete only a worktree this script created: the path must sit at .local/review/<run>/worktree
# and carry a worktree .git file. An empty or wrong variable never reaches the delete.
remove_worktree() {
  case "$1" in
    "$REVIEW_ROOT"/*/worktree) [ -f "$1/.git" ] && git worktree remove --force "$1" ;;
    *) echo "codex-review: refusing to delete a path this script did not create: $1" >&2; return 1 ;;
  esac
}
fail_setup() {
  echo "codex-review: $1" >&2
  remove_worktree "$WT" >/dev/null 2>&1
  exit 1
}

# 1. Disposable worktree with its own dependencies.
git worktree add --detach "$WT" "$HEAD_SHA" >"$RUN_DIR/worktree-add.log" 2>&1 \
  || die "worktree creation failed, see $RUN_DIR/worktree-add.log"
# --frozen keeps uv.lock untouched; a rewritten lock would make the worktree dirty.
# --all-extras matches docs/DEVELOPMENT.md: pytest and the judge/remote test deps are extras.
( cd "$WT" && uv sync --frozen --all-extras ) >"$RUN_DIR/uv-sync.log" 2>&1 \
  || fail_setup "uv sync failed, see $RUN_DIR/uv-sync.log"
if [ "$NEEDS_UI" -eq 1 ]; then
  # Pin the official registry: an inherited NPM_CONFIG_REGISTRY mirror must not leak into installs.
  ( cd "$WT/ui" && NPM_CONFIG_REGISTRY=https://registry.npmjs.org/ npm ci --no-audit --no-fund ) \
    >"$RUN_DIR/npm-ci.log" 2>&1 || fail_setup "npm ci failed, see $RUN_DIR/npm-ci.log"
fi

# 2. Evidence directory. .local/ is untracked, so a clean checkout would not contain it.
# A review-round suffix (GRO-123-r2) falls back to the issue's directory.
EVIDENCE_SLUG=$(printf '%s' "$ISSUE" | tr '[:upper:]' '[:lower:]')
EVIDENCE_SRC="$ROOT/.local/$EVIDENCE_SLUG"
[ -d "$EVIDENCE_SRC" ] || EVIDENCE_SRC="$ROOT/.local/${EVIDENCE_SLUG%-r[0-9]*}"
if [ -d "$EVIDENCE_SRC" ]; then
  mkdir -p "$WT/.local" && cp -R "$EVIDENCE_SRC" "$WT/.local/" \
    && echo "codex-review: copied evidence $EVIDENCE_SRC" >&2 \
    || echo "codex-review: evidence copy failed: $EVIDENCE_SRC" >&2
fi

# 3. Prompt.
python3 - "$TEMPLATE_DOC" "$ISSUE" "$BASE_SHA" "$HEAD_SHA" "$PROMPT_FILE" >"$RUN_DIR/prompt.md" <<'PYEOF' \
  || fail_setup "could not build the prompt from docs/agents/review.md"
import pathlib
import sys

doc, issue, base, head, extra = sys.argv[1:6]
text = pathlib.Path(doc).read_text(encoding="utf-8")
start, end = "<!-- review-prompt:start -->", "<!-- review-prompt:end -->"
if start not in text or end not in text:
    sys.exit("codex-review: docs/agents/review.md lacks the prompt template markers")
body = text.split(start, 1)[1].split(end, 1)[0].strip("\n")
lines = body.splitlines()
if lines and lines[0].startswith("```"):
    lines = lines[1:]
if lines and lines[-1].startswith("```"):
    lines = lines[:-1]
body = "\n".join(lines)
body = body.replace("{{ISSUE}}", issue).replace("{{BASE}}", base).replace("{{HEAD}}", head)
body += "\n\n## Issue-specific material for " + issue + "\n\n"
body += pathlib.Path(extra).read_text(encoding="utf-8").strip("\n")
print(body)
PYEOF

{
  echo "issue: $ISSUE"; echo "base: $BASE_SHA"; echo "head: $HEAD_SHA"
  echo "model: $MODEL"; echo "effort: $EFFORT"; echo "service_tier: priority"
  echo "ui_dependencies: $NEEDS_UI"
  echo "codex: $(codex --version 2>/dev/null)"
  echo "started_at: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
} >"$RUN_DIR/env.txt"

# Every value is a separate argv element; nothing passes through a shell. The sandbox network
# stays off and the default environment-variable filtering stays on.
CODEX_CMD=(codex exec -m "$MODEL"
  -c "model_reasoning_effort=\"$EFFORT\""
  -c 'service_tier="priority"'
  -s workspace-write
  -o "$RUN_DIR/review.md"
  -)
printf '%q ' "${CODEX_CMD[@]}" >"$RUN_DIR/command.txt"; echo '< prompt.md' >>"$RUN_DIR/command.txt"
git -C "$ROOT" for-each-ref --format='%(refname) %(objectname)' >"$RUN_DIR/refs-before.txt"

# 4. Review.
( cd "$WT" && "${CODEX_CMD[@]}" <"$RUN_DIR/prompt.md" >"$RUN_DIR/codex.out" 2>"$RUN_DIR/codex.err" )
CODEX_EXIT=$?
{ echo "finished_at: $(date -u +%Y-%m-%dT%H:%M:%SZ)"; echo "codex_exit: $CODEX_EXIT"; } >>"$RUN_DIR/env.txt"

# 5. Environment check.
git -C "$ROOT" for-each-ref --format='%(refname) %(objectname)' >"$RUN_DIR/refs-after.txt"
PROBLEMS=()
STATUS_OUT=$(git -C "$WT" status --porcelain 2>&1)
[ -z "$STATUS_OUT" ] || PROBLEMS+=("worktree has changes: $(printf '%s' "$STATUS_OUT" | head -n 5 | tr '\n' ';')")
WT_HEAD=$(git -C "$WT" rev-parse HEAD 2>/dev/null)
[ "$WT_HEAD" = "$HEAD_SHA" ] || PROBLEMS+=("worktree HEAD changed to ${WT_HEAD:-unknown}")
# Main-checkout refs may move because the implementer keeps committing; record it, do not fail.
REF_WARNING=""
cmp -s "$RUN_DIR/refs-before.txt" "$RUN_DIR/refs-after.txt" \
  || REF_WARNING="warning: main checkout refs changed during the review (see refs-before/after)"
REVIEW_VERDICT="UNKNOWN"
if [ -f "$RUN_DIR/review.md" ]; then
  REVIEW_VERDICT=$(grep -m1 -oE '^VERDICT: (PASS|FAIL)' "$RUN_DIR/review.md" | sed 's/^VERDICT: //')
  [ -n "$REVIEW_VERDICT" ] || REVIEW_VERDICT="UNKNOWN"
fi
{
  if [ ${#PROBLEMS[@]} -eq 0 ]; then echo "VALID"; else echo "INVALID"; printf '%s\n' "${PROBLEMS[@]}"; fi
  echo "VERDICT: $REVIEW_VERDICT"
  [ -z "$REF_WARNING" ] || echo "$REF_WARNING"
  echo "codex_exit: $CODEX_EXIT"
} >"$RUN_DIR/verdict.txt"
cat "$RUN_DIR/verdict.txt"

if [ ${#PROBLEMS[@]} -eq 0 ] && [ "$KEEP" -eq 0 ]; then
  remove_worktree "$WT" >/dev/null 2>&1 || echo "codex-review: could not remove $WT; run git worktree remove --force on it" >&2
else
  echo "codex-review: worktree kept at $WT (INVALID or --keep); remove it with git worktree remove --force" >&2
fi
echo "codex-review: report $RUN_DIR/review.md"
[ ${#PROBLEMS[@]} -eq 0 ] || exit 2
[ "$CODEX_EXIT" -eq 0 ] || exit 3
exit 0
