"""Apply a human evaluation to a run cell via stdin JSON."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import typer

from micro_eval.evaluation.human import build_human_evaluation
from micro_eval.store.run_store import RunStore


def apply_evaluation_command(
    run_id: str = typer.Option(..., "--run-id", help="Run ID"),
    cell_id: str = typer.Option(..., "--cell-id", help="Cell ID"),
    tag: list[str] = typer.Option(
        [],
        "--tag",
        help="Failure tag for this human review (repeatable, max 10, [a-z0-9][a-z0-9_-]{0,39}).",
    ),
) -> None:
    """Apply a human evaluation and recompute the run decision.

    Reads a JSON payload from stdin with fields: pass_fail, score, scores,
    comment, evaluator, failure_tags (optional).  ``--tag`` values are merged
    after the payload's failure_tags.  Writes {evaluation, evidence, decision} JSON to stdout.
    """
    project_root = Path.cwd()
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError as exc:
        typer.echo(f"Invalid JSON on stdin: {exc}", err=True)
        raise typer.Exit(1)

    payload_tags = payload.get("failure_tags")
    if payload_tags is None:
        payload_tags = []
    if not isinstance(payload_tags, list):
        typer.echo("failure_tags must be a list of strings", err=True)
        raise typer.Exit(1)
    try:
        evaluation, evidence = build_human_evaluation(
            failure_tags=[*payload_tags, *tag],
            cell_id=cell_id,
            pass_fail=payload.get("pass_fail"),
            score=payload.get("score"),
            scores=payload.get("scores"),
            comment=payload.get("comment", ""),
            evaluator=payload.get("evaluator", "human"),
        )
    except ValueError as exc:
        # Pydantic's ValidationError subclasses ValueError; only our own
        # messages are safe to show (they never echo tag text).
        typer.echo(_safe_error(exc), err=True)
        raise typer.Exit(1)
    store = RunStore(project_root)
    try:
        record = store.append_evaluation(
            run_id=run_id,
            cell_id=cell_id,
            evaluation=evaluation,
            evidence=evidence,
        )
    except (FileNotFoundError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1)

    result = {
        "evaluation": evaluation.model_dump(mode="json"),
        "evidence": evidence.model_dump(mode="json"),
        "decision": record.decision.model_dump(mode="json") if record.decision else None,
    }
    sys.stdout.write(json.dumps(result))


def _safe_error(exc: ValueError) -> str:
    """Return a bounded error line that never echoes raw input values."""
    from pydantic import ValidationError

    if isinstance(exc, ValidationError):
        fields = sorted({".".join(str(part) for part in err["loc"]) for err in exc.errors()})
        return f"Invalid evaluation: check fields {', '.join(fields)[:200]}"
    return str(exc)[:300]
