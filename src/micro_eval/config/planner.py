"""Build canonical RunPlan objects from project config and tasks."""

from __future__ import annotations

import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from micro_eval import __version__
from micro_eval.engine.adapter import Redactor
from micro_eval.engine.codex_home import ISOLATION_CAVEAT
from micro_eval.models.configuration import MAX_REPETITIONS, MAX_RUN_CELLS, ConfigurationSpec, ProjectConfigV2
from micro_eval.models.environment import ReplayCanonical, SameStartSnapshot
from micro_eval.models.ids import canonical_digest, compact_timestamp, new_run_id
from micro_eval.models.run import RunCell, RunPlan
from micro_eval.models.task import IsolationLevel, TaskSpec
from micro_eval.harness.catalog import CUSTOM_HARNESS, SUBJECT_FILE_PLACEHOLDER, get_harness, is_derived
from micro_eval.trace.langfuse_provider import credentials_configured as langfuse_credentials_configured
from micro_eval.engine.subjects import (
    SubjectError, SubjectRoot, build_subject_redactor, default_subject_roots,
    resolve_plan_subjects,
)
from micro_eval.engine.providers.remote_files import TRANSFER_LIMIT
from micro_eval.engine.workspace import GitRefWorkspaceError, build_same_start_snapshot
from micro_eval.config.dimensions import compute_dimension_digests
from micro_eval.config.environment import PlanEnvironments, resolve_plan_environments
from micro_eval.config.editor import find_declared_secrets
from micro_eval.config.loader import ConfigError, load_config, load_task_paths


def check_cell_limits(config: ProjectConfigV2, task_count: int) -> None:
    """Refuse a newly authored run that is too large, before any cell exists (GRO-1309).

    Per column ``repetitions`` is capped, and the total is the sum over columns
    of tasks x repetitions. Only plan building calls this: stored run.json /
    manifest artifacts are read without it, so older large runs stay readable.
    """
    for configuration in config.configurations:
        if configuration.repetitions > MAX_REPETITIONS:
            raise ConfigError(
                f"configuration '{configuration.id}': repetitions must be at most {MAX_REPETITIONS} "
                "per configuration",
                field="repetitions",
            )
    total = task_count * sum(configuration.repetitions for configuration in config.configurations)
    if total > MAX_RUN_CELLS:
        raise ConfigError(
            f"the run would have {total} cells (tasks x configurations x repetitions); "
            f"the limit is {MAX_RUN_CELLS}",
            field="configurations",
        )


