"""Deterministic fixture agent behind the ``echo`` harness.

Prints the task input unchanged. It calls no model and reads no file, so CI
and contract tests get a reproducible agent without a network or credentials.
"""

from __future__ import annotations

import sys


def main() -> int:
    sys.stdout.write(sys.stdin.read())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
