"""Column-level ``mount`` rules of a ``harness: custom`` column (GRO-1296).

Spec: architecture.md Part II section 3.2.4 "custom 的 ``mount`` 规则".

A custom column runs the user's own program, so the user declares where that
program reads each kind of subject from:

* ``skill``: ``target_dir`` - the skill directory is copied to
  ``<cell>/<target_dir>/<name>/``;
* ``instructions``: ``target_file`` - the instruction file is written to
  ``<cell>/<target_file>`` (an existing regular file is replaced);
* ``prompt``: no path - the staged prompt file reaches the program through the
  ``{subject_file}`` argv element.

Only the shape lives here. The path rule is the literal part of the boundary
check (relative POSIX path of portable filename characters, no ``..``, no protected name in any letter case); the engine repeats
it with the same primitives the built-in harnesses use when it writes
(``remote_files.safe_relative``, ``O_NOFOLLOW`` directory chain).
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, field_validator, model_validator

from micro_eval.harness.catalog import SUBJECT_FILE_PLACEHOLDER
from micro_eval.models.column_environment import reject_unknown_keys

MOUNT_KINDS = ("skill", "instructions", "prompt")
# Mirrors ``remote_files.CONTROL_NAMES`` (a unit test compares them): names the
# engine owns, which a mount may never target or pass through.
MOUNT_PROTECTED_NAMES = frozenset({".git", ".micro-eval", ".scratch", ".codex", ".agents"})
MOUNT_PATH_MAX_CHARS = 512
_SEGMENT_RE = re.compile(r"[A-Za-z0-9._-]+")


def validate_mount_path(value: Any, field: str) -> str:
    """Literal validation of a mount target; the value is never echoed.

    Every segment is limited to the POSIX portable filename characters, so
    the rule has no Unicode, drive-prefix or control-character corner cases
    and the length counts the same everywhere (the zod mirror agrees). The
    protected names are compared case-insensitively because the common
    developer file systems (APFS, NTFS) treat ``.GIT`` as ``.git``.
    """
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty relative POSIX path")
    if value.startswith("/") or value.startswith("~") or "\\" in value:
        raise ValueError(f"{field} must be a relative path (no leading '/', no '~', no backslash)")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"{field} must not contain empty, '.', or '..' segments")
    if any(_SEGMENT_RE.fullmatch(part) is None for part in parts):
        raise ValueError(f"{field} may only use the characters A-Z, a-z, 0-9, '.', '_' and '-' in each segment")
    if len(value) > MOUNT_PATH_MAX_CHARS:
        raise ValueError(f"{field} must be at most {MOUNT_PATH_MAX_CHARS} characters")
    if any(part.lower() in MOUNT_PROTECTED_NAMES for part in parts):
        raise ValueError(f"{field} must not use a protected directory name (.git, .micro-eval, .scratch, .codex, .agents)")
    return value


class SkillMountSpec(BaseModel):
    """``mount.skill``: the directory a skill subject is copied below."""

    target_dir: str

    @model_validator(mode="before")
    @classmethod
    def only_known_keys(cls, data: Any) -> Any:
        return reject_unknown_keys(data, ("target_dir",), "mount.skill")

    @field_validator("target_dir", mode="before")
    @classmethod
    def target_dir_is_safe(cls, value: Any) -> str:
        return validate_mount_path(value, "mount.skill.target_dir")


class InstructionsMountSpec(BaseModel):
    """``mount.instructions``: the file an instructions subject is written to."""

    target_file: str

    @model_validator(mode="before")
    @classmethod
    def only_known_keys(cls, data: Any) -> Any:
        return reject_unknown_keys(data, ("target_file",), "mount.instructions")

    @field_validator("target_file", mode="before")
    @classmethod
    def target_file_is_safe(cls, value: Any) -> str:
        return validate_mount_path(value, "mount.instructions.target_file")


class PromptMountSpec(BaseModel):
    """``mount.prompt``: no fields; the program reads ``{subject_file}`` from argv."""

    @model_validator(mode="before")
    @classmethod
    def only_known_keys(cls, data: Any) -> Any:
        return reject_unknown_keys(data, (), "mount.prompt")


class MountSpec(BaseModel):
    """Authored ``mount`` of a custom column; one optional rule per subject kind."""

    skill: SkillMountSpec | None = None
    instructions: InstructionsMountSpec | None = None
    prompt: PromptMountSpec | None = None

    @model_validator(mode="before")
    @classmethod
    def only_known_keys(cls, data: Any) -> Any:
        return reject_unknown_keys(data, MOUNT_KINDS, "mount")

    def is_empty(self) -> bool:
        return self.skill is None and self.instructions is None and self.prompt is None

    def has_rule(self, kind: str) -> bool:
        return getattr(self, kind, None) is not None

    def canonical(self) -> dict[str, Any]:
        """Set rules only, JSON-ready; digest and editor input."""
        return self.model_dump(mode="json", exclude_none=True)