def build_run_plan(
    config: ProjectConfigV2,
    tasks: list[TaskSpec],
    *,
    max_concurrency: int | None = None,
    project_root: Path | str | None = None,
    subject_roots: Sequence[SubjectRoot] | None = None,
) -> RunPlan:
    """Expand tasks x configurations x repetitions into a RunPlan.

    ``subject_roots`` selects the roots subjects may be declared from; the
    default is the reserved ``project`` root plus the existing user-level
    roots (``claude-user`` / ``agents-user`` / ``codex-user``, R9), computed
    only when some column declares a subject. An explicit empty sequence
    stays empty (every subject is then rejected as an unknown root).
    """
    _reject_duplicate_task_ids(tasks, config)
    check_cell_limits(config, len(tasks))
    guardrails = config.guardrails.model_copy(deep=True)
    if max_concurrency is not None:
        guardrails.max_concurrency = max_concurrency

    root = Path(project_root) if project_root is not None else Path.cwd()
    # Only compute default roots when a column actually declares a subject:
    # the defaults read the operator's home directory, and plans without
    # subjects must not touch it. An explicit empty sequence stays empty
    # (every subject is then rejected as an unknown root).
    if subject_roots is not None:
        roots = list(subject_roots)
    elif any(configuration.subject is not None for configuration in config.configurations):
        roots = default_subject_roots(root)
    else:
        roots = []
    # A declared secret pasted into a subject declaration (path, root, or
    # version) would ride into the plan and run.json verbatim via
    # RunCell.configuration; rejecting here covers validate / run /
    # build-plan before any plan is built or persisted. The secret value is
    # never echoed back, only its declared name.
    _reject_declared_subject_secrets(config)
    _check_harness_components(config)
    # Plan-time subject validation: any unsafe or unsupported subject fails
    # the plan (stable reason) before a single cell can run.
    byte_limit = min(guardrails.artifact_cap_bytes, TRANSFER_LIMIT)
    try:
        subjects, subject_warnings = resolve_plan_subjects(
            config.configurations, roots, byte_limit=byte_limit,
        )
    except SubjectError as exc:
        # Belt-and-braces: subject errors never echo entry names, but a
        # declared secret could still hide elsewhere in the message; the
        # shared redactor (environment plus agent.env declarations) scrubs
        # both secret sources before the message can surface through
        # validate/run/enqueue output (review round 5, finding 1).
        redacted = build_subject_redactor(config.configurations).redact(str(exc))
        raise ConfigError(redacted, reason=exc.reason) from exc
    # Warnings become snapshot caveats (validate output, run.json, decision
    # caveats): scrub declared secret values from both sources before
    # anything is persisted.
    warning_redactor = build_subject_redactor(config.configurations)
    subject_warnings = [
        warning_redactor.redact(warning) for warning in subject_warnings
    ]

    # Each column's own environment per task (column, defaults.environment,
    # legacy task fields). Validation errors (conversational task on a
    # non-logical column, a resource limit no provider enforces) fail the plan
    # before any cell exists.
    conversational = frozenset(
        task.id for task in tasks
        if config.judge.enabled and config.judge.provider == "deepeval_conversational"
        and task.scenario is not None
    )
    environments, environment_hints = resolve_plan_environments(
        config, tasks, conversational_task_ids=conversational,
    )

    run_id = new_run_id()
    created_at = datetime.now(timezone.utc).isoformat()
    cells: list[RunCell] = []
    for task in tasks:
        for configuration in config.configurations:
            for repetition in range(1, configuration.repetitions + 1):
                cell_id = f"{run_id}::{task.id}::{configuration.id}::rep-{repetition}"
                cells.append(
                    RunCell(
                        cell_id=cell_id,
                        task=task,
                        configuration=configuration,
                        repetition=repetition,
                        environment=environments[configuration.id][task.id],
                    )
                )

    task_revisions = {task.id: task.revision_id for task in tasks}
    configuration_digests = {
        configuration.id: configuration.digest for configuration in config.configurations
    }
    guardrails_digest = canonical_digest(
        {
            "max_concurrency": guardrails.max_concurrency,
            "timeout_s": guardrails.timeout_s,
            "output_cap_bytes": guardrails.output_cap_bytes,
            "artifact_cap_bytes": guardrails.artifact_cap_bytes,
            "stop_on_cell_error": guardrails.stop_on_cell_error,
        }
    )
    try:
        snapshot = build_same_start_snapshot(
            project_root=project_root or Path.cwd(),
            tasks=tasks,
            config_hash=config.config_hash,
            configuration_digests=configuration_digests,
            task_revisions=task_revisions,
            python_version=platform.python_version(),
            guardrails_digest=guardrails_digest,
            timestamp=created_at,
            environments=environments,
        )
    except GitRefWorkspaceError as exc:
        # A workspace ref that does not resolve to a commit fails the plan
        # with a stable reason instead of being downgraded to a snapshot
        # caveat (GRO-972).
        raise ConfigError(str(exc), reason=exc.reason) from exc
    snapshot.subjects = subjects
    snapshot.dimension_digests = compute_dimension_digests(
        config.configurations,
        tasks=tasks,
        subjects=subjects,
        redactor=warning_redactor,
        environments=environments,
    )
    snapshot.caveats.extend(dict.fromkeys(subject_warnings))
    snapshot.caveats.extend(warning_redactor.redact(hint) for hint in environment_hints)
    snapshot.caveats.extend(_harness_warnings(config, environments, warning_redactor))
    snapshot.caveats.extend(_budget_warnings(config))
    derived_argv = derive_column_argv(config.configurations, warning_redactor)
    subject_digests = {
        configuration_id: None if evidence is None else evidence.digest
        for configuration_id, evidence in subjects.items()
    }
    has_subjects = any(evidence is not None for evidence in subjects.values())
    workspace_fingerprint = canonical_digest(
        {
            "workspace_type": snapshot.workspace_type,
            "git_commit": snapshot.git_commit,
            "dirty": snapshot.dirty,
            "workspace_map": snapshot.workspace_map,
            "setup_commands_digest": snapshot.setup_commands_digest,
            "sandbox_resource_limits": snapshot.sandbox_resource_limits,
            "guardrails_digest": snapshot.guardrails_digest,
        }
    )
    replay = ReplayCanonical(
        tool_version=__version__,
        config_hash=config.config_hash,
        task_ids=[task.id for task in tasks],
        task_revisions=task_revisions,
        configuration_ids=[configuration.id for configuration in config.configurations],
        configuration_digests=configuration_digests,
        workspace_type=snapshot.workspace_type,
        git_commit=snapshot.git_commit,
        workspace_map=snapshot.workspace_map,
        workspace_fingerprint=workspace_fingerprint,
        setup_commands_digest=snapshot.setup_commands_digest,
        guardrails_digest=guardrails_digest,
        max_concurrency=guardrails.max_concurrency,
    )
    replay_digest_input = {
        "tool_version": replay.tool_version,
        "config_hash": replay.config_hash,
        "task_ids": replay.task_ids,
        "task_revisions": replay.task_revisions,
        "configuration_ids": replay.configuration_ids,
        "configuration_digests": replay.configuration_digests,
        "workspace_fingerprint": replay.workspace_fingerprint,
        "guardrails_digest": replay.guardrails_digest,
        "max_concurrency": replay.max_concurrency,
        "setup_commands_digest": snapshot.setup_commands_digest,
    }
    if has_subjects:
        # Derived from the snapshot's subject evidence; old projects without
        # any subject keep the exact previous replay digest (spec §6).
        replay_digest_input["subject_digests"] = subject_digests
    replay.digest = canonical_digest(replay_digest_input)

    return RunPlan(
        run_id=run_id,
        project_name=config.project_name,
        created_at=created_at,
        output_dir=config.output_dir,
        guardrails=guardrails,
        trace=config.trace,
        judge=config.judge,
        cells=cells,
        config_hash=config.config_hash,
        migration_warnings=config.migration_warnings,
        same_start_snapshot=snapshot,
        replay_canonical=replay,
        configuration_roles={configuration.id: configuration.role for configuration in config.configurations},
        evaluation_contract=config.evaluation.model_copy(deep=True),
        denominator_policy=config.evaluation.denominator_policy,
        derived_argv=derived_argv,
    )


