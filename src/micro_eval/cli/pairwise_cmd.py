"""`micro-eval pairwise` command group: blind comparison view and vote.

Thin typer wrapper around micro_eval.evaluation.pairwise. Both commands read
a single JSON object from stdin and print one JSON object to stdout; on
failure they print ``{"error", "kind", "reason"}`` to stderr and exit 1
(same contract as ``micro-eval config``, consumed by the Team Server UI).
Messages never contain absolute paths or column identities.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, NoReturn

import typer
from pydantic import ValidationError

from micro_eval.evaluation.pairwise import (
    PairwiseError,
    apply_vote,
    build_pairwise_view,
)
from micro_eval.models.evaluation import normalize_failure_tags
from micro_eval.models.pairwise import PairwiseVoteRequest
from micro_eval.store.run_store import RunStore

pairwise_app = typer.Typer(name="pairwise", help="Blind pairwise comparison for two-column runs.")

VALIDATION = "validation"
INTERNAL = "internal"


def _fail(message: str, kind: str, reason: str) -> NoReturn:
    typer.echo(
        json.dumps({"error": message, "kind": kind, "reason": reason}),
        err=True,
    )
    raise typer.Exit(1)


def _read_stdin_json() -> dict[str, Any]:
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        _fail("stdin must contain a single JSON object", VALIDATION, "invalid_json")
    if not isinstance(payload, dict):
        _fail("stdin JSON must be an object", VALIDATION, "invalid_json")
    return payload


def _evaluator_from_payload(payload: dict[str, Any]) -> str:
    evaluator = payload.get("evaluator")
    if not isinstance(evaluator, str):
        _fail("evaluator is required", VALIDATION, "member_required")
    return evaluator


@pairwise_app.command(name="view")
def pairwise_view(
    run_id: str = typer.Option(..., "--run-id", help="Run ID"),
) -> None:
    """Print the blind (or revealed) pairwise view for one member.

    Stdin: ``{"evaluator": "<member>"}``. Stdout: the BlindPairwiseView JSON.
    """
    payload = _read_stdin_json()
    evaluator = _evaluator_from_payload(payload)
    store = RunStore(Path.cwd())
    try:
        view = build_pairwise_view(store, run_id, evaluator)
    except PairwiseError as exc:
        _fail(str(exc), exc.kind, exc.reason)
    except ValidationError as exc:
        _fail("pairwise payload validation failed", VALIDATION, "validation_error")
    except typer.Exit:
        raise
    except Exception:  # noqa: BLE001 - last-resort guard, keeps stderr JSON-only
        _fail("internal error while building the blind view", INTERNAL, "internal")
    sys.stdout.write(view.model_dump_json(indent=2))


@pairwise_app.command(name="vote")
def pairwise_vote(
    run_id: str = typer.Option(..., "--run-id", help="Run ID"),
) -> None:
    """Record one blind pairwise vote for one member.

    Stdin: ``{"pair_id", "winner": left|right|same, "comment", "evaluator",
    "left_failure_tags", "right_failure_tags"}`` (tag lists optional).
    Stdout: the PairwiseVoteResponse JSON (no identity fields).
    """
    payload = _read_stdin_json()
    evaluator = _evaluator_from_payload(payload)
    tags: dict[str, list[str]] = {}
    for key in ("left_failure_tags", "right_failure_tags"):
        try:
            tags[key] = normalize_failure_tags(payload.get(key))
        except ValueError as exc:
            # The message names only the tag position, never its text.
            _fail(f"{key}: {exc}", VALIDATION, "invalid_failure_tags")
    try:
        request = PairwiseVoteRequest(
            pair_id=payload.get("pair_id") or "",
            winner=payload.get("winner") or "",
            comment=payload.get("comment") or "",
            evaluator=evaluator,
            left_failure_tags=tags["left_failure_tags"],
            right_failure_tags=tags["right_failure_tags"],
        )
    except ValidationError:
        _fail("vote payload must contain pair_id and winner", VALIDATION, "invalid_vote")
    store = RunStore(Path.cwd())
    try:
        response = apply_vote(store, run_id, request, evaluator)
    except PairwiseError as exc:
        _fail(str(exc), exc.kind, exc.reason)
    except ValidationError as exc:
        _fail("pairwise payload validation failed", VALIDATION, "validation_error")
    except typer.Exit:
        raise
    except Exception:  # noqa: BLE001 - last-resort guard, keeps stderr JSON-only
        _fail("internal error while applying the vote", INTERNAL, "internal")
    sys.stdout.write(response.model_dump_json(indent=2))
