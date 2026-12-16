"""Quick-compare tool tier cap persisted in server.json (GRO-1237).

``serve`` writes ``quick_compare_max_tools`` at every start (like subject
roots), and enqueue, the worker, and validation read it back from here. The
cap is a security boundary, so every failure to read it resolves to the
lowest tier ``edit``; a damaged file can never widen it.
"""

from __future__ import annotations

import json
from pathlib import Path

from micro_eval.server.models import QuickCompareTier, coerce_quick_compare_max_tools
from micro_eval.server.subject_roots import SERVER_CONFIG_NAME, write_server_json_key

KEY = "quick_compare_max_tools"


def read_quick_compare_max_tools(data_root: Path | str) -> QuickCompareTier:
    """Cap from ``<data_root>/server.json``; missing, unreadable, or invalid -> ``edit``."""
    try:
        raw = json.loads((Path(data_root) / SERVER_CONFIG_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "edit"
    if not isinstance(raw, dict):
        return "edit"
    return coerce_quick_compare_max_tools(raw.get(KEY))


def write_quick_compare_max_tools(config_path: Path, tier: str) -> None:
    """Atomically replace only the ``quick_compare_max_tools`` key."""
    write_server_json_key(config_path, KEY, coerce_quick_compare_max_tools(tier))


__all__ = ["read_quick_compare_max_tools", "write_quick_compare_max_tools"]
