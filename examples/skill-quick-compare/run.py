#!/usr/bin/env python3
"""Run the skill-quick-compare example through a cross-platform Python entrypoint.

Offline, deterministic, CI-runnable: no model, no network, no secrets. The
two columns mount the same skill name (release-notes) from two different
subject directories (v1 baseline, v2 candidate) and run the echo harness
fixture, which prints the mounted file list and each MARKER line.

Usage:
    python examples/skill-quick-compare/run.py            # validate + run + report + evidence checks
    python examples/skill-quick-compare/run.py --skip-run # validate + report from existing runs
    python examples/skill-quick-compare/run.py --ui       # also launch the web UI

Expected outcome:
  - 2 cells (1 task x 2 columns x 1 repetition) pass the contains check
  - column a stdout carries "MARKER: release-notes-v1" (and never v2)
  - column b stdout carries "MARKER: release-notes-v2" (and never v1)
  - run.json records per-column subject evidence; the manifest records one
    kind=subject_mount evidence item per cell; none of them carry host paths
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Sequence

EXAMPLE_NAME = "skill-quick-compare"

V1_MARKER = "MARKER: release-notes-v1"
V2_MARKER = "MARKER: release-notes-v2"


def main() -> int:
    args = parse_args()
    repo_root = Path(__file__).resolve().parents[2]
    example_root = Path(__file__).resolve().parent
    config_name = "eval.yaml"
    command_prefix = micro_eval_command(repo_root)

    if command_prefix is None:
        print(
            "Could not find a runnable micro-eval CLI. Install uv, install micro-eval, "
            "or run this script from a Python environment with the project dependencies.",
            file=sys.stderr,
            flush=True,
        )
        return 2
    if args.max_concurrency < 1:
        print("--max-concurrency must be >= 1", file=sys.stderr, flush=True)
        return 2

    print(f"Running {EXAMPLE_NAME} from {example_root}", flush=True)
    print("This example demonstrates:", flush=True)
    print("  - Per-column subject mounting (same skill name, two versions)", flush=True)
    print("  - Echo harness fixture output proving each column got its own subject", flush=True)
    print("  - Subject evidence in run.json and manifest.json without host paths", flush=True)

    run_step("validate", [*command_prefix, "validate", "--config", config_name], cwd=example_root)

    run_id: str | None = None
    if not args.skip_run:
        # Capture THIS run's id from its own `--format json` stdout; picking
        # the "latest" run directory instead could mix in the output of a
        # concurrently executing run.
        print("\n==> run (json captured for evidence checks)", flush=True)
        result = subprocess.run(
            [
                *command_prefix,
                "run",
                "--config",
                config_name,
                "--max-concurrency",
                str(args.max_concurrency),
                "--format",
                "json",
            ],
            cwd=example_root,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            sys.stdout.write(result.stdout)
            sys.stderr.write(result.stderr)
            return result.returncode
        try:
            record = json.loads(result.stdout)
            run_id = record["id"]
        except json.JSONDecodeError:
            print("run finished but its JSON output could not be parsed", file=sys.stderr, flush=True)
            return 1
        for cell_result in record.get("results", []):
            print(
                f"  cell {cell_result['cell_id']}: {cell_result['status']} "
                f"({cell_result['latency_s']:.2f}s)",
                flush=True,
            )
        print(f"run id: {run_id}", flush=True)
    else:
        run_dir = example_root / ".micro-eval" / "runs"
        candidates = sorted(
            (path for path in run_dir.glob("*/run.json") if path.is_file()),
            key=lambda path: path.stat().st_mtime,
        )
        if not candidates:
            print("--skip-run needs an existing run; run without --skip-run first", file=sys.stderr, flush=True)
            return 2
        run_id = json.loads(candidates[-1].read_text(encoding="utf-8"))["id"]
        print(f"reusing existing run id: {run_id}", flush=True)

    run_step("list", [*command_prefix, "list"], cwd=example_root)
    # Reports are pinned to THIS run's id (round-5 review finding 6): the
    # latest-run fallback would let a concurrently executing run's results
    # leak into the generated text/HTML artifacts.
    run_step("text report", [*command_prefix, "report", "--format", "text", "--run", run_id], cwd=example_root)
    run_step(
        "HTML report",
        [
            *command_prefix,
            "report",
            "--format",
            "html",
            "--output",
            "report.html",
            "--run",
            run_id,
        ],
        cwd=example_root,
    )

    ok = verify_subject_evidence(example_root, run_id)

    print(f"\nDone. Static report: {example_root / 'report.html'}", flush=True)
    if args.ui:
        ui_env = {"MICRO_EVAL_PROJECT_ROOT": str(example_root)}
        run_step("UI", [*command_prefix, "ui", "--port", str(args.port)], cwd=repo_root, env_overlay=ui_env)
    else:
        print(f"Optional UI: python examples/{EXAMPLE_NAME}/run.py --ui", flush=True)
    return 0 if ok else 1


def verify_subject_evidence(example_root: Path, run_id: str) -> bool:
    """Assert the subject-mount contract on this example's fresh output.

    Returns True when every assertion holds; prints each check result so the
    CI log explains any failure. Exits are left to the caller so the runner
    still prints its report paths first.
    """
    run_dir = example_root / ".micro-eval" / "runs" / run_id
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    failures: list[str] = []

    def check(label: str, condition: bool) -> None:
        print(f"  [{'ok' if condition else 'FAIL'}] {label}", flush=True)
        if not condition:
            failures.append(label)

    print(f"\n==> subject evidence checks (run {run_id})", flush=True)

    # (2) Each column's stdout carries its own version marker and never the
    # other side's — a failed mount prints no marker at all.
    by_column = {result["configuration_id"]: result for result in record["results"]}
    for column, own, other in (("a", V1_MARKER, V2_MARKER), ("b", V2_MARKER, V1_MARKER)):
        stdout = by_column[column]["stdout_summary"]
        check(f"column {column} stdout carries {own}", own in stdout)
        check(f"column {column} stdout omits the other marker", other not in stdout)

    # (3) The same-start snapshot pins both subjects to the project root with
    # distinct digests.
    subjects = (record.get("same_start_snapshot") or {}).get("subjects") or {}
    entry_a, entry_b = subjects.get("a"), subjects.get("b")
    check("snapshot subject a records root_alias project", bool(entry_a) and entry_a["root_alias"] == "project")
    check("snapshot subject b records root_alias project", bool(entry_b) and entry_b["root_alias"] == "project")
    check(
        "snapshot relative paths are the two skill directories",
        bool(entry_a)
        and bool(entry_b)
        and entry_a["relative_path"] == "skills/v1/release-notes"
        and entry_b["relative_path"] == "skills/v2/release-notes",
    )
    check("the two subject digests differ", bool(entry_a) and bool(entry_b) and entry_a["digest"] != entry_b["digest"])

    # (4) Every cell has exactly one kind=subject_mount evidence item in the
    # manifest (a set comparison alone would pass on duplicates — adversarial
    # review finding 7).
    mount_evidence = [item for item in manifest.get("evidence", []) if item.get("kind") == "subject_mount"]
    cell_ids = {result["cell_id"] for result in record["results"]}
    evidence_cells = [item["cell_id"] for item in mount_evidence]
    check("every cell has a subject_mount evidence item", set(evidence_cells) == cell_ids)
    per_cell_counts: dict[str, int] = {}
    for cell_id in evidence_cells:
        per_cell_counts[cell_id] = per_cell_counts.get(cell_id, 0) + 1
    check("each cell has exactly one subject_mount evidence item", set(per_cell_counts) == cell_ids and all(n == 1 for n in per_cell_counts.values()))
    for item in mount_evidence:
        check(
            f"evidence {item['cell_id']} mount_path is cell-relative",
            str(item.get("metadata", {}).get("mount_path", "")).startswith(".claude/skills/"),
        )

    # (5) Subject-related evidence never carries host paths: no absolute
    # example path, no leading "/" in any path-ish subject field.
    host_root = str(example_root)
    serialized_subjects = json.dumps(subjects)
    serialized_mounts = json.dumps([result.get("subject_mount") for result in record["results"]])
    serialized_evidence = json.dumps(mount_evidence)
    for label, blob in (
        ("snapshot subjects", serialized_subjects),
        ("results[].subject_mount", serialized_mounts),
        ("manifest subject_mount evidence", serialized_evidence),
    ):
        check(f"{label} carry no host paths", host_root not in blob)
    for blob in (serialized_subjects, serialized_mounts, serialized_evidence):
        for value in _path_values(json.loads(blob)):
            check(f"path field {value!r} is relative", not str(value).startswith("/"))

    if failures:
        print(f"\n{len(failures)} subject evidence check(s) failed:", file=sys.stderr, flush=True)
        for label in failures:
            print(f"  - {label}", file=sys.stderr, flush=True)
        return False
    print("all subject evidence checks passed", flush=True)
    return True


def _path_values(node: object) -> list[str]:
    """Collect the values of path-ish subject fields (relative_path, mount_path)."""
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("relative_path", "mount_path") and isinstance(value, str):
                found.append(value)
            else:
                found.extend(_path_values(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_path_values(item))
    return found


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=f"Run the {EXAMPLE_NAME} micro-eval example.")
    parser.add_argument(
        "--skip-run",
        action="store_true",
        help="Validate and regenerate reports from existing runs without re-running.",
    )
    parser.add_argument(
        "--max-concurrency",
        type=int,
        default=1,
        help="Maximum concurrent cells (default: 1).",
    )
    parser.add_argument(
        "--ui",
        action="store_true",
        help="Launch the web UI after generating reports.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=3000,
        help="UI port when --ui is set (default: 3000).",
    )
    return parser.parse_args()


def micro_eval_command(repo_root: Path) -> list[str] | None:
    uv = shutil.which("uv")
    if uv:
        return [uv, "run", "--project", str(repo_root), "micro-eval"]
    installed_cli = shutil.which("micro-eval")
    if installed_cli:
        return [installed_cli]
    src_dir = repo_root / "src"
    if src_dir.exists():
        return [sys.executable, "-m", "micro_eval.cli.main"]
    return None


def run_step(
    label: str,
    command: Sequence[str],
    *,
    cwd: Path,
    env_overlay: dict[str, str] | None = None,
) -> None:
    print(f"\n==> {label}", flush=True)
    env = os.environ.copy()
    if command[:3] == [sys.executable, "-m", "micro_eval.cli.main"]:
        src_dir = Path(__file__).resolve().parents[2] / "src"
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = str(src_dir) if not existing else f"{src_dir}{os.pathsep}{existing}"
    if env_overlay:
        env.update(env_overlay)
    result = subprocess.run(list(command), cwd=cwd, env=env, check=False)
    if result.returncode != 0:
        raise SystemExit(result.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
