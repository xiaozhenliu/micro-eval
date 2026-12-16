"""Canonical task and expectation models."""

from __future__ import annotations

import re
from enum import Enum
from typing import Any

from pydantic import ConfigDict, BaseModel, Field, field_validator, model_validator

from micro_eval.models.file_scope import InvalidGlobError, compile_glob, compile_globs

SCHEMA_VERSION = "1.0"
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")


class WorkspaceType(str, Enum):
    """Workspace setup strategy for a task."""

    blank = "blank"
    git_repo = "git_repo"
    files = "files"


class IsolationLevel(str, Enum):
    """Workspace isolation level (spec §3.4.5)."""

    logical = "logical"
    os_policy = "os_policy"
    container = "container"
    vm = "vm"


class TrustLevel(str, Enum):
    """Agent trust boundary (spec §3.4.3)."""

    trusted = "trusted"
    semi_trusted = "semi_trusted"
    untrusted = "untrusted"
    adversarial = "adversarial"


class NetworkPolicy(str, Enum):
    """Network access policy for sandboxed execution."""

    full = "full"
    allowlist = "allowlist"
    none = "none"


class FixtureSource(BaseModel):
    """A single fixture source with optional digest for reproducibility."""

    path: str
    digest: str | None = None


class ToolchainSpec(BaseModel):
    """Declared toolchain for fingerprinting (comparability dimension)."""

    runtime: str | None = None
    lockfile: str | None = None


class WorkspaceSpec(BaseModel):
    """Task workspace requirements."""

    schema_version: str = SCHEMA_VERSION
    type: WorkspaceType = WorkspaceType.blank
    path: str | None = None
    ref: str | None = None
    files: list[str] = Field(default_factory=list)
    setup: list[list[str]] = Field(default_factory=list)
    isolation_level: IsolationLevel = IsolationLevel.logical
    trust_level: TrustLevel = TrustLevel.trusted
    network_policy: NetworkPolicy | None = None
    fixtures: list[FixtureSource] = Field(default_factory=list)
    toolchain: ToolchainSpec | None = None


FILE_SCOPE_EXPECTATION_TYPES = frozenset({"file_scope", "file_changed", "change_limit"})
FILE_CHANGE_KINDS = ("any", "added", "modified", "deleted")


class ExpectationSpec(BaseModel):
    """Deterministic validation expectation.

    Unknown ``type`` values are accepted, so fields belonging to such an
    expectation (e.g. ``pattern``) are kept rather than dropped: the config
    editor round-trips tasks through this model (round-14 review).
    """

    model_config = ConfigDict(extra="allow")

    schema_version: str = SCHEMA_VERSION
    type: str
    value: str | int | None = None
    path: str | None = None
    target: str | None = None
    stream: str = "output"
    command: list[str] | None = None
    argv: list[str] | None = None
    cwd: str | None = None
    timeout_s: float = 30.0

    @model_validator(mode="after")
    def validate_expectation(self) -> "ExpectationSpec":
        if self.target and self.stream == "output":
            self.stream = self.target
        if self.path and self.value is None:
            self.value = self.path
        if self.argv and not self.command:
            self.command = self.argv
        if self.type == "command":
            if not self.command:
                raise ValueError("command expectation requires argv command")
            if any(not isinstance(part, str) or not part for part in self.command):
                raise ValueError("command expectation argv entries must be non-empty strings")
        if self.type in FILE_SCOPE_EXPECTATION_TYPES:
            self._validate_file_scope_expectation()
        return self

    def _validate_file_scope_expectation(self) -> None:
        """Load-time checks for file_scope / file_changed / change_limit.

        Fields are read from ``extra`` (no typed fields), so the JSON schema
        is unchanged. Patterns are only compiled for validation; nothing here
        touches the filesystem.
        """
        extra = self.model_extra or {}
        kind = self.type
        try:
            if kind == "file_scope":
                total = 0
                for key in ("allowed_files", "readonly_files"):
                    if key not in extra:
                        continue
                    raw = extra[key]
                    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
                        raise ValueError(f"file_scope {key} must be a list of glob strings")
                    try:
                        compile_globs(raw)
                    except InvalidGlobError as exc:
                        raise ValueError(f"file_scope {key} {exc}") from None
                    total += len(raw)
                if total == 0:
                    raise ValueError(
                        "file_scope requires a non-empty allowed_files or readonly_files list"
                    )
            elif kind == "file_changed":
                if not isinstance(self.value, str):
                    raise ValueError("file_changed requires a path glob string")
                compile_glob(self.value)
                change = extra.get("change", "any")
                if not isinstance(change, str) or change not in FILE_CHANGE_KINDS:
                    raise ValueError(
                        "file_changed change must be one of: " + ", ".join(FILE_CHANGE_KINDS)
                    )
            elif kind == "change_limit":
                max_files = extra.get("max_files")
                if isinstance(max_files, bool) or not isinstance(max_files, int):
                    raise ValueError("change_limit requires an integer max_files")
                if max_files < 0:
                    raise ValueError("change_limit max_files must be >= 0")
        except InvalidGlobError as exc:
            raise ValueError(f"{kind} path {exc}") from None


class RubricSpec(BaseModel):
    """Human-readable rubric plus optional dimensions."""

    schema_version: str = SCHEMA_VERSION
    text: str = ""
    dimensions: list[str | dict[str, Any]] = Field(default_factory=list)


class TaskSpec(BaseModel):
    """A repeatable evaluation task."""

    schema_version: str = SCHEMA_VERSION
    id: str
    name: str
    description: str = ""
    input_payload: str
    expected_output: str | None = None
    rubric: str | RubricSpec | None = None
    expectations: list[ExpectationSpec] = Field(default_factory=list)
    workspace: WorkspaceSpec = Field(default_factory=WorkspaceSpec)
    business_impact_tier: int = 3
    tags: list[str] = Field(default_factory=list)
    revision_id: str = ""
    # Conversational evaluation fields (optional, backward compatible)
    scenario: str | None = None
    expected_outcome: str | None = None
    user_description: str | None = None

    @field_validator("id")
    @classmethod
    def id_must_not_be_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("task id is required")
        if not SAFE_ID_RE.fullmatch(value):
            raise ValueError("task id must be path-safe: A-Z a-z 0-9 _ . : - only")
        return value
