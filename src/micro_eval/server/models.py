"""Pydantic models for server-mode entities."""

from __future__ import annotations

import secrets
import socket
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

# Quick-compare tool permission tiers, lowest to highest (architecture Part I
# section 7). The server cap is one of these; ``edit`` is the default.
QUICK_COMPARE_TIERS: tuple[str, ...] = ("edit", "web", "shell")
DEFAULT_QUICK_COMPARE_MAX_TOOLS = "edit"
QuickCompareTier = Literal["edit", "web", "shell"]


def coerce_quick_compare_max_tools(value: object) -> QuickCompareTier:
    """Return a valid tier, or ``edit`` for anything else (never widens)."""
    if isinstance(value, str) and value in QUICK_COMPARE_TIERS:
        return value  # type: ignore[return-value]
    return "edit"


def _compact_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def new_workspace_id() -> str:
    return f"ws-{_compact_utc()}-{secrets.token_hex(4)}"


def new_job_id() -> str:
    return f"job-{_compact_utc()}-{secrets.token_hex(4)}"


def host_with_port(host: str, port: int) -> str:
    """Format a Host header value, including brackets for IPv6 literals."""
    host = host.strip()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{host}:{port}"


def default_allowed_hosts(bind_host: str, bind_port: int) -> list[str]:
    """Names written to a newly generated server.json on this machine."""
    names = (socket.gethostname(), socket.getfqdn(), bind_host)
    return list(dict.fromkeys(host_with_port(name, bind_port) for name in names if name.strip()))


class WorkspaceMeta(BaseModel):
    schema_version: str = "1.0"
    workspace_id: str
    name: str
    owner: str
    template_id: str | None = None
    template_version: str | None = None
    created_at: str
    last_run_at: str | None = None
    run_count: int = 0
    description: str = ""
    git_pin: dict | None = None
    status: str = "active"  # active | archived


class TemplateMeta(BaseModel):
    schema_version: str = "1.0"
    template_id: str
    name: str
    description: str = ""
    version: str = "1.0.0"
    created_at: str
    updated_at: str
    author: str = "admin"
    tags: list[str] = Field(default_factory=list)
    includes: dict = Field(default_factory=dict)


class SubjectRootSetting(BaseModel):
    """One server-registered subject root (server.json only; never evidence).

    ``path`` is the absolute real path resolved at serve launch, and
    ``identity`` pins its ``(st_dev, st_ino)`` at the same moment (plan §3.1):
    a later symlink repoint cannot redirect it, and a plain directory
    replaced at the same path is reported as unavailable instead of silently
    serving different content. ``None`` when the directory did not exist at
    launch (the root becomes available once created). server.json is
    server-internal state and may carry absolute host paths (spec §3.2.2).
    """

    model_config = {"extra": "forbid"}

    alias: str
    path: str
    identity: tuple[int, int] | None = None


class SubjectRootsSetting(BaseModel):
    """Subject roots persisted by ``serve``; rewritten on every start (R9)."""

    model_config = {"extra": "forbid"}

    mode: Literal["default", "explicit"]
    roots: list[SubjectRootSetting] = Field(default_factory=list)


class ServerConfig(BaseModel):
    schema_version: str = "1.0"
    server_name: str = "team-eval-server"
    bind_host: str = "0.0.0.0"
    bind_port: int = 3000
    data_root: str = "~/.micro-eval-server"
    max_queue_size: int = 100
    run_timeout_seconds: int = 3600
    worker_poll_interval_seconds: float = 2.0
    allowed_hosts: list[str] = Field(default_factory=list)
    # None = never written by this version (or a standalone worker): readers
    # fall back to the default user-level roots of the running process user.
    subject_roots: SubjectRootsSetting | None = None
    # Highest tool tier a quick compare may request. Missing or invalid values
    # fall back to ``edit`` so a damaged server.json can never widen it.
    quick_compare_max_tools: QuickCompareTier = "edit"

    @field_validator("quick_compare_max_tools", mode="before")
    @classmethod
    def _tolerate_invalid_quick_compare_max_tools(cls, value: object) -> QuickCompareTier:
        return coerce_quick_compare_max_tools(value)

    @model_validator(mode="after")
    def populate_default_allowed_hosts(self) -> ServerConfig:
        # An explicit [] in an existing server.json must remain admin-controlled.
        if "allowed_hosts" not in self.model_fields_set:
            self.allowed_hosts = default_allowed_hosts(self.bind_host, self.bind_port)
        return self


class JobProgress(BaseModel):
    """Cell counts and latest completed cell written by the worker."""

    completed_cells: int = Field(ge=0)
    total_cells: int = Field(ge=0)
    current_task: str | None = None
    current_config: str | None = None


class JobDTO(BaseModel):
    """Public queue job fields shared by job lookup and queue dashboard."""

    job_id: str
    workspace_id: str
    owner: str
    status: Literal["queued", "running", "done", "failed", "cancelled"]
    enqueued_at: str
    started_at: str | None = None
    finished_at: str | None = None
    run_id: str | None = None
    error: str | None = None
    progress: JobProgress | None = None
    cancel_requested_at: str | None = None
    cancelled_by: str | None = None
    position: int | None = Field(default=None, ge=1)
