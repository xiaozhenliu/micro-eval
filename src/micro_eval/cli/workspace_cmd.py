"""Workspace management CLI commands."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from micro_eval.server.workspace import WorkspaceError, WorkspaceManager

workspace_app = typer.Typer(name="workspace", help="Manage server workspaces.")


def _default_data_root() -> Path:
    return Path.home() / ".micro-eval-server"


@workspace_app.command(name="create")
def workspace_create(
    name: str = typer.Option(..., "--name", help="Workspace name"),
    owner: str = typer.Option(..., "--owner", help="Owner identifier"),
    template: str | None = typer.Option(None, "--template", help="Template ID to copy from"),
    description: str = typer.Option("", "--description", help="Description"),
    data_root: Path = typer.Option(_default_data_root(), "--data-root"),
) -> None:
    """Create a new workspace."""
    manager = WorkspaceManager(data_root)
    try:
        meta = manager.create(name=name, owner=owner, template_id=template, description=description)
    except WorkspaceError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1)
    typer.echo(meta.model_dump_json(indent=2))


@workspace_app.command(name="list")
def workspace_list(
    all_ws: bool = typer.Option(False, "--all", help="Include archived workspaces"),
    data_root: Path = typer.Option(_default_data_root(), "--data-root"),
) -> None:
    """List workspaces."""
    manager = WorkspaceManager(data_root)
    for ws in manager.list_workspaces(include_archived=all_ws):
        typer.echo(f"{ws.workspace_id}  {ws.name}  owner={ws.owner}  status={ws.status}")


@workspace_app.command(name="update")
def workspace_update(
    workspace_id: str = typer.Argument(..., help="Workspace ID to update"),
    name: str | None = typer.Option(None, "--name", help="New workspace name"),
    description: str | None = typer.Option(None, "--description", help="New description"),
    status: str | None = typer.Option(None, "--status", help="New status (active|archived)"),
    data_root: Path = typer.Option(_default_data_root(), "--data-root"),
) -> None:
    """Update workspace metadata."""
    manager = WorkspaceManager(data_root)
    fields = {}
    if name is not None:
        fields["name"] = name
    if description is not None:
        fields["description"] = description
    if status is not None:
        fields["status"] = status
    if not fields:
        typer.echo("Error: no fields to update", err=True)
        raise typer.Exit(1)
    try:
        meta = manager.update(workspace_id, **fields)
    except WorkspaceError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1)
    if meta is None:
        typer.echo(f"Error: workspace not found: {workspace_id}", err=True)
        raise typer.Exit(1)
    typer.echo(meta.model_dump_json(indent=2))


@workspace_app.command(name="delete")
def workspace_delete(
    workspace_id: str = typer.Argument(..., help="Workspace ID to delete"),
    data_root: Path = typer.Option(_default_data_root(), "--data-root"),
    force: bool = typer.Option(False, "--force", help="Skip confirmation"),
) -> None:
    """Delete a workspace (irreversible)."""
    from micro_eval.server.queue import QueueDB
    db_path = data_root / "queue.db"
    if db_path.exists():
        db = QueueDB(db_path)
        if db.has_pending_jobs(workspace_id):
            typer.echo("Error: workspace has pending/running jobs. Cancel them first.", err=True)
            db.close()
            raise typer.Exit(1)
        db.close()

    manager = WorkspaceManager(data_root)
    meta = manager.get(workspace_id)
    if meta is None:
        typer.echo(f"Error: workspace not found: {workspace_id}", err=True)
        raise typer.Exit(1)

    if not force:
        confirm = typer.confirm(f"Delete workspace '{meta.name}' ({workspace_id})? This cannot be undone.")
        if not confirm:
            raise typer.Abort()

    try:
        manager.delete(workspace_id)
    except WorkspaceError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1)
    typer.echo(f"Deleted workspace {workspace_id}")


@workspace_app.command(name="quick-compare")
def workspace_quick_compare(
    owner: str = typer.Option(..., "--owner", help="Member on whose behalf the workspace is created"),
    data_root: Path = typer.Option(_default_data_root(), "--data-root"),
) -> None:
    """Create a quick-compare workspace from a JSON request on stdin and enqueue it.

    Reads ``{"a": <subject id|null>, "b": <subject id|null>, "prompt": str,
    "repetitions"?: 1|3}`` from stdin (the only channel user content travels),
    creates the workspace, writes its task and eval.yaml, and enqueues the
    run through the standard admission path. Error contract (consumed by
    ui/src/lib/quick-compare-api.ts): one JSON object on stderr with
    ``{"error", "kind"}``, exit code 1. Only ``--owner``/`--data-root``
    exist: the agent argv, subject roots, and harness are never overridable
    from the command line.
    """
    import sys

    from micro_eval.server.quick_compare import QuickCompareError, create_quick_compare

    try:
        payload = json.loads(sys.stdin.read())
    except ValueError:
        typer.echo(
            json.dumps({"error": "stdin must contain a single JSON object", "kind": "validation"}),
            err=True,
        )
        raise typer.Exit(1)
    if not isinstance(payload, dict):
        typer.echo(
            json.dumps({"error": "stdin JSON must be an object", "kind": "validation"}),
            err=True,
        )
        raise typer.Exit(1)
    try:
        result = create_quick_compare(data_root, owner, payload)
    except QuickCompareError as exc:
        refusal = {"error": exc.message, "kind": exc.kind}
        if exc.detail:
            # Already sanitized by the generator (_safe_detail): the bridge
            # surfaces it as the 502 detail instead of a bare exit code
            # (review finding 4).
            refusal["detail"] = exc.detail
        if exc.workspace_id is not None:
            refusal["workspace_id"] = exc.workspace_id
        typer.echo(json.dumps(refusal), err=True)
        raise typer.Exit(1)
    except Exception as exc:  # noqa: BLE001 - last-resort guard, keeps stderr JSON-only
        typer.echo(
            json.dumps({"error": f"internal error ({type(exc).__name__})", "kind": "internal"}),
            err=True,
        )
        raise typer.Exit(1)
    typer.echo(json.dumps(result))


@workspace_app.command(name="quick-compare-limits")
def workspace_quick_compare_limits(
    data_root: Path = typer.Option(_default_data_root(), "--data-root"),
) -> None:
    """Print the server's quick-compare tool tier cap as one JSON object (read-only).

    Consumed by ui/src/lib/quick-compare-api.ts. The output carries only the
    cap and one boolean saying whether this host has a usable OS sandbox (so
    the form can warn before a ``shell`` submit); no other server.json content,
    host path or command output is exposed. A missing or invalid setting
    reports ``edit``.
    """
    from micro_eval.engine.providers.os_policy import local_os_policy_sandbox
    from micro_eval.server.quick_compare_limits import read_quick_compare_max_tools

    typer.echo(json.dumps({
        "schema_version": "1.0",
        "max_tools": read_quick_compare_max_tools(data_root.expanduser()),
        "sandbox_available": local_os_policy_sandbox() is not None,
    }))


@workspace_app.command(name="enqueue")
def workspace_enqueue(
    workspace_id: str = typer.Argument(..., help="Workspace ID to run"),
    owner: str = typer.Option("", "--owner", help="Member enqueueing the run (required unless --dry-run)"),
    expected_plan_digest: str | None = typer.Option(
        None,
        "--expected-plan-digest",
        help="Refuse unless the freshly built plan has this replay digest (from the preview).",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Only build the plan and print it with its admission digest (preview)."
    ),
    data_root: Path = typer.Option(_default_data_root(), "--data-root"),
) -> None:
    """Build the workspace plan and enqueue it atomically (Team Server)."""
    from micro_eval.server.enqueue import EnqueueRefused, enqueue_workspace_run, preview_workspace_run

    if not dry_run and not owner:
        typer.echo(json.dumps({"error": "owner_required"}), err=True)
        raise typer.Exit(1)
    manager = WorkspaceManager(data_root)
    try:
        if dry_run:
            result = preview_workspace_run(manager, workspace_id)
        else:
            result = enqueue_workspace_run(
                manager, workspace_id, owner, expected_plan_digest=expected_plan_digest
            )
    except EnqueueRefused as exc:
        typer.echo(json.dumps(exc.payload), err=True)
        raise typer.Exit(exc.exit_code)
    typer.echo(json.dumps(result))
