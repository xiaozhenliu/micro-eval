"""Tool-permission sidecar and cap enforcement for quick compare (GRO-1238).

A quick compare that enables ``web`` or ``shell`` leaves ``quick-compare.json``
in its workspace: the tiers, the confirmations the member gave, the cap and
sandbox availability at submit time, and the SHA-256 of the generated
``eval.yaml`` and task file. Enqueue and the worker read it back to (a)
re-check the columns' tiers against the *current* server cap and (b) attach
the confirmations to the run's ``server_context`` so the cell evidence can
cite them. Nothing in the file is free text.

The sidecar only speaks for the workspace exactly as generated. Once a member
edits ``eval.yaml`` or the task ("Edit as full project", plan D6) the hashes
no longer match and the workspace is an ordinary project: the cap and the
recorded confirmations no longer apply to it and no confirmation is claimed
in its evidence. Ordinary projects can already run any agent command on the
server by design; the cap gates the quick-compare form, not that capability.

An edit/edit quick compare writes no sidecar, so its workspace stays
byte-identical to what it was before tiers existed.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import uuid
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from micro_eval.engine.claude_tool_tiers import tier_from_argv, tier_rank
from micro_eval.models.run import RunPlan, ToolPermissionsProvenance
from micro_eval.server.quick_compare_limits import read_quick_compare_max_tools

SIDECAR_NAME = "quick-compare.json"
_SIDECAR_MAX_BYTES = 4096


class QuickCompareSidecar(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = "1.0"
    tiers: dict[str, str]
    provenance: ToolPermissionsProvenance
    eval_sha256: str
    task_sha256: str


GENERATED_FILES = ("eval.yaml", "tasks/prompt.yaml")


_GENERATED_MAX_BYTES = 1024 * 1024


def _digest_regular_file(path: Path) -> str | None:
    """SHA-256 of a regular file; never blocks on FIFOs, never follows links."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _GENERATED_MAX_BYTES:
            return None
        data = os.read(fd, _GENERATED_MAX_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    return hashlib.sha256(data).hexdigest() if len(data) <= _GENERATED_MAX_BYTES else None


def generated_digests(workspace_dir: Path) -> tuple[str, str] | None:
    """SHA-256 of the generated eval.yaml and task file, or ``None`` if unreadable."""
    digests = [_digest_regular_file(workspace_dir / name) for name in GENERATED_FILES]
    if digests[0] is None or digests[1] is None:
        return None
    return digests[0], digests[1]


def write_sidecar(workspace_dir: Path, sidecar: QuickCompareSidecar) -> None:
    """Atomically create the sidecar in a workspace the caller just created."""
    target = workspace_dir / SIDECAR_NAME
    temporary = workspace_dir / f".{SIDECAR_NAME}.{uuid.uuid4().hex}.tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(sidecar.model_dump(mode="json"), indent=2) + "\n")
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def read_sidecar(workspace_dir: Path) -> QuickCompareSidecar | None:
    """Sidecar that still describes the workspace as generated, else ``None``.

    ``None`` covers: no sidecar, an invalid file, and a workspace whose
    generated files were edited since (it is an ordinary project then).
    """
    sidecar = _read_sidecar_file(workspace_dir)
    if sidecar is None:
        return None
    if generated_digests(workspace_dir) != (sidecar.eval_sha256, sidecar.task_sha256):
        return None
    return sidecar


def _read_sidecar_file(workspace_dir: Path) -> QuickCompareSidecar | None:
    try:
        fd = os.open(workspace_dir / SIDECAR_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _SIDECAR_MAX_BYTES:
            return None
        raw = os.read(fd, _SIDECAR_MAX_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    try:
        return QuickCompareSidecar.model_validate_json(raw)
    except (ValidationError, ValueError):
        return None


def plan_tiers(plan: RunPlan) -> dict[str, str]:
    """Recognised tier per configuration id, derived from the argv."""
    tiers: dict[str, str] = {}
    for cell in plan.cells:
        tier = tier_from_argv(cell.configuration.agent.command)
        if tier is not None:
            tiers[cell.configuration.id] = tier
    return tiers


def cap_violation(plan: RunPlan, data_root: Path | str) -> str | None:
    """Message when an admitted quick-compare plan asks for more than the cap.

    Only plans that carry ``tool_permissions`` (stamped at enqueue from a
    verified, unmodified quick-compare workspace) are checked. The argv in the
    plan is authoritative and the cap is read from server.json now, so lowering
    it after admission also stops a queued job. The frozen plan is the only
    input: later edits to the workspace files change nothing here.
    """
    if plan.tool_permissions is None:
        return None
    cap = read_quick_compare_max_tools(data_root)
    over = sorted(
        configuration_id
        for configuration_id, tier in plan_tiers(plan).items()
        if tier_rank(tier) > tier_rank(cap)
    )
    if not over:
        return None
    return (
        f"quick compare tool tier exceeds the server limit ({cap}); "
        "restart the server with a higher --quick-compare-max-tools or lower the tier"
    )
