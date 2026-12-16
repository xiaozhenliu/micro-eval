"""Quick compare generation for the Team Server (GRO-1064).

Three browser inputs — side A subject, side B subject, one prompt — become a
standard workspace whose ``eval.yaml`` holds two columns (ids ``a``/``b``)
that are identical except for the mounted subject, plus one blank-workspace
task carrying the prompt; the result is enqueued through the existing
admission path (:func:`micro_eval.server.enqueue.enqueue_workspace_run`).

Security posture (plan §8):

- No shell interpolation anywhere. Each column is written in the component
  form (``harness: claude-code`` plus ``params``, GRO-1288); the argv is
  derived later by the harness catalog as a list. The params come from code
  constants only (the tier), so the browser cannot influence them (no CLI
  flag or env switch exists for it, tests monkeypatch the module).
- The prompt never enters an argv: browser JSON body → CLI stdin →
  ``tasks/prompt.yaml`` ``input_payload`` → agent stdin at run time.
- Subject ids are looked up through :func:`lookup_subject` against the
  roots persisted in ``server.json`` (R9/R23); ``project:`` ids are
  refused outright and free paths never reach the filesystem.
- Failure after workspace creation rolls the workspace back (except a
  ``queue_full`` refusal, which keeps the workspace for a later manual
  enqueue).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    StrictBool,
    ValidationError,
    field_validator,
    model_validator,
)

from micro_eval.config.editor import ConfigEditError, set_raw_config, set_task
from micro_eval.engine.claude_tool_tiers import BASE_ARGV, component_params_for_tier, tier_rank
from micro_eval.engine.providers.os_policy import local_os_policy_sandbox
from micro_eval.engine.subjects import (
    RESERVED_ROOT_ALIAS,
    SubjectEntry,
    SubjectError,
    SubjectLookupError,
    lookup_subject,
    resolve_subject,
)
from micro_eval.models.configuration import (
    ConfigurationSpec,
    SubjectKind,
    SubjectSpec,
)
from micro_eval.models.ids import compact_timestamp
from micro_eval.models.run import ToolPermissionsProvenance
from micro_eval.server.enqueue import EnqueueRefused, _safe_detail, enqueue_workspace_run
from micro_eval.server.models import QuickCompareTier
from micro_eval.server.quick_compare_limits import read_quick_compare_max_tools
from micro_eval.server.quick_compare_tools import (
    QuickCompareSidecar,
    generated_digests,
    write_sidecar,
)
from micro_eval.server.workspace import WorkspaceError, WorkspaceManager

logger = logging.getLogger(__name__)

# Request limits shared with the zod mirror (ui/src/lib/quick-compare.ts).
QUICK_PROMPT_MAX_BYTES = 64 * 1024
SUBJECT_ID_MAX_LEN = 1100
# Display name cap for a column (SubjectEntry.name may hold up to 256 chars).
DISPLAY_NAME_LIMIT = 80

# Task shape: one prompt-only task, blank workspace, no expectations.
TASK_ID = "prompt"
TASK_NAME = "Quick compare prompt"
TASK_RELATIVE_PATH = "tasks/prompt.yaml"
QUICK_TAG = "quick-compare"

# R12: with one repetition a single vote already yields improved/regressed
# and "same" is inconclusive; the default required_evaluators is untouched.
DECISION_THRESHOLD = 0.5

# Legacy hand-assembled Claude Code argv of quick-compare projects generated
# before the component form (GRO-1288). The generator no longer writes it; it
# stays only so existing projects and tests have one name for the argv that
# ``tier_from_argv`` still recognises (``edit`` tier of the legacy form).
QUICK_COMPARE_ARGV: tuple[str, ...] = BASE_ARGV
# Component form of a generated column: ``harness: claude-code`` with the tier
# in ``params.allowed_tools``, ``acceptEdits`` and ``--max-turns`` 10 written
# explicitly (so the project and its tier recognition do not depend on catalog
# defaults), no ``model``. ``--setting-sources project`` keeps user-level
# ``~/.claude`` settings/skills out of both columns; the catalog adds
# ``--output-format json`` so the cell output is the JSON ``result`` and the
# self-reported cost is recorded (GRO-1290).
QUICK_HARNESS = "claude-code"
QUICK_AGENT_TIMEOUT_S = 900

# Messages shared verbatim with the zod mirror; UI text is English (R16).
BOTH_NONE_MESSAGE = (
    'A and B are both "none" with the same tool tier: pick a skill for at '
    "least one side, or choose a different tool tier on one side. With "
    "nothing mounted and the same tools the two columns would be identical "
    "and there is nothing to compare."
)
PROJECT_ROOT_MESSAGE = (
    'subjects under "project" cannot be used in quick compare; '
    "pick one from a user-level root"
)
TWO_DIMENSIONS_MESSAGE = (
    "A and B differ in both the skill and the tool tier: change only one of "
    "them, otherwise the difference cannot be attributed to the skill or to "
    "the permissions."
)
TIER_ABOVE_CAP_MESSAGE = (
    'tool tier "{tier}" on side {side} is above the server limit "{cap}"; '
    "the server operator must restart it with a higher --quick-compare-max-tools"
)
CONFIRM_TOOLS_MESSAGE = (
    "tool tiers above edit must be confirmed: confirm_tools is required "
    "after reading the warning for the selected tier"
)
SANDBOX_UNAVAILABLE_MESSAGE = (
    "this machine has no usable OS sandbox; the shell tier would run commands "
    "with your full user permissions and could read or write any file under "
    "your home directory. Set confirm_unsandboxed to run it without a sandbox "
    "anyway"
)
INVALID_SUBJECT_ID_MESSAGE = "invalid subject id"
QUEUE_FULL_MESSAGE = (
    "queue is full ({current}/{maximum}); the workspace was created and can "
    "be enqueued later from its page"
)

# Error kinds of the stderr JSON contract (plan §4.1). ``queue_full`` keeps
# the workspace; every other post-create failure has already rolled back.
KIND_VALIDATION = "validation"
KIND_QUEUE_FULL = "queue_full"
KIND_PLAN_BUILD_FAILED = "plan_build_failed"
KIND_WORKSPACE_UNAVAILABLE = "workspace_unavailable"
KIND_INTERNAL = "internal"


class QuickCompareError(Exception):
    """Refusal with the CLI error-contract kind; the message is UI-safe.

    ``detail`` is the optional sanitized technical cause (plan-build
    failures, internal errors) the CLI forwards alongside ``error`` so the
    bridge can surface an already-sanitized reason instead of a bare exit
    code (review finding 4).
    """

    def __init__(
        self,
        kind: str,
        message: str,
        *,
        detail: str | None = None,
        workspace_id: str | None = None,
    ) -> None:
        self.kind = kind
        self.message = message
        self.detail = detail
        # Set only for ``queue_full``: the kept workspace the member can
        # enqueue from later.
        self.workspace_id = workspace_id
        super().__init__(message)


class QuickCompareRequest(BaseModel):
    """Browser request (plan §4.2). Strict: unknown keys are refused.

    ``a``/``b`` are subject ids from the listing (``<alias>:<relative>``)
    or ``None`` for "nothing mounted"; ``repetitions`` accepts only the
    integers 1 or 3 (R13 — GRO-1064 started with strictly 1, GRO-1066
    widened the whitelist to ``1 | 3``; anything else keeps the refusal so
    one request can never enqueue an unbounded number of cells).
    """

    model_config = ConfigDict(extra="forbid")

    # Both sides are required (the zod mirror is equally strict): an omitted
    # side must be sent as an explicit null, never silently defaulted.
    a: str | None
    b: str | None
    prompt: str
    repetitions: Literal[1, 3] = 1
    # Tool permission tier per column (GRO-1238). ``edit`` is the default and
    # leaves the request, argv and generated project exactly as before.
    a_tools: QuickCompareTier = "edit"
    b_tools: QuickCompareTier = "edit"
    # Explicit confirmations; strict booleans so "true" / 1 are refused.
    confirm_tools: StrictBool = False
    confirm_unsandboxed: StrictBool = False

    @field_validator("repetitions", mode="before")
    @classmethod
    def _repetitions_must_be_a_whitelisted_integer(cls, value: object) -> object:
        # JSON ``true`` and ``1.0`` would otherwise coerce to 1 through
        # ``Literal[1, 3]``; the zod mirror rejects both, so this side stays
        # equally strict (review finding 7).
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("repetitions must be the integer 1 or 3")
        return value

    @model_validator(mode="after")
    def _check_shapes(self) -> "QuickCompareRequest":
        if not self.prompt.strip():
            raise ValueError("prompt must not be blank")
        if len(self.prompt.encode("utf-8")) > QUICK_PROMPT_MAX_BYTES:
            raise ValueError(f"prompt too long (max {QUICK_PROMPT_MAX_BYTES} UTF-8 bytes)")
        for field in ("a", "b"):
            value = getattr(self, field)
            if value is not None and not _subject_id_shape_ok(value):
                raise ValueError(f"{field}: {INVALID_SUBJECT_ID_MESSAGE}")
        return self


def _subject_id_shape_ok(value: str) -> bool:
    """Defense-in-depth shape check before any lookup (plan §4.2).

    The authoritative check is :func:`lookup_subject`; this only keeps
    obviously malformed ids (absolute paths, traversal without an alias,
    control characters, backslashes) out of later error messages. The alias
    part must never contain ``/`` — an id like ``/home/alice/private:foo``
    would otherwise pass this check and be echoed back verbatim in the
    lookup-refusal message (review finding 3).
    """
    if not value or len(value) > SUBJECT_ID_MAX_LEN:
        return False
    if ":" not in value or "\\" in value or "\0" in value:
        return False
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        return False
    alias, _, relative = value.partition(":")
    return (
        bool(alias)
        and bool(relative)
        and "/" not in alias
        and not relative.startswith("/")
    )


def _project_prefixed(value: str | None) -> bool:
    return value is not None and value.startswith(f"{RESERVED_ROOT_ALIAS}:")


def assign_roles(
    a_is_none: bool, b_is_none: bool, *, a_tier: str = "edit", b_tier: str = "edit"
) -> tuple[str, str]:
    """Baseline/candidate rule (G13, plan §4.5).

    When only the tool tier differs the lower tier is the baseline
    (``edit`` < ``web`` < ``shell``); validation guarantees the subjects are
    then identical, so this check comes before the subject rules.

    The side mounted with nothing is the baseline (nothing mounted = the
    status quo being measured against); when both sides carry a subject
    (including the same one) column ``a`` is the baseline. Column ids never
    swap — only the roles differ.
    """
    if a_tier != b_tier:
        return ("baseline", "candidate") if tier_rank(a_tier) < tier_rank(b_tier) else ("candidate", "baseline")
    if a_is_none and b_is_none:
        raise ValueError(BOTH_NONE_MESSAGE)
    if a_is_none:
        return ("baseline", "candidate")
    if b_is_none:
        return ("candidate", "baseline")
    return ("baseline", "candidate")


def build_quick_column_fields(tier: str = "edit") -> dict[str, Any]:
    """Component fields of one column (GRO-1288, plan §4.6).

    ``harness`` and ``params`` come from code constants and the enum tier;
    ``agent`` carries only the timeout (a non-custom harness derives the
    command and the I/O modes and refuses authored ones). A fresh dict per
    call so callers can monkeypatch this function in tests without any
    CLI/env switch. Environment and secrets stay empty.
    """
    return {
        "harness": QUICK_HARNESS,
        "params": component_params_for_tier(tier),
        "agent": {"timeout_s": QUICK_AGENT_TIMEOUT_S},
    }


def _display_name(entry: SubjectEntry) -> str:
    """Column label part: the subject name (or last path segment)."""
    name = (entry.name or "").strip()
    if not name:
        name = entry.relative_path.rsplit("/", 1)[-1]
    return name[:DISPLAY_NAME_LIMIT]


def build_quick_configurations(
    a_entry: SubjectEntry | None,
    b_entry: SubjectEntry | None,
    *,
    repetitions: int = 1,
    a_tier: str = "edit",
    b_tier: str = "edit",
) -> list[ConfigurationSpec]:
    """Two columns identical except ``id``/``name``/``role``/``subject``/tier (R15).

    The two experimental variables are the subject and the tool tier (which
    only moves ``params.allowed_tools``); validation guarantees at most one of
    them differs. The declaration deliberately omits ``version`` — frontmatter
    wins and the read version lands in the snapshot (GRO-1062).
    """
    role_a, role_b = assign_roles(
        a_entry is None, b_entry is None, a_tier=a_tier, b_tier=b_tier
    )
    fields = {"a": build_quick_column_fields(a_tier), "b": build_quick_column_fields(b_tier)}
    columns: list[ConfigurationSpec] = []
    for side, entry, role in (("a", a_entry, role_a), ("b", b_entry, role_b)):
        columns.append(
            ConfigurationSpec(
                id=side,
                name=f"{side.upper()} · {_display_name(entry) if entry is not None else 'none'}",
                repetitions=repetitions,
                role=role,
                subject=(
                    None
                    if entry is None
                    else SubjectSpec(kind=SubjectKind.skill, root=entry.alias, path=entry.relative_path)
                ),
                **fields[side],
            )
        )
    return columns


class _NoAliasDumper(yaml.SafeDumper):
    """Dumper that never emits YAML anchors/aliases (plan §4.4)."""

    def ignore_aliases(self, data: object) -> bool:  # noqa: D102
        return True


def _column_payload(spec: ConfigurationSpec) -> dict[str, Any]:
    """Explicit field copy for eval.yaml; no schema_version, no empty extras."""
    payload: dict[str, Any] = {
        "id": spec.id,
        "name": spec.name,
        "role": spec.role,
        "repetitions": spec.repetitions,
    }
    if spec.harness is not None:
        # Component form: command / input_mode / output_mode are derived and
        # must not be written; only the authored agent keys are.
        payload["harness"] = spec.harness
        if spec.model is not None:
            payload["model"] = spec.model
        payload["params"] = dict(spec.params)
        agent: dict[str, Any] = {"timeout_s": spec.agent.timeout_s}
        if spec.agent.env:
            agent["env"] = dict(spec.agent.env)
        if spec.agent.required_secrets:
            agent["required_secrets"] = list(spec.agent.required_secrets)
        payload["agent"] = agent
    else:
        payload["agent"] = {
            "name": spec.agent.name,
            "command": list(spec.agent.command),
            "input_mode": spec.agent.input_mode.value,
            "output_mode": spec.agent.output_mode.value,
            "timeout_s": spec.agent.timeout_s,
            "env": dict(spec.agent.env),
            "required_secrets": list(spec.agent.required_secrets),
        }
    if spec.subject is not None:
        payload["subject"] = {
            "kind": spec.subject.kind.value,
            "root": spec.subject.root,
            "path": spec.subject.path,
        }
    return payload


# Isolation and network both columns share when one of them runs the ``shell``
# tool tier: the OS sandbox with the network open (architecture.md Part I
# section 7, quick compare). Fixed constants, never user text.
SANDBOXED_ENVIRONMENT: dict[str, str] = {"isolation_level": "os_policy", "network_policy": "full"}


def build_quick_eval_yaml(
    project_name: str,
    description: str,
    configurations: list[ConfigurationSpec],
    environment: dict[str, str] | None = None,
) -> str:
    """The full eval.yaml text handed to ``set_raw_config`` (verbatim write).

    ``environment`` is the isolation both columns share; it is written once to
    ``defaults.environment`` (column fields stay unset, so both columns inherit
    it and the environment dimension never differs between them).
    """
    payload: dict[str, Any] = {
        "project_name": project_name,
        "description": description,
        **({"defaults": {"environment": dict(environment)}} if environment else {}),
        "configurations": [_column_payload(spec) for spec in configurations],
        "evaluation": {"decision_threshold": DECISION_THRESHOLD},
        "tasks": [TASK_RELATIVE_PATH],
    }
    header = (
        "# Generated by micro-eval quick compare. "
        "This is a normal project; edit it freely.\n"
    )
    return header + yaml.dump(
        payload,
        Dumper=_NoAliasDumper,
        sort_keys=False,
        allow_unicode=True,
        width=1_000_000,
    )


def build_quick_task_payload(prompt: str) -> dict[str, Any]:
    """The prompt-only task handed to ``set_task``.

    ``input_payload`` carries the prompt verbatim (no trimming); the
    default ``WorkspaceSpec()`` gives ``type: blank`` and there are no
    expectations or ``expected_output`` (the validator then only checks
    that the agent exited normally). Isolation is not a task field: a shared
    sandbox is written to ``defaults.environment`` of the eval.yaml instead.
    """
    payload: dict[str, Any] = {
        "id": TASK_ID,
        "name": TASK_NAME,
        "input_payload": prompt,
        "tags": [QUICK_TAG],
    }
    return payload


def _rollback(manager: WorkspaceManager, workspace_id: str) -> None:
    """Delete the just-created workspace; the original error wins on failure."""
    try:
        manager.delete(workspace_id)
    except Exception:  # noqa: BLE001 - rollback is best-effort by design
        logger.warning(
            "quick compare rollback failed for workspace %s", workspace_id, exc_info=True
        )


def _resolve_entries(
    data_root: Path, request: QuickCompareRequest
) -> dict[str, SubjectEntry]:
    """Validate both sides against the server roots (R9, R23)."""
    from micro_eval.server.subject_roots import (
        ServerSubjectRootsError,
        read_server_subject_roots,
    )

    try:
        roots = read_server_subject_roots(data_root)
    except ServerSubjectRootsError as exc:
        # Roots are a security boundary: an invalid registration refuses the
        # request instead of falling back to defaults (plan §3.6, GRO-1063).
        raise QuickCompareError(
            KIND_INTERNAL, "server subject roots are invalid"
        ) from exc

    entries: dict[str, SubjectEntry] = {}
    for side in ("a", "b"):
        subject_id: str | None = getattr(request, side)
        if subject_id is None:
            continue
        if _project_prefixed(subject_id):
            raise QuickCompareError(KIND_VALIDATION, PROJECT_ROOT_MESSAGE)
        try:
            entry = lookup_subject(subject_id, roots)
        except SubjectLookupError as exc:
            # The id passed the shape check above, so it carries no host
            # path; _safe_detail is defense in depth for anything path-like
            # or secret-shaped that could still slip through (review
            # finding 3).
            shown = _safe_detail(subject_id)
            raise QuickCompareError(
                KIND_VALIDATION,
                f'subject "{shown}" is not in the subject list; '
                "reload the page and pick again",
            ) from exc
        try:
            # Second full validation pass (plan §4.2): symlink, escape,
            # SKILL.md and size checks against the declared spec shape.
            resolve_subject(
                SubjectSpec(
                    kind=SubjectKind.skill, root=entry.alias, path=entry.relative_path
                ),
                roots,
            )
        except SubjectError as exc:
            raise QuickCompareError(
                KIND_VALIDATION, _safe_detail(str(exc), (data_root,))
            ) from exc
        entries[side] = entry
    return entries


def _validate_tiers(data_root: Path, request: QuickCompareRequest) -> dict[str, Any]:
    """Server-side tool tier rules (GRO-1238); returns the derived settings.

    The page is not a boundary: the cap is read from server.json here and
    both columns are checked against it separately.
    """
    subjects_differ = request.a != request.b
    tiers_differ = request.a_tools != request.b_tools
    if subjects_differ and tiers_differ:
        raise QuickCompareError(KIND_VALIDATION, TWO_DIMENSIONS_MESSAGE)
    if request.a is None and request.b is None and not tiers_differ:
        raise QuickCompareError(KIND_VALIDATION, BOTH_NONE_MESSAGE)
    cap = read_quick_compare_max_tools(data_root)
    for side, tier in (("A", request.a_tools), ("B", request.b_tools)):
        if tier_rank(tier) > tier_rank(cap):
            raise QuickCompareError(
                KIND_VALIDATION, TIER_ABOVE_CAP_MESSAGE.format(tier=tier, side=side, cap=cap)
            )
    elevated = request.a_tools != "edit" or request.b_tools != "edit"
    if elevated and not request.confirm_tools:
        raise QuickCompareError(KIND_VALIDATION, CONFIRM_TOOLS_MESSAGE)
    shell = "shell" in (request.a_tools, request.b_tools)
    sandbox = local_os_policy_sandbox() if shell else None
    unsandboxed = shell and sandbox is None
    if unsandboxed and not request.confirm_unsandboxed:
        raise QuickCompareError(KIND_VALIDATION, SANDBOX_UNAVAILABLE_MESSAGE)
    return {
        "cap": cap,
        "elevated": elevated,
        # Both columns share defaults.environment (os_policy) as soon as one is ``shell``.
        "sandboxed": shell and sandbox is not None,
        "unsandboxed": unsandboxed,
        "sandbox_available": sandbox is not None,
    }


def create_quick_compare(
    data_root: Path | str, owner: str, payload: dict[str, Any] | None
) -> dict[str, Any]:
    """Validate the request, build the workspace, and enqueue it.

    Returns the stdout JSON shape of plan §4.3. Raises
    :class:`QuickCompareError` on every refusal; except ``queue_full`` the
    workspace is rolled back before the error surfaces.
    """
    from micro_eval.config.editor import format_validation_error

    try:
        request = QuickCompareRequest.model_validate(payload or {})
    except ValidationError as exc:
        raise QuickCompareError(
            KIND_VALIDATION, format_validation_error(exc)
        ) from exc
    if _project_prefixed(request.a) or _project_prefixed(request.b):
        raise QuickCompareError(KIND_VALIDATION, PROJECT_ROOT_MESSAGE)
    data_root = Path(data_root)
    # Every check below runs before any lookup and before any file exists
    # (plan §4.2). Order: what differs, the server cap, the confirmations,
    # then sandbox availability.
    tiers = _validate_tiers(data_root, request)
    entries = _resolve_entries(data_root, request)

    timestamp = compact_timestamp()
    workspace_name = f"quick-{timestamp}"
    description = (
        f"Quick compare: A={request.a or 'none'} vs B={request.b or 'none'}"
    )
    if tiers["elevated"]:
        description += f" (tools A={request.a_tools}, B={request.b_tools})"

    manager = WorkspaceManager(data_root)
    try:
        meta = manager.create(name=workspace_name, owner=owner, description=description)
    except WorkspaceError as exc:
        raise QuickCompareError(
            KIND_WORKSPACE_UNAVAILABLE, _safe_detail(str(exc), (data_root,))
        ) from exc
    workspace_id = meta.workspace_id

    try:
        configurations = build_quick_configurations(
            entries.get("a"),
            entries.get("b"),
            repetitions=request.repetitions,
            a_tier=request.a_tools,
            b_tier=request.b_tools,
        )
        roles = {column.id: column.role for column in configurations}
        eval_yaml_text = build_quick_eval_yaml(
            workspace_name, description, configurations,
            environment=SANDBOXED_ENVIRONMENT if tiers["sandboxed"] else None,
        )
        set_task(
            manager.workspaces_dir / workspace_id,
            build_quick_task_payload(request.prompt),
            member=owner,
        )
        set_raw_config(
            manager.workspaces_dir / workspace_id,
            eval_yaml_text,
            member=owner,
        )
        if tiers["elevated"]:
            # Confirmations and cap/sandbox facts at submit time; read back
            # by enqueue (cap re-check) and the worker (run provenance). The
            # digests bind it to the files generated above.
            digests = generated_digests(manager.workspaces_dir / workspace_id)
            if digests is None:
                raise QuickCompareError(KIND_INTERNAL, "generated workspace files are unreadable")
            write_sidecar(
                manager.workspaces_dir / workspace_id,
                QuickCompareSidecar(
                    eval_sha256=digests[0],
                    task_sha256=digests[1],
                    tiers={"a": request.a_tools, "b": request.b_tools},
                    provenance=ToolPermissionsProvenance(
                        confirmed_tools=True,
                        confirmed_unsandboxed=tiers["unsandboxed"],
                        max_tools_at_submit=tiers["cap"],
                        sandbox_available_at_submit=tiers["sandbox_available"] or not (
                            "shell" in (request.a_tools, request.b_tools)
                        ),
                    ),
                ),
            )
    except (ConfigEditError, ValidationError) as exc:
        _rollback(manager, workspace_id)
        raise QuickCompareError(
            KIND_VALIDATION, _safe_detail(str(exc), (data_root,))
        ) from exc
    except QuickCompareError:
        _rollback(manager, workspace_id)
        raise
    except Exception as exc:  # noqa: BLE001 - guard keeps the contract JSON-only
        _rollback(manager, workspace_id)
        raise QuickCompareError(
            KIND_INTERNAL, f"internal error ({type(exc).__name__})"
        ) from exc

    try:
        result = enqueue_workspace_run(manager, workspace_id, owner)
    except EnqueueRefused as exc:
        if exc.kind == "queue_full":
            # The workspace is valid; keep it for a later manual enqueue.
            current = exc.payload.get("current")
            maximum = exc.payload.get("maximum")
            raise QuickCompareError(
                KIND_QUEUE_FULL,
                QUEUE_FULL_MESSAGE.format(current=current, maximum=maximum),
                workspace_id=workspace_id,
            ) from exc
        _rollback(manager, workspace_id)
        raw_detail = exc.payload.get("detail")
        detail = (
            _safe_detail(raw_detail, (data_root,))
            if isinstance(raw_detail, str) and raw_detail
            else None
        )
        if exc.kind == "plan_build_failed":
            raise QuickCompareError(
                KIND_PLAN_BUILD_FAILED, "failed to build run plan", detail=detail,
            ) from exc
        if exc.kind in ("workspace_not_found", "workspace_not_active", "workspace_unavailable"):
            raise QuickCompareError(
                KIND_WORKSPACE_UNAVAILABLE, "workspace is unavailable", detail=detail,
            ) from exc
        raise QuickCompareError(
            KIND_INTERNAL,
            f"internal error ({type(exc).__name__})",
            detail=detail,
        ) from exc
    except Exception as exc:  # noqa: BLE001 - QueueDB init, sqlite I/O, ...
        # Any non-refused failure during admission (queue database open,
        # sqlite I/O, ...) still owns a workspace the member never saw:
        # roll it back like every other pre-queue failure (plan §4.8,
        # review finding 1). The queue_full exception above is the only
        # path that deliberately keeps the workspace.
        _rollback(manager, workspace_id)
        raise QuickCompareError(
            KIND_INTERNAL,
            f"internal error ({type(exc).__name__})",
            detail=_safe_detail(str(exc), (data_root,)),
        ) from exc

    response: dict[str, Any] = {
        "workspace_id": workspace_id,
        "workspace_name": workspace_name,
        "job_id": result["job_id"],
        "status": result["status"],
        "position": result["position"],
        "plan_digest": result["plan_digest"],
        "configurations": [
            {"id": "a", "role": roles["a"], "subject_id": request.a},
            {"id": "b", "role": roles["b"], "subject_id": request.b},
        ],
    }
    if tiers["elevated"]:
        # Additive keys only when a tier above edit was requested, so the
        # edit/edit response stays exactly as before.
        response["configurations"][0]["tools"] = request.a_tools
        response["configurations"][1]["tools"] = request.b_tools
        response["isolation_level"] = "os_policy" if tiers["sandboxed"] else "logical"
    return response
