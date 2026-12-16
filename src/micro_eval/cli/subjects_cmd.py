"""`micro-eval subjects` command group: read-only subject listing (GRO-1063).

Local mode takes ``--project`` (plus optional ``--subject-root`` flags, the
same semantics as run/validate/build-plan); Team Server mode takes
``--data-root`` and reads the roots persisted by ``serve``. The command never
writes files and never spawns a subprocess.

Error contract (same as ``micro-eval config``): on failure a single JSON
object goes to stderr, ``{"error": "<message>", "kind": <kind>}``, exit code
1. Messages never contain absolute host paths.
"""

from __future__ import annotations

import json
from pathlib import Path

import typer

from micro_eval.engine.subjects import SubjectListing, build_subject_roots, list_subjects

subjects_app = typer.Typer(name="subjects", help="List selectable subjects (read-only).")


def _fail(message: str, kind: str) -> None:
    typer.echo(json.dumps({"error": message, "kind": kind}), err=True)
    raise typer.Exit(1)


@subjects_app.command(name="list")
def subjects_list(
    project: Path | None = typer.Option(
        None, "--project", help="Local project root (the eval.yaml directory); roots include 'project'."
    ),
    data_root: Path | None = typer.Option(
        None, "--data-root", help="Team Server data root: roots are read from its server.json."
    ),
    subject_root: list[str] | None = typer.Option(
        None, "--subject-root",
        help="Subject root as ALIAS=PATH (repeatable, --project mode only). Replaces the default user-level roots.",
    ),
) -> None:
    """Print the selectable subjects of the effective roots as one JSON object."""
    if (project is None) == (data_root is None):
        _fail("exactly one of --project or --data-root is required", "validation")
    if data_root is not None and subject_root:
        _fail("--subject-root cannot be combined with --data-root", "validation")

    try:
        if project is not None:
            roots = build_subject_roots(project, subject_root)
        else:
            from micro_eval.server.subject_roots import (
                ServerSubjectRootsError, read_server_subject_roots,
            )

            assert data_root is not None  # narrowed by the guard above
            try:
                roots = read_server_subject_roots(data_root.expanduser())
            except ServerSubjectRootsError as exc:
                _fail(str(exc), "internal")
        listing: SubjectListing = list_subjects(roots)
    except ValueError as exc:
        _fail(str(exc), "validation")
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001 - last-resort guard, keeps stderr JSON-only
        _fail(f"internal error ({type(exc).__name__})", "internal")
    typer.echo(listing.model_dump_json(indent=2))
