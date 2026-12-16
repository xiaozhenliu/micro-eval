"""Deterministic harness fixture: report mounted Claude Code skills.

Reads ./.claude/skills/*/SKILL.md relative to the cell workspace (cwd),
prints the sorted mounted file list and every 'MARKER: <value>' line.
Prints 'MOUNTED: none' and no MARKER line when nothing is mounted.
"""

from __future__ import annotations

import sys
from pathlib import Path


def main() -> int:
    # Drain stdin so the fixture works with input_mode: stdin.
    sys.stdin.read()
    root = Path(".claude/skills")
    mounted: list[str] = []
    markers: list[str] = []
    if root.is_dir():
        for skill_dir in sorted(entry for entry in root.iterdir() if entry.is_dir()):
            for path in sorted(skill_dir.rglob("*")):
                if path.is_file():
                    mounted.append(path.as_posix())
                    if path.name == "SKILL.md":
                        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                            if line.startswith("MARKER: "):
                                markers.append(line)
    if mounted:
        for item in mounted:
            print(f"MOUNTED: {item}")
    else:
        print("MOUNTED: none")
    for marker in markers:
        print(marker)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