def derive_column_argv(
    configurations: Sequence[ConfigurationSpec], redactor: Redactor
) -> dict[str, list[str]]:
    """Redacted derived argv per harness-derived column (custom columns omitted).

    Shared by the plan (``RunPlan.derived_argv``) and the configuration
    preview, so both show exactly the same argv.
    """
    return {
        configuration.id: [redactor.redact(part) for part in configuration.agent.command]
        for configuration in configurations
        if is_derived(configuration.harness)
    }


def describe_columns(
    configurations: Sequence[ConfigurationSpec], derived_argv: dict[str, list[str]]
) -> list[dict[str, object]]:
    """Per-column component fields shared by ``validate`` and the preview.

    ``argv`` is the redacted derived argv, or ``None`` for argv-style / custom
    columns (their argv is the authored ``agent.command``).
    """
    return [
        {
            "id": configuration.id,
            "harness": configuration.harness or "custom",
            "model": configuration.model,
            "params": configuration.effective_params(),
            "argv": derived_argv.get(configuration.id),
        }
        for configuration in configurations
    ]


def plan_warnings(config: ProjectConfigV2, plan: RunPlan | None) -> list[str]:
    """Migration warnings plus the snapshot caveats, as ``validate`` prints them."""
    caveats = plan.same_start_snapshot.caveats if plan is not None and plan.same_start_snapshot else []
    return config.migration_warnings + caveats


