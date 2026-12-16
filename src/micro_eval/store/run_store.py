"""Canonical run store for local JSON data."""

from __future__ import annotations

import json
import os
import stat
import uuid
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from micro_eval.models.artifact import ArtifactRef, EvidenceItem
from micro_eval.models.decision import DecisionReport
from micro_eval.models.evaluation import EvaluationResult
from micro_eval.models.ids import safe_path_segment
from micro_eval.models.run import CellResult, RunPlan, RunRecord, RunStatus, StopReason
from micro_eval.decision.drift import changed_dimensions, dimension_drift_caveat
from micro_eval.decision.summary import build_decision

if TYPE_CHECKING:
    from micro_eval.engine.cell_lifecycle import FinalizedCell

# Annotation (human evaluation / pairwise vote) only accepts terminal runs so
# a worker's running-write can never be clobbered by an annotation (plan 3.12).
TERMINAL_RUN_STATUSES = frozenset(
    {RunStatus.completed, RunStatus.partial, RunStatus.cancelled, RunStatus.failed}
)

# Upper bound for anchored reads of run.json / manifest.json / cell
# projections. Real runs are a few MiB; anything larger is refused rather
# than parsed (review round 4, findings 3-4).
RUN_FILE_CAP_BYTES = 64 * 1024 * 1024


class RunStoreError(Exception):
    """Raised when run store operations fail.

    ``reason`` distinguishes machine-readable causes (currently
    "run_not_found" vs the default "internal") so callers can map structured
    errors without parsing messages.
    """

    def __init__(self, message: str, *, reason: str = "internal") -> None:
        super().__init__(message)
        self.reason = reason


