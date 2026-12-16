"""Run command - executes evaluation runs."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape as rich_markup_escape
from rich.table import Table

from micro_eval.engine.adapter import Redactor
from micro_eval.config.loader import ConfigError, config_error_hint, load_config, load_task_paths
from micro_eval.config.planner import NO_COST_SOURCE_WARNING, build_run_plan, plan_summary
from micro_eval.engine.kernel import ExecutionKernel
from micro_eval.engine.subjects import build_subject_roots
from micro_eval.models.run import CellStatus

console = Console()


def run_command(
    config: Path | None = typer.Option(None, "--config", "-c", help="Path to eval.yaml"),
    parallel: bool | None = typer.Option(None, "--parallel/--no-parallel", help="Legacy parallel flag"),
    max_concurrency: int | None = typer.Option(None, "--max-concurrency", min=1, help="Maximum concurrent cells"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print RunPlan without launching agents"),
    output_format: str = typer.Option("text", "--format", help="text or json"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
    subject_root: list[str] | None = typer.Option(
        None, "--subject-root",
        help="Subject root as ALIAS=PATH (repeatable). When given, replaces the default user-level roots.",
    ),
) -> None:
    """Execute a canonical evaluation run."""
    config_path = _resolve_config_path(config)
    try:
        project = load_config(config_path)
        tasks = load_task_paths(config_path, project)
    except ConfigError as exc:
        _error("Config error", str(exc), output_format)
        raise typer.Exit(1)

    if not tasks:
        _error("Tasks error", "No tasks found", output_format)
        raise typer.Exit(1)

    # Lazy roots (review finding 7): with no --subject-root flag the defaults
    # are computed by the planner/kernel — and only when some column actually
    # declares a subject — so a no-subject run never touches the operator's
    # home directory.
    try:
        roots = build_subject_roots(config_path.parent, subject_root) if subject_root else None
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    concurrency = max_concurrency
    if concurrency is None and parallel is not None:
        concurrency = project.guardrails.max_concurrency if parallel else 1
    try:
        plan = build_run_plan(
            project, tasks, max_concurrency=concurrency, project_root=config_path.parent,
            subject_roots=roots,
        )
    except (ValueError, ConfigError) as exc:
        hint = config_error_hint(exc) if isinstance(exc, ConfigError) else ""
        _error("Plan error", f"{exc} {hint}".strip() if hint else str(exc), output_format)
        raise typer.Exit(1)

    if dry_run:
        if output_format == "json":
            typer.echo(plan.model_dump_json(indent=2))
        else:
            console.print_json(data=plan_summary(plan))
        return

    if output_format != "json":
        console.print(f"[bold]Running evaluation:[/bold] {plan.project_name}")
        console.print(f"  Run: {plan.run_id}")
        console.print(f"  Cells: {len(plan.cells)} | Max concurrency: {plan.guardrails.max_concurrency}")
        if plan.same_start_snapshot and NO_COST_SOURCE_WARNING in plan.same_start_snapshot.caveats:
            console.print(f"[yellow]Budget warning:[/yellow] {NO_COST_SOURCE_WARNING}")
        if verbose and plan.migration_warnings:
            for warning in plan.migration_warnings:
                console.print(f"[yellow]Migration warning:[/yellow] {warning}")

    kernel = ExecutionKernel(project_root=config_path.parent, subject_roots=roots)
    record = asyncio.run(kernel.run(plan))

    if output_format == "json":
        typer.echo(record.model_dump_json(indent=2))
        return

    console.print(f"\n[green]Results saved:[/green] {config_path.parent / record.output_dir / record.id / 'run.json'}")
    table = Table(title="Results Summary")
    table.add_column("Task")
    table.add_column("Configuration")
    table.add_column("Status")
    table.add_column("Score")
    table.add_column("Latency")
    for result in record.results:
        status_color = {
            CellStatus.passed: "green",
            CellStatus.failed: "red",
            CellStatus.error: "red",
            CellStatus.timeout: "yellow",
        }.get(result.status, "white")
        table.add_row(
            result.task_id,
            result.configuration_id,
            f"[{status_color}]{result.status.value}[/{status_color}]",
            f"{result.score:.2f}" if result.score is not None else "-",
            f"{result.latency_s:.2f}s",
        )
    console.print(table)
    if record.stop_reason is not None:
        not_executed = len(record.cells) - len(record.results)
        console.print(
            f"[yellow]Stopped:[/yellow] {record.stop_reason.value} "
            f"({not_executed}/{len(record.cells)} cells not executed)"
        )
    if record.decision:
        console.print(f"Decision: [bold]{record.decision.verdict.value}[/bold] ({record.decision.confidence})")


def _error(kind: str, message: str, output_format: str) -> None:
    # Config errors can echo user-authored text; mask declared secret values.
    message = Redactor.from_env().redact(message)
    if output_format == "json":
        typer.echo(json.dumps({"error": {"type": kind, "message": message}}, indent=2), err=True)
    else:
        # Escape the message: snapshot errors carry "[task=...]" context that
        # rich would otherwise swallow as a style tag.
        console.print(f"[red]{kind}:[/red] {rich_markup_escape(message)}")


def _resolve_config_path(config: Path | None) -> Path:
    if config is not None:
        return config
    env_path = os.environ.get("MICRO_EVAL_CONFIG")
    if env_path:
        return Path(env_path)
    return Path("eval.yaml")