def _check_harness_components(config: ProjectConfigV2) -> None:
    """Plan-time checks on harness-derived columns, before any plan exists.

    * the subject kind must be one the harness supports (never silently
      ignored, spec 3.2.4);
    * ``model`` / ``params`` must not carry a declared secret value: they end
      up in the argv, the plan and the manifest. Only the declared name is
      reported.
    """
    redactor = build_subject_redactor(config.configurations)
    for configuration in config.configurations:
        if not is_derived(configuration.harness):
            _check_custom_subject_file(configuration)
            continue
        harness = get_harness(configuration.harness)
        subject = configuration.subject
        if subject is not None and subject.kind.value not in harness.supported_subject_kinds:
            raise ConfigError(
                f"configuration '{configuration.id}': harness {harness.id} does not support "
                f"subject kind '{subject.kind.value}'",
                reason="unsupported_subject_kind",
            )
        leaked = find_declared_secrets(
            {"model": configuration.model, "params": configuration.params}, secrets=redactor.values,
        )
        if leaked:
            raise ConfigError(
                f"configuration '{configuration.id}': model/params contain the value of declared "
                f"secret(s) {', '.join(sorted(leaked))}; reference secrets via required_secrets instead",
                reason="declared_secret_in_component",
            )


def _check_custom_subject_file(configuration: ConfigurationSpec) -> None:
    """``{subject_file}`` in an explicit custom column needs a prompt subject.

    The placeholder is only ever replaced for a staged ``prompt`` subject; any
    other column would hand the program the literal text. An argv-style column
    (no ``harness``) is left as it always was.
    """
    if configuration.harness != CUSTOM_HARNESS:
        return
    if SUBJECT_FILE_PLACEHOLDER not in configuration.agent.command:
        return
    subject = configuration.subject
    if subject is not None and subject.kind.value == "prompt" and configuration.mount is not None \
            and configuration.mount.prompt is not None:
        return
    raise ConfigError(
        f"configuration '{configuration.id}': agent.command uses {SUBJECT_FILE_PLACEHOLDER} but the column "
        "does not declare a prompt subject with a mount.prompt rule",
        reason="subject_file_without_prompt",
        field="agent.command",
    )


NO_COST_SOURCE_WARNING = (
    "evaluation.budget.budget_usd is set but no column has a cost source "
    "(no harness reports its own cost and Langfuse is not configured); "
    "the budget will not take effect"
)


def _budget_warnings(config: ProjectConfigV2) -> list[str]:
    """Warn when a budget is set but nothing can ever report a cost.

    A cost source is a column whose harness declares ``cost_self_report`` or a
    configured Langfuse trace provider. Fixed text; the run proceeds.
    """
    if config.evaluation.budget_limit_usd is None:
        return []
    if any(get_harness(configuration.harness or CUSTOM_HARNESS).cost_self_report for configuration in config.configurations):
        return []
    if config.trace.enabled and config.trace.provider == "langfuse" and langfuse_credentials_configured():
        return []
    return [NO_COST_SOURCE_WARNING]


def _harness_warnings(config: ProjectConfigV2, environments: PlanEnvironments, redactor) -> list[str]:
    """Warnings for harness-derived columns that are allowed but risky.

    Judged per column against that column's own effective environment.
    """
    warnings: list[str] = []
    for configuration in config.configurations:
        levels = {env.isolation_level for env in environments[configuration.id].values()}
        logical = IsolationLevel.logical in levels
        if configuration.harness == "codex-cli":
            # Fixed text (GRO-1295): the isolated homes affect every tool the
            # agent runs, identically for all columns.
            warnings.append(f"[configuration={configuration.id}] {ISOLATION_CAVEAT}")
        if configuration.harness != "claude-code":
            continue
        if "Bash" in configuration.effective_params()["allowed_tools"] and logical:
            warnings.append(redactor.redact(
                f"[configuration={configuration.id}] params.allowed_tools includes Bash while a task "
                "uses isolation_level logical; shell commands run unsandboxed on this machine"
            ))
    return warnings


