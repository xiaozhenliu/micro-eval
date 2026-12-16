"""`micro-eval harness` command group: read-only harness catalog (GRO-1285).

The catalog is a code constant, so the command needs no project and spawns no
process. The payload carries only catalog ids, display names, parameter
tables, supported subject kinds, model suggestions and capability flags: no
secret, environment value or host path.
"""

from __future__ import annotations

import json

import typer
from rich.console import Console
from rich.table import Table

from micro_eval.harness.schema import build_catalog

harness_app = typer.Typer(name="harness", help="Inspect the harness catalog (read-only).")


def catalog_payload() -> dict[str, object]:
    """The JSON document ``harness list --format json`` prints."""
    return build_catalog().model_dump(mode="json")


@harness_app.command(name="list")
def harness_list(
    output_format: str = typer.Option("text", "--format", help="text or json"),
) -> None:
    """List the harnesses a column can declare."""
    if output_format not in ("text", "json"):
        raise typer.BadParameter("--format must be text or json")
    payload = catalog_payload()
    if output_format == "json":
        typer.echo(json.dumps(payload, indent=2))
        return
    harnesses = payload["harnesses"]
    table = Table(title="micro-eval harnesses")
    for column in ("Id", "Name", "Params", "Subject kinds"):
        table.add_column(column)
    for entry in harnesses:
        params = ", ".join(f"{p['name']}={p['default']}" for p in entry["params"]) or "-"
        table.add_row(entry["id"], entry["display_name"], params, ", ".join(entry["supported_subject_kinds"]))
    Console().print(table)
