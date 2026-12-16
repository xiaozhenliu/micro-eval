"""Harness catalog (I9.2 item 3, GRO-1285).

Spec: architecture.md Part II section 3.1 "组件字段". The catalog is a code
constant: every harness declares its parameter table, how ``model`` reaches the
process, and the function that derives the agent argv.

Safety contract for every ``build_argv``:

* argv is always a list; nothing here ever builds or runs a shell string.
* user values (``model``, ``params``) only appear as separate argv elements,
  and the user-controlled free text (``model``) is bound to its flag in one
  element (``--model=<value>``) so it can never be read as another flag.
* enum and integer params are validated against the table first, so the only
  user-influenced text reaching argv is the model string.

This module must stay import-light: ``models.configuration`` imports it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

CUSTOM_HARNESS = "custom"

# Longest accepted model string; real model ids are far shorter.
MODEL_MAX_CHARS = 200


class HarnessError(ValueError):
    """A component field is invalid; the message names the exact field.

    ``field`` is the dotted path of the offending field inside the column
    (``model``, ``params``, ``params.max_turns``, ``agent.command``), used by
    the configuration preview to report a machine-readable location.
    """

    def __init__(self, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


@dataclass(frozen=True)
class ParamSpec:
    """One entry of a harness parameter table."""

    name: str
    kind: str  # "integer" | "enum" | "enum_list"
    default: Any
    description: str
    choices: tuple[str, ...] = ()
    minimum: int | None = None
    maximum: int | None = None

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.kind,
            "default": list(self.default) if isinstance(self.default, tuple) else self.default,
            "choices": list(self.choices),
            "minimum": self.minimum,
            "maximum": self.maximum,
            "description": self.description,
        }

    def normalize(self, value: Any) -> Any:
        """Validate ``value`` and return its canonical form."""
        label = f"params.{self.name}"
        if self.kind == "integer":
            # bool is an int subclass; ``max_turns: true`` is a mistake.
            if isinstance(value, bool) or not isinstance(value, int):
                raise HarnessError(f"{label} must be an integer", field=label)
            assert self.minimum is not None and self.maximum is not None
            if not self.minimum <= value <= self.maximum:
                raise HarnessError(f"{label} must be between {self.minimum} and {self.maximum}", field=label)
            return value
        if self.kind == "enum":
            if not isinstance(value, str) or value not in self.choices:
                raise HarnessError(f"{label} must be one of: {', '.join(self.choices)}", field=label)
            return value
        if self.kind == "enum_list":
            if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                raise HarnessError(f"{label} must be a list of: {', '.join(self.choices)}", field=label)
            unknown = [item for item in value if item not in self.choices]
            if unknown:
                raise HarnessError(f"{label} entries must be a subset of: {', '.join(self.choices)}", field=label)
            # Canonical order and no duplicates: argv and digests stay stable.
            return [item for item in self.choices if item in value]
        raise AssertionError(f"unknown param kind {self.kind}")


@dataclass(frozen=True)
class HarnessSpec:
    """One catalog entry."""

    id: str
    display_name: str
    params: tuple[ParamSpec, ...]
    supported_subject_kinds: tuple[str, ...]
    model_suggestions: tuple[str, ...]
    cost_self_report: bool
    accepts_model: bool
    # "text": stdout is the cell output; "claude_json": the ``result`` field of
    # the final JSON object is the cell output.
    result_format: str
    # argv that prints the harness version; recorded for future drift hints.
    version_argv: tuple[str, ...] | None
    build_argv: Callable[[str | None, Mapping[str, Any], str | None], list[str]] | None
    # "stdout": stdout is the cell output; "file": the harness writes it to the
    # ``{output_file}`` placeholder in its argv.
    output_mode: str = "stdout"

    def describe(self) -> dict[str, Any]:
        """Read-only catalog entry; carries no secret, env value or host path."""
        return {
            "id": self.id,
            "display_name": self.display_name,
            "params": [param.describe() for param in self.params],
            "supported_subject_kinds": list(self.supported_subject_kinds),
            "model_suggestions": list(self.model_suggestions),
            "accepts_model": self.accepts_model,
            "cost_self_report": self.cost_self_report,
        }


# Fixed Claude Code skeleton: ``--setting-sources project`` keeps user-level
# settings and skills out of the cell; ``--output-format json`` yields the
# structured result object.
CLAUDE_BASE_ARGV: tuple[str, ...] = (
    "claude", "-p", "--setting-sources", "project", "--output-format", "json",
)
CLAUDE_TOOLS: tuple[str, ...] = ("WebSearch", "WebFetch", "Bash")
CLAUDE_PERMISSION_MODES: tuple[str, ...] = ("acceptEdits", "default", "plan")


# Placeholder for the staged ``prompt`` subject file; substituted with the
# cell-private staging path only at execution (never recorded in evidence).
SUBJECT_FILE_PLACEHOLDER = "{subject_file}"


def _build_claude_argv(
    model: str | None, params: Mapping[str, Any], subject_kind: str | None = None
) -> list[str]:
    argv = list(CLAUDE_BASE_ARGV)
    if model:
        # One element: the equals form binds the value to the flag, so a value
        # such as "--dangerously-skip-permissions" stays the model name.
        argv.append(f"--model={model}")
    argv += ["--permission-mode", params["permission_mode"]]
    argv += ["--max-turns", str(params["max_turns"])]
    if subject_kind == "prompt":
        # Two separate elements; before the variadic --allowedTools below.
        argv += ["--append-system-prompt-file", SUBJECT_FILE_PLACEHOLDER]
    tools = params["allowed_tools"]
    if tools:
        # One comma-joined token (see claude_tool_tiers.allowed_argv_suffix);
        # last, so the variadic option cannot swallow another argument.
        argv += ["--allowedTools", ",".join(tools)]
    return argv


# Verified against codex-cli 0.160.0 (2026-10-06, `codex exec --help` and a real
# run). ``-c approval_policy="never"`` keeps the argv a plain ``codex exec``
# invocation: ``-a/--ask-for-approval`` is a top-level ``codex`` option and is
# rejected after ``exec``. ``--ephemeral`` keeps the session out of ~/.codex;
# ``--skip-git-repo-check`` lets it run in a non-git workspace. The prompt is
# read from stdin (the trailing ``-``) and the final message goes to the
# ``{output_file}`` placeholder via ``-o``.
CODEX_VERIFIED_VERSION = "codex-cli 0.160.0"
CODEX_SANDBOXES: tuple[str, ...] = ("read-only", "workspace-write")


def _build_codex_argv(
    model: str | None, params: Mapping[str, Any], subject_kind: str | None = None
) -> list[str]:
    argv = ["codex", "exec", "-c", 'approval_policy="never"', "-s", params["sandbox"]]
    if model:
        # One element, bound to the flag: a value that starts with "-" stays
        # the model name.
        argv.append(f"--model={model}")
    argv += [
        "--skip-git-repo-check", "--ephemeral", "--color", "never",
        "-o", "{output_file}",
        # Last: read the prompt from stdin.
        "-",
    ]
    return argv


def _build_echo_argv(
    model: str | None, params: Mapping[str, Any], subject_kind: str | None = None
) -> list[str]:
    return ["{python}", "-m", "micro_eval.harness.echo_agent"]


_CATALOG: tuple[HarnessSpec, ...] = (
    HarnessSpec(
        id="claude-code",
        display_name="Claude Code",
        params=(
            ParamSpec(
                "max_turns", "integer", 10, "Maximum agent turns (--max-turns).",
                minimum=1, maximum=200,
            ),
            ParamSpec(
                "permission_mode", "enum", "acceptEdits",
                "Permission mode (--permission-mode).", choices=CLAUDE_PERMISSION_MODES,
            ),
            ParamSpec(
                "allowed_tools", "enum_list", (),
                "Extra tools allowed without prompting (--allowedTools).",
                choices=CLAUDE_TOOLS,
            ),
        ),
        supported_subject_kinds=("skill", "prompt", "instructions"),
        model_suggestions=("sonnet", "opus", "haiku", "claude-sonnet-5-5"),
        cost_self_report=True,
        accepts_model=True,
        result_format="claude_json",
        version_argv=("claude", "--version"),
        build_argv=_build_claude_argv,
    ),
    HarnessSpec(
        id="codex-cli",
        display_name="Codex CLI",
        params=(
            ParamSpec(
                "sandbox", "enum", "workspace-write",
                "Codex's own sandbox for model-run commands (-s).", choices=CODEX_SANDBOXES,
            ),
        ),
        # ``prompt`` is unsupported: ``codex exec`` has no system-prompt flag.
        supported_subject_kinds=("skill", "instructions"),
        model_suggestions=("gpt-5.5", "gpt-5.4", "gpt-5.4-mini"),
        cost_self_report=False,
        accepts_model=True,
        result_format="text",
        version_argv=("codex", "--version"),
        build_argv=_build_codex_argv,
        output_mode="file",
    ),
    HarnessSpec(
        id="echo",
        display_name="Echo (deterministic fixture)",
        params=(),
        supported_subject_kinds=("skill",),
        model_suggestions=(),
        cost_self_report=False,
        accepts_model=False,
        result_format="text",
        version_argv=None,
        build_argv=_build_echo_argv,
    ),
    HarnessSpec(
        id=CUSTOM_HARNESS,
        display_name="Custom command",
        params=(),
        # Every kind can be mounted, but only through the ``mount`` rule the column
        # declares (GRO-1296); a subject kind without a rule is a plan error.
        supported_subject_kinds=("skill", "prompt", "instructions"),
        model_suggestions=(),
        cost_self_report=False,
        accepts_model=False,
        result_format="text",
        version_argv=None,
        build_argv=None,
    ),
)

_BY_ID = {spec.id: spec for spec in _CATALOG}


def harness_ids() -> tuple[str, ...]:
    return tuple(spec.id for spec in _CATALOG)


def get_harness(harness_id: str) -> HarnessSpec:
    spec = _BY_ID.get(harness_id) if isinstance(harness_id, str) else None
    if spec is None:
        raise HarnessError(f"harness must be one of: {', '.join(harness_ids())}", field="harness")
    return spec


def list_harnesses() -> list[dict[str, Any]]:
    """Payload of ``micro-eval harness list --format json``."""
    return [spec.describe() for spec in _CATALOG]


def is_derived(harness_id: str | None) -> bool:
    """True when the harness derives argv (every harness except custom)."""
    return harness_id is not None and harness_id != CUSTOM_HARNESS


def validate_model(spec: HarnessSpec, model: Any) -> str | None:
    """Return the model text to pass, or ``None`` when no model is set."""
    if model is None:
        return None
    if not spec.accepts_model:
        raise HarnessError(f"model is not supported for harness: {spec.id}", field="model")
    if not isinstance(model, str) or not model.strip():
        raise HarnessError("model must be a non-empty string", field="model")
    if len(model) > MODEL_MAX_CHARS:
        raise HarnessError(f"model must be at most {MODEL_MAX_CHARS} characters", field="model")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in model):
        raise HarnessError("model must not contain control characters", field="model")
    return model


def effective_params(spec: HarnessSpec, params: Any) -> dict[str, Any]:
    """Validate ``params`` against the table and apply defaults."""
    if params is None:
        params = {}
    if not isinstance(params, Mapping):
        raise HarnessError("params must be a mapping", field="params")
    table = {param.name: param for param in spec.params}
    for position, name in enumerate(params, start=1):
        if name not in table:
            allowed = ", ".join(table) or "none"
            # An unknown key is arbitrary user text and may be a pasted secret
            # (host or inline agent.env value, which callers cannot always
            # redact), so it is named by position and never echoed.
            raise HarnessError(
                f"params entry {position} is not a parameter of harness: {spec.id} (allowed: {allowed})",
                field="params",
            )
    result: dict[str, Any] = {}
    for param in spec.params:
        if param.name in params:
            result[param.name] = param.normalize(params[param.name])
        else:
            result[param.name] = list(param.default) if isinstance(param.default, tuple) else param.default
    return result


@dataclass(frozen=True)
class DerivedAgent:
    """What a non-custom harness contributes to the agent invocation."""

    argv: list[str]
    effective_params: dict[str, Any]
    result_format: str
    output_mode: str = "stdout"


def derive_agent(
    harness_id: str, model: Any, params: Any, subject_kind: str | None = None
) -> DerivedAgent:
    """Validate the component fields and derive the argv list.

    ``subject_kind`` is the column's declared subject kind; only a Claude Code
    ``prompt`` subject changes the argv (the staged file flag).
    """
    spec = get_harness(harness_id)
    if spec.build_argv is None:
        raise HarnessError(f"harness {spec.id} does not derive an argv", field="harness")
    checked_model = validate_model(spec, model)
    checked_params = effective_params(spec, params)
    return DerivedAgent(
        argv=spec.build_argv(checked_model, checked_params, subject_kind),
        effective_params=checked_params,
        result_format=spec.result_format,
        output_mode=spec.output_mode,
    )