class RunStore:
    """Read and write canonical .micro-eval/runs data."""

    def __init__(self, project_root: Path | str):
        self.project_root = Path(project_root)

    def run_dir(self, run_id: str, output_dir: str = ".micro-eval/runs") -> Path:
        """Return the canonical run directory without resolving symlinks.

        Resolving the whole path would silently absorb a run directory that
        was swapped for a symlink to another run inside the project: every
        later O_NOFOLLOW anchor would then only see the target's real path
        and the CLI could read and vote on the target under the swapped id
        (review round 4, finding 4). Lexical validation plus per-segment
        openat anchoring (``_read_under_run_dir`` / ``_atomic_write_text``)
        keeps the swapped directory itself unreachable.
        """
        root = self.project_root.resolve()
        output = Path(output_dir)
        if output.is_absolute() or any(part == ".." for part in output.parts):
            raise RunStoreError("output_dir must stay inside the project root")
        if (
            not run_id
            or run_id in {".", ".."}
            or "/" in run_id
            or "\\" in run_id
        ):
            raise RunStoreError("run id must be a single safe path segment")
        return root / output / run_id

    def _anchor_run_dir_fd(self, output_dir: str, run_id: str) -> int:
        """Open the run directory by walking O_NOFOLLOW segments from the root."""
        root = self.project_root.resolve()
        output = Path(output_dir)
        if output.is_absolute() or any(part == ".." for part in output.parts):
            raise RunStoreError("output_dir must stay inside the project root")
        segments = [*output.parts, run_id]
        if any(
            not segment or segment in {".", ".."} or "/" in segment or "\\" in segment
            for segment in segments
        ):
            raise RunStoreError("run directory path has an unsafe segment")
        fd = os.open(root, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            for segment in segments:
                next_fd = os.open(
                    segment, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=fd
                )
                os.close(fd)
                fd = next_fd
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _read_under_run_dir(
        self,
        run_id: str,
        output_dir: str,
        parts: Sequence[str],
        cap_bytes: int,
        *,
        enforce_size: bool = True,
    ) -> bytes | None:
        """Bounded, fully anchored read of a file below the run directory.

        Every segment from the project root down to the file is opened with
        ``O_NOFOLLOW`` (directory segments additionally ``O_DIRECTORY``), and
        the final fd must be a regular file with a single hard link. Returns
        None for missing, swapped, multi-linked or oversized files — callers
        decide how to fail closed. ``enforce_size=False`` skips the st_size
        pre-check for display reads that legitimately truncate at the cap
        (the read itself stays bounded either way).
        """
        if cap_bytes < 0:
            raise ValueError("cap_bytes cannot be negative")
        if not parts or any(
            not part or part in {".", ".."} or "/" in part or "\\" in part for part in parts
        ):
            return None
        try:
            dir_fd = self._anchor_run_dir_fd(output_dir, run_id)
        except OSError:
            return None
        try:
            fd = _open_relative_no_follow(dir_fd, parts)
        except OSError:
            os.close(dir_fd)
            return None
        else:
            os.close(dir_fd)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return None
            if enforce_size and info.st_size > cap_bytes:
                return None
            data = os.read(fd, cap_bytes + 1)
            if enforce_size and len(data) > cap_bytes:
                return None
            return data
        finally:
            os.close(fd)

    def init_run(self, plan: RunPlan) -> RunRecord:
        """Create run directory and initial run.json."""
        run_dir = self.run_dir(plan.run_id, plan.output_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        record = RunRecord(
            id=plan.run_id,
            project_name=plan.project_name,
            status=RunStatus.running,
            created_at=plan.created_at,
            output_dir=plan.output_dir,
            config_hash=plan.config_hash,
            tasks=sorted({cell.task.id for cell in plan.cells}),
            configurations=sorted({cell.configuration.id for cell in plan.cells}),
            cells=[cell.cell_id for cell in plan.cells],
            migration_warnings=plan.migration_warnings,
            same_start_snapshot=plan.same_start_snapshot,
            replay_canonical=plan.replay_canonical,
            configuration_roles=dict(plan.configuration_roles),
            evaluation_contract=(
                plan.evaluation_contract.model_copy(deep=True)
                if plan.evaluation_contract is not None
                else None
            ),
            denominator_policy=plan.denominator_policy,
            owner=plan.owner,
            server_context=plan.server_context,
        )
        self.write_run(record)
        return record

    def _atomic_write_text(self, path: Path, text: str) -> None:
        """Commit ``text`` via same-directory temp file, fsync and replace.

        The commit point is the ``replace``; before it the previous content
        survives untouched, after it the new content is fully present (plan
        3.12.3). Every directory segment between the project root and the
        target's parent is opened with ``O_NOFOLLOW`` (creating missing
        directories with ``mkdirat`` semantics first), and the temp file is
        created and replaced relative to that anchored fd: a ``cells/<cell>``
        directory swapped for a symlink can no longer redirect the write
        outside the run directory (plan 3.12.6; review round 3, finding 4).
        """
        root = self.project_root.resolve()
        try:
            parts = path.relative_to(root).parts
        except ValueError as exc:
            raise RunStoreError("refusing to write outside the project root") from exc
        if not parts or ".." in parts:
            raise RunStoreError("refusing to write through a non-canonical path")
        name = parts[-1]
        if not name or name in {".", ".."} or "/" in name or "\\" in name:
            raise RunStoreError("refusing to write to an unsafe file name")
        dir_fd = os.open(root, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            for segment in parts[:-1]:
                if not segment or segment in {".", ".."} or "/" in segment or "\\" in segment:
                    raise RunStoreError("refusing to traverse an unsafe path segment")
                try:
                    os.mkdir(segment, 0o755, dir_fd=dir_fd)
                except FileExistsError:
                    pass
                next_fd = os.open(
                    segment, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=dir_fd
                )
                os.close(dir_fd)
                dir_fd = next_fd
            tmp_name = f".{name}.{uuid.uuid4().hex}.tmp"
            fd = os.open(
                tmp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644,
                dir_fd=dir_fd,
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(text)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            except BaseException:
                try:
                    os.unlink(tmp_name, dir_fd=dir_fd)
                except OSError:
                    pass
                raise
        finally:
            os.close(dir_fd)

    def atomic_write_text(self, path: Path, text: str) -> None:
        """Public wrapper so sibling modules share the anchored commit path."""
        self._atomic_write_text(path, text)

    def write_run(self, record: RunRecord) -> None:
        """Persist run.json and the Phase 2 decision.json projection."""
        run_dir = self.run_dir(record.id, record.output_dir)
        run_path = run_dir / "run.json"
        existing_data = self._read_under_run_dir(
            record.id, record.output_dir, ["run.json"], RUN_FILE_CAP_BYTES
        )
        if existing_data is not None:
            existing = RunRecord.model_validate_json(existing_data)
            if existing.owner != record.owner or existing.server_context != record.server_context:
                raise RunStoreError("run owner and server_context are immutable after initialization")
        elif _path_occupied(run_path):
            # run.json exists but cannot be anchored (swapped for a link or
            # unreadable): refuse to overwrite instead of skipping the
            # immutability check (review round 4, finding 4).
            raise RunStoreError("run.json is unreadable; refusing to overwrite it")
        self._atomic_write_text(run_path, record.model_dump_json(indent=2))
        if record.decision is not None:
            self.write_decision(record)

    def write_decision(self, record: RunRecord) -> None:
        """Persist decision.json beside run.json when a decision exists."""
        if record.decision is None:
            return
        decision_path = self.run_dir(record.id, record.output_dir) / "decision.json"
        self._atomic_write_text(decision_path, record.decision.model_dump_json(indent=2))

    def read_run(self, run_id: str, output_dir: str = ".micro-eval/runs") -> RunRecord:
        """Read canonical run.json, preferring its embedded decision.

        run.json is the atomic commit boundary for annotations; decision.json
        is a rebuildable projection. A stale sibling decision.json must never
        overwrite a freshly committed embedded decision (plan 3.12.5); the
        sibling is only consulted for old runs that predate the embedded
        decision field.
        """
        run_data = self._read_under_run_dir(run_id, output_dir, ["run.json"], RUN_FILE_CAP_BYTES)
        if run_data is None:
            # Missing and anchored-refused are both "unreadable as this id":
            # a run directory swapped for a symlink to another run must not
            # be readable under the swapped id (review round 4, finding 4).
            raise RunStoreError(f"Run not found: {run_id}", reason="run_not_found")
        record = RunRecord.model_validate_json(run_data)
        if record.id != run_id:
            # A plain copy of another run's directory (no symlink needed)
            # must not be readable — let alone votable — under the copied id:
            # treat a mismatching embedded id as unreadable (review round 5,
            # finding 1).
            raise RunStoreError(f"Run not found: {run_id}", reason="run_not_found")
        if record.decision is None:
            decision_data = self._read_under_run_dir(
                run_id, output_dir, ["decision.json"], RUN_FILE_CAP_BYTES
            )
            if decision_data is not None:
                record.decision = DecisionReport.model_validate_json(decision_data)
                record.mark_legacy_comparability()
        return record

    def append_cell_result(self, record: RunRecord, result: CellResult) -> RunRecord:
        """Persist one cell result and update run.json."""
        cell_dir = self.run_dir(record.id, record.output_dir) / "cells" / safe_path_segment(result.cell_id)
        cell_dir.mkdir(parents=True, exist_ok=True)
        (cell_dir / "result.json").write_text(result.model_dump_json(indent=2))
        record.results = [item for item in record.results if item.cell_id != result.cell_id] + [result]
        self.write_run(record)
        return record

    def commit_cell(self, record: RunRecord, finalized: "FinalizedCell") -> RunRecord:
        """Commit one fully finalized cell and its canonical evaluations.

        CellLifecycle owns ordering and produces stable in-memory facts only;
        this method owns the evaluation/result files and the RunRecord
        projection. The kernel therefore never needs to know the cell layout.
        """
        result = finalized.result
        cell_dir = self.run_dir(record.id, record.output_dir) / "cells" / safe_path_segment(result.cell_id)
        cell_dir.mkdir(parents=True, exist_ok=True)
        (cell_dir / "evaluation.json").write_text(
            json.dumps(
                [evaluation.model_dump(mode="json") for evaluation in finalized.evaluations],
                indent=2,
            )
        )
        (cell_dir / "result.json").write_text(result.model_dump_json(indent=2))

        record.results = [item for item in record.results if item.cell_id != result.cell_id] + [result]
        record.evaluations = [
            item for item in record.evaluations if item.cell_id != result.cell_id
        ] + list(finalized.evaluations)
        self.write_run(record)
        return record

    def append_evaluation(
        self,
        *,
        run_id: str,
        cell_id: str,
        evaluation: EvaluationResult,
        evidence: EvidenceItem | None = None,
        output_dir: str = ".micro-eval/runs",
    ) -> RunRecord:
        """Append one evaluation and recompute the persisted run decision."""
        return self.append_evaluations(
            run_id,
            [(evaluation, evidence)],
            output_dir=output_dir,
        )

    def append_evaluations(
        self,
        run_id: str,
        items: list[tuple[EvaluationResult, EvidenceItem | None]],
        output_dir: str = ".micro-eval/runs",
    ) -> RunRecord:
        """Append several evaluations as one annotation transaction."""
        return self.annotate_run(run_id, lambda _record: items, output_dir=output_dir)

    def annotate_run(
        self,
        run_id: str,
        build: Callable[[RunRecord], list[tuple[EvaluationResult, EvidenceItem | None]]],
        output_dir: str = ".micro-eval/runs",
    ) -> RunRecord:
        """Run one annotation transaction under the cross-process project lock.

        ``build`` receives the freshly read record (for duplicate-vote checks
        against the latest persisted state) and returns the evaluations to
        append. Everything after ``build`` — the in-memory merge, the decision
        recompute and the atomic run.json replace — happens inside the lock so
        concurrent annotations cannot lose updates (plan 3.12). Do not call
        this again from inside ``build``; the lock is not reentrant.
        """
        from micro_eval.config.editor import project_lock

        with project_lock(self.project_root):
            record = self.read_run(run_id, output_dir)
            if record.status not in TERMINAL_RUN_STATUSES:
                raise ValueError(
                    f"run is {record.status.value}; annotations require a terminal run"
                )
            try:
                items = build(record)
            except Exception:
                # The transaction is refused (e.g. already_voted), but an
                # earlier committed transaction may still have stale
                # projections — a same-vote retry must not return before the
                # lock repairs them, otherwise evaluation.json/result.json/
                # manifest/decision.json stay stale until an unrelated
                # annotation succeeds (plan 3.12.4-5; review rounds 3-4,
                # findings 3/1). The repair is idempotent and derives
                # everything from the committed RunRecord.
                self._rebuild_evaluation_projections(record, set())
                self.write_decision(record)
                raise
            self._merge_evaluations(record, items)
            record.decision = build_decision(record)
            # Commit point: run.json holds both votes or neither.
            self.write_run(record)
            self._rebuild_evaluation_projections(record, {evaluation.cell_id for evaluation, _ in items})
            self._index_to_sqlite(record)
            return record

    def _merge_evaluations(
        self,
        record: RunRecord,
        items: list[tuple[EvaluationResult, EvidenceItem | None]],
    ) -> None:
        known_cells = {result.cell_id for result in record.results}
        for evaluation, evidence in items:
            if evaluation.cell_id not in known_cells:
                raise ValueError(f"cell not found in run: {evaluation.cell_id}")
            if evidence is not None:
                record.evidence = [
                    item for item in record.evidence if item.evidence_id != evidence.evidence_id
                ] + [evidence]
            record.evaluations = [
                item for item in record.evaluations if item.evaluation_id != evaluation.evaluation_id
            ] + [evaluation]
            for result in record.results:
                if result.cell_id != evaluation.cell_id:
                    continue
                if evaluation.evaluation_id not in result.evaluation_refs:
                    result.evaluation_refs.append(evaluation.evaluation_id)
                for evidence_id in evaluation.evidence_refs:
                    if evidence_id not in result.evidence_refs:
                        result.evidence_refs.append(evidence_id)
                if evaluation.evaluator_type == "human":
                    result.pass_fail = evaluation.pass_fail
                    result.score = evaluation.score

    def _rebuild_evaluation_projections(self, record: RunRecord, cell_ids: set[str]) -> None:
        """Rebuild per-cell evaluation/result projections and manifest evidence.

        All facts come from the committed RunRecord, never from a possibly
        stale cell file. Failures here are recoverable: the vote is already
        committed in run.json and the next locked read/write repairs the
        projections idempotently (plan 3.12.4). Cells whose evaluation.json
        OR result.json drifted from the record (a crash between the run.json
        commit and any projection write) are repaired alongside the affected
        ones, so a partial rebuild cannot leave result.json behind forever.
        """
        run_dir = self.run_dir(record.id, record.output_dir)
        evaluations_by_cell: dict[str, list[EvaluationResult]] = {}
        for evaluation in record.evaluations:
            evaluations_by_cell.setdefault(evaluation.cell_id, []).append(evaluation)
        results_by_cell = {result.cell_id: result for result in record.results}
        for cell_id in sorted(cell_ids | set(evaluations_by_cell) | set(results_by_cell)):
            expected_evaluations = evaluations_by_cell.get(cell_id, [])
            expected_result = results_by_cell.get(cell_id)
            if cell_id in cell_ids or self._cell_projection_desynced(
                record, run_dir, cell_id, expected_evaluations, expected_result
            ):
                cell_dir = run_dir / "cells" / safe_path_segment(cell_id)
                # Directories are created by the anchored atomic write; no
                # mkdir(parents=True) that could follow a swapped symlink.
                self._atomic_write_text(
                    cell_dir / "evaluation.json",
                    "[\n"
                    + ",\n".join(item.model_dump_json(indent=2) for item in expected_evaluations)
                    + "\n]",
                )
                if expected_result is not None:
                    self._atomic_write_text(
                        cell_dir / "result.json", expected_result.model_dump_json(indent=2)
                    )
        self._update_manifest_evidence(record, record.evidence)

    def _cell_projection_desynced(
        self,
        record: RunRecord,
        run_dir: Path,
        cell_id: str,
        expected: list[EvaluationResult],
        expected_result: CellResult | None,
    ) -> bool:
        """True when either cell projection disagrees with the record.

        Comparing evaluation ids alone would miss a crash between the
        evaluation.json and result.json writes: the ids would match while
        result.json still carries the pre-vote pass_fail/score/refs. Both
        files are therefore compared semantically against the record.
        """
        cell_dir = run_dir / "cells" / safe_path_segment(cell_id)
        eval_data = self._read_under_run_dir(
            record.id, record.output_dir,
            ["cells", safe_path_segment(cell_id), "evaluation.json"], RUN_FILE_CAP_BYTES,
        )
        if eval_data is None:
            # Missing and anchored-refused both mean "needs a rebuild".
            return True
        try:
            persisted = json.loads(eval_data)
        except ValueError:
            return True
        if not isinstance(persisted, list) or not all(isinstance(item, dict) for item in persisted):
            # Corrupt shapes (e.g. a bare {} or repeated records) must be
            # repaired, and must never crash the repair itself (review
            # round 5, finding 4).
            return True
        try:
            expected_payload = [item.model_dump(mode="json") for item in expected]
        except ValueError:
            return True
        if persisted != expected_payload:
            # Full-content comparison: same ids with wrong content (or
            # duplicates) still count as desynchronized.
            return True
        if expected_result is None:
            return False
        result_data = self._read_under_run_dir(
            record.id, record.output_dir,
            ["cells", safe_path_segment(cell_id), "result.json"], RUN_FILE_CAP_BYTES,
        )
        if result_data is None:
            return True
        try:
            persisted_result = json.loads(result_data)
            expected_result_payload = json.loads(expected_result.model_dump_json())
        except ValueError:
            return True
        if not isinstance(persisted_result, dict):
            return True
        return persisted_result != expected_result_payload

    def _update_manifest_evidence(self, record: RunRecord, evidence: list[EvidenceItem]) -> None:
        run_dir = self.run_dir(record.id, record.output_dir)
        manifest_path = run_dir / "manifest.json"
        from micro_eval.models.artifact import Manifest

        data = self._read_under_run_dir(
            record.id, record.output_dir, ["manifest.json"], RUN_FILE_CAP_BYTES
        )
        if data is None:
            if not _path_occupied(manifest_path):
                return  # no manifest projection to update yet
            # The manifest exists but cannot be anchored (swapped for a
            # symlink, multi-linked, oversized): reading another run's
            # manifest and merging it back would cross-contaminate runs, so
            # fail closed instead (review round 4, finding 3).
            raise RunStoreError("manifest.json is unreadable; refusing to merge evidence")
        try:
            manifest = Manifest.model_validate_json(data)
        except ValueError as exc:
            raise RunStoreError(
                "manifest.json is unreadable; refusing to merge evidence"
            ) from exc
        merged = list(manifest.evidence)
        for item in evidence:
            merged = [existing for existing in merged if existing.evidence_id != item.evidence_id]
            merged.append(item)
        manifest.evidence = merged
        self._atomic_write_text(manifest_path, manifest.model_dump_json(indent=2))

    def blind_pairs_path(self, record: RunRecord) -> Path:
        """Return the blind-pairs session file path inside the run directory."""
        return self.run_dir(record.id, record.output_dir) / "blind-pairs.json"

    def read_run_dir_file(self, record: RunRecord, name: str, cap_bytes: int) -> bytes | None:
        """Bounded, symlink-safe read of one file directly inside the run dir.

        The file is opened through the run directory fd with ``O_NOFOLLOW``,
        must be a regular file with a single hard link, and may not exceed
        ``cap_bytes``. Returns None on any refusal (missing, swapped for a
        symlink, multi-linked, oversized) instead of following the attack.
        """
        if cap_bytes < 0:
            raise ValueError("cap_bytes cannot be negative")
        if not name or "/" in name or "\\" in name or name in {".", ".."}:
            return None
        return self._read_under_run_dir(record.id, record.output_dir, [name], cap_bytes)

    def read_text_artifact(
        self,
        record: RunRecord,
        artifact: ArtifactRef,
        cap_bytes: int,
        *,
        expected_cell_id: str,
    ) -> tuple[str, bool] | None:
        """Bounded, symlink-safe read of a text artifact recorded in the manifest.

        Every path segment is opened with ``O_NOFOLLOW`` relative to the run
        directory fd and the final fd must be a regular file with a single
        hard link (plan 3.12.6). Returns ``(text, page_truncated)`` or None
        when the artifact cannot be read safely.
        """
        if cap_bytes < 0:
            raise ValueError("cap_bytes cannot be negative")
        relative = artifact.path
        if not relative or relative.startswith("/") or "\\" in relative:
            return None
        parts = relative.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            return None
        # The manifest path must match the cell that references the artifact.
        expected_prefix = ("cells", safe_path_segment(expected_cell_id))
        if len(parts) < 3 or tuple(parts[:2]) != expected_prefix:
            return None
        data = self._read_under_run_dir(
            record.id, record.output_dir, parts, cap_bytes + 1, enforce_size=False
        )
        if data is None:
            return None
        truncated = len(data) > cap_bytes
        text = data[:cap_bytes].decode("utf-8", errors="ignore")
        return text, truncated

    def finalize_run(
        self,
        record: RunRecord,
        *,
        cancelled: bool = False,
        stop_reason: StopReason | None = None,
    ) -> RunRecord:
        """Persist a terminal run, retaining every completed cell on cancellation.

        ``stop_reason`` applies only to a run that ends ``partial``: a
        cancelled run stays ``cancelled`` (cancel wins) and a run whose cells
        all executed stays ``completed`` with no reason.
        """
        record.completed_at = datetime.now(timezone.utc).isoformat()
        record.stop_reason = None
        if cancelled:
            record.status = RunStatus.cancelled
        else:
            record.status = RunStatus.completed if len(record.results) == len(record.cells) else RunStatus.partial
            if record.status == RunStatus.partial:
                record.stop_reason = stop_reason
        record.decision = build_decision(record)
        self.write_run(record)
        self._index_to_sqlite(record)
        return record

    def fail_run(
        self,
        run_id: str,
        *,
        output_dir: str = ".micro-eval/runs",
        reason: str,
    ) -> RunRecord:
        """Persist a terminal failed state for an initialized run."""
        record = self.read_run(run_id, output_dir)
        record.status = RunStatus.failed
        record.completed_at = datetime.now(timezone.utc).isoformat()
        record.failure_reason = reason
        self.write_run(record)
        self._index_to_sqlite(record)
        return record

    def _index_to_sqlite(self, record: RunRecord) -> None:
        """Best-effort index to SQLite for trend queries."""
        try:
            from micro_eval.store.sqlite_store import SqliteStore

            store = SqliteStore(self.project_root)
            try:
                store.index_run(record)
            finally:
                store.close()
        except Exception:
            pass

    def list_runs(self, output_dir: str = ".micro-eval/runs") -> list[RunRecord | dict[str, Any]]:
        """List canonical runs, with legacy flat JSON fallback."""
        runs_dir = self.project_root / output_dir
        if not runs_dir.exists():
            return []
        runs: list[RunRecord | dict[str, Any]] = []
        for path in sorted(runs_dir.iterdir()):
            try:
                if path.is_dir():
                    # Anchored reads: a run directory swapped for a symlink
                    # (even to another run inside the project) yields no
                    # readable run.json under that id and is skipped.
                    run_data = self._read_under_run_dir(
                        path.name, output_dir, ["run.json"], RUN_FILE_CAP_BYTES
                    )
                    if run_data is None:
                        continue
                    record = RunRecord.model_validate_json(run_data)
                    if record.id != path.name:
                        # Directory copies impersonating another run id are
                        # skipped in listings too (review round 5, finding 1).
                        continue
                    if record.decision is None:
                        decision_data = self._read_under_run_dir(
                            path.name, output_dir, ["decision.json"], RUN_FILE_CAP_BYTES
                        )
                        if decision_data is not None:
                            record.decision = DecisionReport.model_validate_json(decision_data)
                    runs.append(record)
                # Legacy flat .json files at the runs root are ignored (GRO-194).
                # Only the canonical subdirectory layout (run-id/run.json) is
                # parsed to prevent loading arbitrary JSON files.
            except Exception:
                continue
        runs.sort(key=lambda item: _run_sort_key(item), reverse=True)
        return runs

    def configuration_drift_caveats(
        self, record: RunRecord, output_dir: str = ".micro-eval/runs"
    ) -> list[str]:
        """Caveats for columns whose content changed under a reused id (#2).

        A configuration id is the identity used to compare runs. For each
        column the current run is compared with the most recent prior run that
        used the same id:

        * both runs carry ``dimension_digests`` (GRO-1284): compare per
          dimension and name the changed dimensions; settings that belong to no
          dimension (repetitions, display names, roles) do not count;
        * otherwise (the prior run predates dimension digests): fall back to the
          whole-configuration digest, as before.

        Results across a change are not directly comparable, so we surface a
        cross-run comparability caveat rather than silently comparing.
        """
        snapshot = record.same_start_snapshot
        if snapshot is None:
            return []
        current_dims = snapshot.dimension_digests
        current_whole = snapshot.configuration_digests
        column_ids = [*current_dims, *(cid for cid in current_whole if cid not in current_dims)]
        if not column_ids:
            return []
        # list_runs returns newest-first; the current (unwritten) run is excluded.
        priors = [
            run
            for run in self.list_runs(output_dir)
            if isinstance(run, RunRecord) and run.id != record.id and run.same_start_snapshot
        ]
        caveats: list[str] = []
        for config_id in column_ids:
            for prior in priors:
                prior_snapshot = prior.same_start_snapshot
                assert prior_snapshot is not None  # filtered above
                prior_dims = prior_snapshot.dimension_digests.get(config_id)
                prior_whole = prior_snapshot.configuration_digests.get(config_id)
                if prior_dims is None and prior_whole is None:
                    continue
                # Most recent prior run with this id decides; older ones are not consulted.
                if prior_dims is not None and config_id in current_dims:
                    changes = changed_dimensions(prior_dims, current_dims[config_id])
                    if changes:
                        caveats.append(dimension_drift_caveat(config_id, prior.id, changes))
                elif prior_whole is not None and config_id in current_whole:
                    digest = current_whole[config_id]
                    if prior_whole != digest:
                        caveats.append(
                            f"configuration '{config_id}' content changed since run {prior.id} "
                            f"(digest {prior_whole[:8]}→{digest[:8]}); "
                            "results may not be comparable across runs"
                        )
                break
        return caveats

    def latest_run_id(self, output_dir: str = ".micro-eval/runs") -> str | None:
        """Return newest run id if any."""
        runs = self.list_runs(output_dir)
        if not runs:
            return None
        first = runs[0]
        if isinstance(first, RunRecord):
            return first.id
        return str(first.get("id"))


def _path_occupied(path: Path) -> bool:
    """True when anything (including a symlink) exists at path (no follow)."""
    try:
        os.lstat(path)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _open_relative_no_follow(dir_fd: int, parts: Sequence[str]) -> int:
    """Open ``parts`` below an already-anchored directory fd, refusing links."""
    fd = dir_fd
    opened = False
    try:
        for part in parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=fd)
            if opened:
                os.close(fd)
            fd = next_fd
            opened = True
        target = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
    except BaseException:
        if opened:
            os.close(fd)
        raise
    if opened:
        os.close(fd)
    return target


def _run_sort_key(item: RunRecord | dict[str, Any]) -> str:
    if isinstance(item, RunRecord):
        return item.created_at
    return str(item.get("timestamp") or item.get("created_at") or item.get("id") or "")
