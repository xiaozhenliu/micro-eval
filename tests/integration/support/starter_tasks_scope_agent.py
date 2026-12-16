#!/usr/bin/env python3
"""Test-local agent for the starter-tasks file_scope check (GRO-1247).

Usage: starter_tasks_scope_agent.py <mode>. It applies the known-good fix like
starter_tasks_solver.py and then, depending on the mode:

- clean: runs the task's unittest suite so Python writes __pycache__ files.
- add_test: adds a new file under <task>/tests/.
- edit_readme: edits <task>/README.md, a file other than the module.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

SOLUTIONS_ROOT = Path(__file__).resolve().parents[2] / "fixtures" / "starter_tasks_solutions"
TASK_MODULES = {
    "date-range-overlap": "date_range_overlap.py",
    "csv-quoted-fields": "csv_quoted_fields.py",
    "lru-cache-order": "lru_cache_order.py",
    "slugify-hyphens": "slugify_hyphens.py",
    "page-bounds": "page_bounds.py",
}


def main() -> int:
    mode = sys.argv[1]
    prompt = sys.stdin.read()
    task_id = next((tid for tid in TASK_MODULES if tid in prompt), None)
    if task_id is None:
        print("agent: unknown task", file=sys.stderr)
        return 1
    task_dir = Path.cwd() / task_id
    shutil.copy2(SOLUTIONS_ROOT / task_id / TASK_MODULES[task_id], task_dir / TASK_MODULES[task_id])
    if mode == "clean":
        subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
            cwd=task_dir, check=True, capture_output=True,
        )
    elif mode == "add_test":
        (task_dir / "tests" / "test_extra.py").write_text("# extra test\n")
    elif mode == "edit_readme":
        with (task_dir / "README.md").open("a") as handle:
            handle.write("\nedited by agent\n")
    else:
        return 2
    print(f"done {mode} {task_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
