"""Source-level contract tests for the skill-quick-compare runner.

The runner shells out to the micro-eval CLI, so its guarantees live in the
argv it builds. Round-5 review finding 6: the report commands must pin
``--run <run_id>`` — the CLI's latest-run fallback would let a concurrently
executing run's results leak into this example's generated artifacts.
"""

from __future__ import annotations

import ast
from pathlib import Path

RUNNER = (
    Path(__file__).resolve().parents[2]
    / "examples"
    / "skill-quick-compare"
    / "run.py"
)


def _call_keywords(tree: ast.AST, func_name: str) -> list[ast.Call]:
    """All calls to run_step(<label>, ...) with the given label string."""
    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Name) or func.id != "run_step":
            continue
        if not node.args or not isinstance(node.args[0], ast.Constant):
            continue
        if node.args[0].value == func_name:
            calls.append(node)
    return calls


def test_report_steps_pin_the_captured_run_id() -> None:
    tree = ast.parse(RUNNER.read_text(encoding="utf-8"))
    for label in ("text report", "HTML report"):
        calls = _call_keywords(tree, label)
        assert len(calls) == 1, f"expected exactly one {label!r} run_step call"
        # The argv list literal must contain --run followed by run_id.
        argv = calls[0].args[1]
        assert isinstance(argv, ast.List), f"{label}: argv must be a list literal"
        names = [getattr(el, "value", getattr(el, "id", None)) for el in argv.elts]
        assert "--run" in names, f"{label}: argv must pass --run"
        run_index = names.index("--run")
        assert names[run_index + 1] == "run_id", (
            f"{label}: --run must be followed by the captured run_id variable"
        )