def _reject_duplicate_task_ids(tasks: Sequence[TaskSpec], config: ProjectConfigV2) -> None:
    """Refuse a plan in which one task id appears more than once.

    A repeated task file (or two files declaring the same id) would double
    every cell of that task, weighting it twice in aggregation and decisions
    and doubling agent cost. Only task ids are reported, never file content;
    explicit repetition stays a per-configuration ``repetitions`` setting.
    """
    seen: set[str] = set()
    duplicates: list[str] = []
    for task in tasks:
        if task.id in seen and task.id not in duplicates:
            duplicates.append(task.id)
        seen.add(task.id)
    if duplicates:
        # A task id is user-authored text: scrub declared secret values
        # (environment and agent.env) before it can surface in any output.
        message = (
            "duplicate task id in one run: " + ", ".join(duplicates)
            + "; list each task once (use repetitions to run a task more than once)"
        )
        raise ConfigError(
            build_subject_redactor(config.configurations).redact(message),
            reason="duplicate_task_id",
        )


def _reject_declared_subject_secrets(config: ProjectConfigV2) -> None:
    """Refuse a subject declaration that contains a declared secret value.

    Runs before the plan is built so no artifact (plan, run.json, workspace)
    ever carries the raw declaration; only the declared secret *names* are
    reported, never the values.
    """
    declarations = [
        configuration.subject.model_dump()
        for configuration in config.configurations
        if configuration.subject is not None
    ]
    # The mount targets of a custom column are authored paths that end up in
    # the plan and the evidence too (GRO-1296).
    declarations += [
        configuration.mount.canonical()
        for configuration in config.configurations
        if configuration.mount is not None
    ]
    if not declarations:
        return
    # Both secret sources count: process environment and the inline
    # MICRO_EVAL_SECRET_* values declared in any column's agent.env (the
    # same table the subject redactor uses; review round 6, finding 2).
    leaked = find_declared_secrets(
        declarations, secrets=build_subject_redactor(config.configurations).values
    )
    if leaked:
        names = ", ".join(sorted(leaked))
        raise ConfigError(
            "subject declaration contains the value of declared secret(s) "
            f"{names}; reference secrets via required_secrets instead",
            reason="declared_secret_in_subject",
        )


def plan_summary(plan: RunPlan) -> dict[str, object]:
    """Return a compact machine-readable plan summary."""
    return {
        "run_id": plan.run_id,
        "project_name": plan.project_name,
        "cell_count": len(plan.cells),
        "max_concurrency": plan.guardrails.max_concurrency,
        "tasks": sorted({cell.task.id for cell in plan.cells}),
        "configurations": sorted({cell.configuration.id for cell in plan.cells}),
        "replay_digest": plan.replay_canonical.digest if plan.replay_canonical else None,
    }


def compact_now() -> str:
    """Expose compact timestamp for tests and CLI display."""
    return compact_timestamp()


def build_workspace_plan(
    workspace: Path | str,
    *,
    strict_paths: bool = False,
    max_concurrency: int | None = None,
    subject_roots: Sequence[SubjectRoot] | None = None,
) -> RunPlan:
    """Load ``<workspace>/eval.yaml`` plus its tasks and expand the RunPlan.

    Shared by the ``build-plan`` CLI and the Team Server enqueue path so both
    read the configuration through the same (optionally strict) loader.
    Raises :class:`ConfigError` for every load-time failure, including a
    workspace with no tasks.
    """
    workspace = Path(workspace)
    config_path = workspace / "eval.yaml"
    if not config_path.exists():
        raise ConfigError("eval.yaml not found in workspace")
    project = load_config(config_path, strict_paths=strict_paths)
    tasks = load_task_paths(config_path, project, strict_paths=strict_paths)
    if not tasks:
        raise ConfigError("no tasks found")
    return build_run_plan(
        project, tasks, max_concurrency=max_concurrency, project_root=workspace,
        subject_roots=subject_roots,
    )
