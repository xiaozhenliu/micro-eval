"""Validate local micro-eval configuration without running agents."""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape as rich_markup_escape
from rich.table import Table

from micro_eval.engine.adapter import Redactor
from micro_eval.config.loader import ConfigError, config_error_hint, load_config, load_task_paths
from micro_eval.config.planner import build_run_plan, describe_columns, plan_summary, plan_warnings
from micro_eval.engine.subjects import (
    USER_ROOT_DEFAULTS, build_subject_roots, default_subject_roots, subject_root_available,
)

console = Console()


def validate_command(
    config: Path | None = typer.Option(None, "--config", "-c", help="Path to eval.yaml"),
    output_format: str = typer.Option("text", "--format", help="text or json"),
    subject_root: list[str] | None = typer.Option(
        None, "--subject-root",
        help="Subject root as ALIAS=PATH (repeatable). When given, replaces the default user-level roots.",
    ),
) -> None:
    """Validate eval.yaml, task files, and matrix expansion."""
    config_path = _resolve_config_path(config)
    # Lazy roots (review finding 7): without --subject-root the defaults are
    # computed below only when a column actually declares a subject; a
    # no-subject validate never touches the operator's home directory.
    try:
        roots = build_subject_roots(config_path.parent, subject_root) if subject_root else None
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    try:
        project = load_config(config_path)
        tasks = load_task_paths(config_path, project)
        plan = build_run_plan(project, tasks, project_root=config_path.parent, subject_roots=roots)
    except ConfigError as exc:
        # A structured reason carries its own fixed hint; it replaces the
        # generic checklist hint in both text and JSON so the two stay
        # consistent (GRO-972 review round 1).
        _emit_error("config", str(exc), output_format, specific_hint=config_error_hint(exc) or None)
        raise typer.Exit(1)
    except ValueError as exc:
        _emit_error("validation", str(exc), output_format)
        raise typer.Exit(1)

    # Alias + availability only: never a host path (local terminal output is
    # allowed to carry paths, JSON diagnostics stay path-free). Without a
    # flag and without any declared subject the effective root set is empty:
    # nothing is selectable because nothing can be selected.
    if roots is not None:
        effective_roots = roots
        show_missing = False
    elif any(configuration.subject is not None for configuration in project.configurations):
        effective_roots = default_subject_roots(config_path.parent)
        show_missing = True
    else:
        effective_roots = []
        show_missing = False
    root_status = [
        {"alias": root.alias, "available": subject_root_available(root)}
        for root in effective_roots
    ]
    missing_defaults = (
        []
        if not show_missing
        else [
            alias for alias, _relative in USER_ROOT_DEFAULTS
            if alias not in {root.alias for root in effective_roots}
        ]
    )
    diagnostics = {
        "config_path": str(config_path),
        "project_name": project.project_name,
        "tasks": [task.id for task in tasks],
        "configurations": [configuration.id for configuration in project.configurations],
        "warnings": plan_warnings(project, plan),
        "subjects": (
            plan.same_start_snapshot.model_dump(mode="json")["subjects"]
            if plan.same_start_snapshot is not None else {}
        ),
        "subject_roots": root_status,
        # Component fields per column; ``argv`` is the redacted argv the
        # harness derived (null for argv-style / custom columns, whose argv
        # is the authored agent.command).
        "columns": describe_columns(project.configurations, plan.derived_argv),
        "plan": plan_summary(plan),
    }
    if output_format == "json":
        typer.echo(json.dumps(diagnostics, indent=2))
        return

    console.print(f"[green]Config OK:[/green] {config_path}")
    table = Table(title="micro-eval validate")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("Project", project.project_name)
    table.add_row("Tasks", ", ".join(task.id for task in tasks) or "none")
    table.add_row("Configurations", ", ".join(configuration.id for configuration in project.configurations))
    subjects = diagnostics["subjects"]
    table.add_row("Subjects", ", ".join(
        f"{config_id}={evidence['root_alias']}:{evidence['relative_path']}"
        for config_id, evidence in subjects.items() if evidence is not None
    ) or "none")
    roots_line = ", ".join(root["alias"] for root in root_status)
    if missing_defaults:
        roots_line += f" ({', '.join(f'{alias} missing' for alias in missing_defaults)})"
    table.add_row("Subject roots", roots_line)
    for column in diagnostics["columns"]:
        if column["argv"] is not None:
            table.add_row(
                f"Argv: {rich_markup_escape(column['id'])}",
                rich_markup_escape(" ".join(shlex.quote(part) for part in column["argv"])),
            )
    table.add_row("Cells", str(len(plan.cells)))
    table.add_row("Replay digest", plan.replay_canonical.digest if plan.replay_canonical else "missing")
    console.print(table)
    for warning in diagnostics["warnings"]:
        console.print(f"[yellow]Warning:[/yellow] {rich_markup_escape(warning)}")


def _resolve_config_path(config: Path | None) -> Path:
    if config is not None:
        return config
    env_path = os.environ.get("MICRO_EVAL_CONFIG")
    if env_path:
        return Path(env_path)
    return Path("eval.yaml")


def _emit_error(
    kind: str,
    message: str,
    output_format: str,
    specific_hint: str | None = None,
) -> None:
    generic_hint = "Check eval.yaml configurations[], tasks paths, argv command lists, and workspace paths."
    # Config errors can echo user-authored text (for example a param name);
    # a declared secret value must never reach the terminal or JSON stderr.
    message = Redactor.from_env().redact(message)
    hint = specific_hint if specific_hint else generic_hint
    payload = {"error": {"type": kind, "message": message, "hint": hint}}
    if output_format == "json":
        typer.echo(json.dumps(payload, indent=2), err=True)
    else:
        # Escape the message: snapshot errors carry "[task=...]" context that
        # rich would otherwise swallow as a style tag.
        console.print(f"[red]{kind} error:[/red] {rich_markup_escape(message)}")
        console.print(f"Hint: {hint}")
