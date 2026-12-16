"""Read the structured output of a harness (GRO-1285).

Today only Claude Code's ``--output-format json``: one JSON object whose
``result`` string is the final answer. Everything returned here has already
passed through the cell's ``Redactor``.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from micro_eval.engine.adapter import Redactor


@dataclass(frozen=True)
class ClaudeOutput:
    """Cell output text plus the redacted raw JSON, stored as its own artifact."""

    result: str
    raw_json: str


def _redact_strings(value: Any, redactor: Redactor) -> Any:
    """Redact every decoded string (keys included).

    A secret containing a quote or newline appears JSON-escaped in the raw
    text, where a plain text replace would miss it; redacting the decoded
    strings catches it.
    """
    if isinstance(value, str):
        return redactor.redact(value)
    if isinstance(value, list):
        return [_redact_strings(item, redactor) for item in value]
    if isinstance(value, dict):
        return {redactor.redact(str(key)): _redact_strings(item, redactor) for key, item in value.items()}
    return value


def extract_claude_output(stdout: str, redactor: Redactor, *, cap_bytes: int) -> ClaudeOutput | None:
    """Parse Claude Code JSON stdout, or ``None`` to show stdout as-is.

    ``None`` covers every non-happy case (not JSON, not an object, no string
    ``result``), so a timed-out, killed or erroring harness falls back to the
    raw (already redacted) stdout.
    """
    try:
        data = json.loads(stdout)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("result"), str):
        return None
    try:
        redacted = _redact_strings(data, redactor)
        # A second pass over the serialized text also covers numeric values.
        # Compact and never truncated: a cut-off JSON document would be
        # invalid. The artifact store decides whether it fits the artifact cap.
        raw_json = redactor.redact(json.dumps(redacted, ensure_ascii=False, separators=(",", ":")))
    except RecursionError:
        return None
    result = redactor.redact_bounded(data["result"], truncated=False, cap_bytes=cap_bytes)
    return ClaudeOutput(result=result, raw_json=raw_json)


@dataclass(frozen=True)
class ClaudeCost:
    """Self-reported cost: an amount, or a fixed warning code (never both)."""

    amount_usd: float | None
    warning: str | None


def read_claude_cost(stdout: str, *, cap_bytes: int) -> ClaudeCost:
    """Read ``total_cost_usd`` from Claude Code's JSON result object.

    Only the harness's own structured output is trusted: stdout that is not a
    single JSON object (for example plain text whose last line the model wrote)
    yields no amount. Input over ``cap_bytes`` is not parsed. The amount must
    be a finite non-negative number; the warning is a fixed code that never
    echoes harness text.
    """
    # Cheap length bound first: a character is at most 4 UTF-8 bytes, so
    # anything longer than cap_bytes characters is certainly over the cap.
    if len(stdout) > cap_bytes or len(stdout.encode("utf-8", "replace")) > cap_bytes:
        return ClaudeCost(None, "cost_output_over_cap")
    try:
        data = json.loads(stdout)
    except (ValueError, RecursionError):
        return ClaudeCost(None, "cost_output_not_json")
    if not isinstance(data, dict):
        return ClaudeCost(None, "cost_output_not_json")
    if "total_cost_usd" not in data:
        return ClaudeCost(None, "cost_missing")
    value = data["total_cost_usd"]
    # bool is an int subclass; a boolean is not an amount.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return ClaudeCost(None, "cost_invalid")
    try:
        amount = float(value)
    except OverflowError:
        return ClaudeCost(None, "cost_invalid")
    if not math.isfinite(amount) or amount < 0:
        return ClaudeCost(None, "cost_invalid")
    return ClaudeCost(amount, None)
