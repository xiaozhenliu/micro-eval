"""GRO-1285: harness catalog, argv derivation and output parsing."""

from __future__ import annotations

import json

import pytest

from micro_eval.engine.adapter import Redactor
from micro_eval.harness.catalog import (
    CLAUDE_BASE_ARGV,
    HarnessError,
    derive_agent,
    effective_params,
    get_harness,
    harness_ids,
    list_harnesses,
)
from micro_eval.harness.output import extract_claude_output
from micro_eval.harness.schema import HarnessCatalog, build_catalog


def test_catalog_ids_and_read_only_payload_shape() -> None:
    assert harness_ids() == ("claude-code", "codex-cli", "echo", "custom")
    catalog = build_catalog()
    assert isinstance(catalog, HarnessCatalog)
    text = json.dumps(list_harnesses())
    # Nothing that could be a host path, executable or env value is exposed.
    assert "executable" not in text and "/usr" not in text and "version_argv" not in text


def test_claude_code_default_argv() -> None:
    derived = derive_agent("claude-code", None, {})
    assert derived.argv == [
        *CLAUDE_BASE_ARGV, "--permission-mode", "acceptEdits", "--max-turns", "10",
    ]
    assert derived.result_format == "claude_json"


def test_claude_code_model_and_params_are_separate_elements() -> None:
    derived = derive_agent(
        "claude-code", "claude-sonnet-5-5",
        {"max_turns": 3, "permission_mode": "plan", "allowed_tools": ["Bash", "WebSearch"]},
    )
    assert derived.argv[len(CLAUDE_BASE_ARGV):] == [
        "--model=claude-sonnet-5-5", "--permission-mode", "plan", "--max-turns", "3",
        # Canonical catalog order, comma-joined into one token, placed last.
        "--allowedTools", "WebSearch,Bash",
    ]


@pytest.mark.parametrize(
    "model",
    ["--dangerously-skip-permissions", "-p", "x --max-turns 999", "a; rm -rf /", "$(id)", "a b", "--model=evil"],
)
def test_model_text_can_never_become_another_flag(model: str) -> None:
    argv = derive_agent("claude-code", model, {}).argv
    fixed = derive_agent("claude-code", None, {}).argv
    # Exactly one extra element, bound to --model with an equals sign.
    assert len(argv) == len(fixed) + 1
    extra = [part for part in argv if part not in fixed]
    assert extra == [f"--model={model}"]
    assert all(isinstance(part, str) for part in argv)


@pytest.mark.parametrize("model", ["", "   ", "a\nb", "a\x00b", "a\x1bb", "a" * 201, 5, ["sonnet"]])
def test_invalid_model_is_rejected(model: object) -> None:
    with pytest.raises(HarnessError, match="model"):
        derive_agent("claude-code", model, {})


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"max_turns": "10"}, "params.max_turns must be an integer"),
        ({"max_turns": True}, "params.max_turns must be an integer"),
        ({"max_turns": 0}, "params.max_turns must be between 1 and 200"),
        ({"max_turns": 201}, "params.max_turns must be between 1 and 200"),
        ({"permission_mode": "bypassPermissions"}, "params.permission_mode must be one of"),
        ({"allowed_tools": "Bash"}, "params.allowed_tools must be a list"),
        ({"allowed_tools": ["Bash", "Edit"]}, "params.allowed_tools entries must be a subset"),
        ({"allowed_tools": [["Bash"]]}, "params.allowed_tools must be a list"),
        ({"temperature": 0}, "params entry 1 is not a parameter of harness: claude-code"),
    ],
)
def test_invalid_params_name_the_exact_field(params: dict, message: str) -> None:
    with pytest.raises(HarnessError, match=message):
        derive_agent("claude-code", None, params)


def test_explicit_defaults_equal_omitted_defaults() -> None:
    spec = get_harness("claude-code")
    assert effective_params(spec, {}) == effective_params(
        spec, {"max_turns": 10, "permission_mode": "acceptEdits", "allowed_tools": []}
    )


def test_duplicate_tools_are_collapsed() -> None:
    argv = derive_agent("claude-code", None, {"allowed_tools": ["Bash", "Bash", "WebFetch"]}).argv
    assert argv[-2:] == ["--allowedTools", "WebFetch,Bash"]


def test_echo_has_no_model_and_no_params() -> None:
    assert derive_agent("echo", None, {}).argv == ["{python}", "-m", "micro_eval.harness.echo_agent"]
    with pytest.raises(HarnessError, match="model is not supported for harness: echo"):
        derive_agent("echo", "sonnet", {})
    with pytest.raises(HarnessError, match="params entry 1 is not a parameter of harness: echo"):
        derive_agent("echo", None, {"max_turns": 1})


CODEX_DEFAULT_ARGV = [
    "codex", "exec", "-c", 'approval_policy="never"', "-s", "workspace-write",
    "--skip-git-repo-check", "--ephemeral", "--color", "never", "-o", "{output_file}", "-",
]


def test_codex_cli_default_argv() -> None:
    derived = derive_agent("codex-cli", None, {})
    assert derived.argv == CODEX_DEFAULT_ARGV
    assert derived.output_mode == "file" and derived.result_format == "text"
    spec = get_harness("codex-cli")
    assert not spec.cost_self_report and spec.supported_subject_kinds == ("skill", "instructions")
    assert spec.version_argv == ("codex", "--version")


