"""Byte-identical fixture copies across the repo (GRO-1066, R19).

The echo harness fixture has exactly one source of truth:
``tests/fixtures/echo-subject-agent.py``. The skill-quick-compare example
carries a copy so its cells can run the script from the copied task
workspace (the argv placeholders offer no project-root variable). This test
fails when either file drifts, so the copy can never silently diverge from
the fixture the engine tests exercise.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "echo-subject-agent.py"
EXAMPLE_COPY = (
    REPO_ROOT / "examples" / "skill-quick-compare" / "workspace" / "scripts" / "echo-subject-agent.py"
)


def test_example_echo_fixture_is_a_byte_identical_copy() -> None:
    source = FIXTURE.read_bytes()
    copy = EXAMPLE_COPY.read_bytes()
    assert copy == source, (
        "examples/skill-quick-compare/workspace/scripts/echo-subject-agent.py "
        "must stay byte-identical to tests/fixtures/echo-subject-agent.py; "
        "edit the fixture and re-copy it"
    )
