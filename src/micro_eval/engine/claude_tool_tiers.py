"""Claude Code tool permission tiers for quick compare (GRO-1201).

The tiers are the single source of truth for which tools a quick-compare
column may use. Everything here is constant data: the argv is assembled as a
list from enum tiers and fixed tool names, user text never reaches it, and
``bypassPermissions`` is never used (it cannot be narrowed).

``allowed_argv_suffix`` and ``tier_from_argv`` are exact inverses, so the
engine can recognise a quick-compare column from its argv alone without a new
eval.yaml field. Any argv that does not match byte for byte maps to ``None``.

Two argv forms are recognised (GRO-1288): the legacy hand-assembled argv of
projects generated before the component form, and the argv a ``claude-code``
component column derives for the quick-compare tier params (no model,
``acceptEdits``, ``--max-turns 10``, ``allowed_tools`` = the tier tools). The
component form is built through the harness catalog builder so the two cannot
drift. A hand-written ``claude-code`` column that derives exactly that argv is
recognised the same way; that is the same exact-argv rule the legacy form has.
"""

from __future__ import annotations

from typing import Any, Literal

from micro_eval.harness.catalog import get_harness

ToolTier = Literal["edit", "web", "shell"]

# Lowest to highest permission.
TIERS: tuple[ToolTier, ...] = ("edit", "web", "shell")

# Base argv shared by every tier. ``--setting-sources project`` keeps user-level
# ``~/.claude`` settings and skills out of the cell; ``acceptEdits`` only
# auto-accepts edits inside the cell workspace.
BASE_ARGV: tuple[str, ...] = (
    "claude", "-p",
    "--setting-sources", "project",
    "--permission-mode", "acceptEdits",
    "--max-turns", "10",
)

ALLOWED_TOOLS_FLAG = "--allowedTools"

# Tool names per tier (cumulative). Constants only.
TIER_TOOLS: dict[str, tuple[str, ...]] = {
    "edit": (),
    "web": ("WebSearch", "WebFetch"),
    "shell": ("WebSearch", "WebFetch", "Bash"),
}


def tier_rank(tier: str) -> int:
    return TIERS.index(tier)  # type: ignore[arg-type]


def allowed_argv_suffix(tier: str) -> list[str]:
    """Argv appended after the base for ``tier``.

    ``--allowedTools`` takes a comma- or space-separated list (verified with
    ``claude --help`` and a real run); one comma-joined token is used so the
    variadic option can never swallow another argument.
    """
    tools = TIER_TOOLS[tier]
    return [ALLOWED_TOOLS_FLAG, ",".join(tools)] if tools else []


def argv_for_tier(tier: str, base: tuple[str, ...] | list[str] = BASE_ARGV) -> list[str]:
    return [*base, *allowed_argv_suffix(tier)]


# Params of a generated quick-compare column (written explicitly into
# eval.yaml, so recognition never depends on catalog defaults).
QUICK_MAX_TURNS = 10
QUICK_PERMISSION_MODE = "acceptEdits"


def component_params_for_tier(tier: str) -> dict[str, Any]:
    """The ``params`` block of a generated component column for ``tier``."""
    return {
        "max_turns": QUICK_MAX_TURNS,
        "permission_mode": QUICK_PERMISSION_MODE,
        "allowed_tools": list(TIER_TOOLS[tier]),
    }


def component_argv_for_tier(tier: str) -> list[str]:
    """Argv a ``claude-code`` column derives for the quick-compare ``tier``."""
    build_argv = get_harness("claude-code").build_argv
    assert build_argv is not None
    return build_argv(None, component_params_for_tier(tier), None)


def tier_from_argv(argv: list[str] | tuple[str, ...]) -> ToolTier | None:
    """Exact inverse of the legacy and the component argv builders per tier."""
    argv_list = list(argv)
    for tier in TIERS:
        if argv_list == argv_for_tier(tier) or argv_list == component_argv_for_tier(tier):
            return tier
    return None