@pytest.mark.parametrize("sandbox", ["read-only", "workspace-write"])
def test_codex_cli_sandbox_values(sandbox: str) -> None:
    argv = derive_agent("codex-cli", None, {"sandbox": sandbox}).argv
    assert argv[argv.index("-s") + 1] == sandbox


@pytest.mark.parametrize("sandbox", ["danger-full-access", "", None, ["read-only"]])
def test_codex_cli_refuses_other_sandboxes(sandbox: object) -> None:
    with pytest.raises(HarnessError, match="params.sandbox must be one of: read-only, workspace-write"):
        derive_agent("codex-cli", None, {"sandbox": sandbox})


def test_codex_cli_model_is_one_bound_element() -> None:
    argv = derive_agent("codex-cli", "gpt-x", {}).argv
    assert "--model=gpt-x" in argv and "gpt-x" not in argv
    for model in ["--dangerously-bypass-approvals-and-sandbox", "-x", "a b", "$(id)"]:
        argv = derive_agent("codex-cli", model, {}).argv
        assert len(argv) == len(CODEX_DEFAULT_ARGV) + 1
        assert f"--model={model}" in argv and model not in argv


def test_codex_cli_argv_shape_invariants() -> None:
    for model in (None, "m"):
        for sandbox in ("read-only", "workspace-write"):
            argv = derive_agent("codex-cli", model, {"sandbox": sandbox}).argv
            assert argv[:2] == ["codex", "exec"]
            # -a / --ask-for-approval is rejected after "exec".
            assert "-a" not in argv and "--ask-for-approval" not in argv
            assert "danger-full-access" not in argv
            assert "--dangerously-bypass-approvals-and-sandbox" not in argv
            # The prompt is read from stdin: "-" is last, and no prompt text exists in argv.
            assert argv[-1] == "-" and argv[argv.index("-o") + 1] == "{output_file}"


def test_custom_derives_nothing_and_unknown_harness_is_rejected() -> None:
    with pytest.raises(HarnessError, match="does not derive an argv"):
        derive_agent("custom", None, {})
    with pytest.raises(HarnessError, match="harness must be one of"):
        get_harness("gemini-cli")
    with pytest.raises(HarnessError, match="harness must be one of"):
        get_harness(["claude-code"])  # type: ignore[arg-type]


def _claude_json(**extra: object) -> str:
    return json.dumps({"type": "result", "result": "done", **extra})


def test_extract_claude_output_reads_result_and_redacts_raw_json() -> None:
    secret = 'sec"ret\\value-123'
    redactor = Redactor({"MICRO_EVAL_SECRET_T": secret})
    raw = json.dumps({"result": f"token {secret}", "note": secret, "n": 1})
    # The escaped form of the secret is what appears in the raw text.
    assert secret not in raw
    extracted = extract_claude_output(raw, redactor, cap_bytes=10_000)
    assert extracted is not None
    assert extracted.result == "token [REDACTED:MICRO_EVAL_SECRET_T]"
    assert secret not in extracted.raw_json
    assert json.dumps(secret)[1:-1] not in extracted.raw_json
    assert json.loads(extracted.raw_json)["note"] == "[REDACTED:MICRO_EVAL_SECRET_T]"


@pytest.mark.parametrize(
    "stdout",
    ["", "not json", "[1, 2]", '{"result": 5}', '{"no": "result"}', '{"result": "cut', "[" * 100_000],
)
def test_non_matching_stdout_falls_back_to_plain_text(stdout: str) -> None:
    assert extract_claude_output(stdout, Redactor({}), cap_bytes=10_000) is None


def test_redactor_also_masks_the_json_escaped_form_of_a_secret() -> None:
    secret = 'a"b\\c\nd'
    redactor = Redactor({"MICRO_EVAL_SECRET_T": secret})
    structured = json.dumps({"k": secret})
    assert secret not in structured
    assert redactor.redact(structured) == '{"k": "[REDACTED:MICRO_EVAL_SECRET_T]"}'
    # A value with nothing to escape behaves exactly as before.
    plain = Redactor({"MICRO_EVAL_SECRET_T": "plain-value"})
    assert plain.redact("x plain-value y") == "x [REDACTED:MICRO_EVAL_SECRET_T] y"


def test_redactor_masks_the_ascii_escaped_form_of_a_non_ascii_secret() -> None:
    secret = "review-\u6c49\u5b57-1285"
    redactor = Redactor({"MICRO_EVAL_SECRET_T": secret})
    for structured in (json.dumps({"k": secret}), json.dumps({"k": secret}, ensure_ascii=False)):
        assert "\\u6c49" in structured or secret in structured
        out = redactor.redact(structured)
        assert "1285" not in out and "6c49" not in out and secret not in out
        assert out == '{"k": "[REDACTED:MICRO_EVAL_SECRET_T]"}'
    # Longest-first behaviour is intact: a short secret inside a long one.
    both = Redactor({"MICRO_EVAL_SECRET_A": "review", "MICRO_EVAL_SECRET_B": secret})
    assert both.redact(json.dumps(secret)) == '"[REDACTED:MICRO_EVAL_SECRET_B]"'


def test_raw_json_is_compact_and_never_truncated() -> None:
    stdout = json.dumps({"result": "ok", "pad": [0] * 5000})
    extracted = extract_claude_output(stdout, Redactor({}), cap_bytes=100)
    assert extracted is not None
    assert json.loads(extracted.raw_json)["pad"] == [0] * 5000
    assert "\n" not in extracted.raw_json and ": " not in extracted.raw_json
