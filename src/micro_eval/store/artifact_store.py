"""Artifact persistence and manifest indexing."""

from __future__ import annotations

import json
import stat
import uuid
from collections.abc import Iterable
from pathlib import Path

from micro_eval.engine.adapter import Redactor
from micro_eval.engine.change_manifest import WorkspaceChanges
from micro_eval.evaluation.file_scope_checks import safe_path_text
from micro_eval.models.artifact import ArtifactRef, EvidenceItem, Manifest, TraceRef
from micro_eval.models.environment import WorkspaceObservation
from micro_eval.models.ids import looks_binary, safe_path_segment, sha256_bytes


class ArtifactStore:
    """Write artifacts under one canonical run directory."""

    def __init__(self, run_dir: Path, *, artifact_cap_bytes: int = 50 * 1024 * 1024):
        self.run_dir = run_dir
        self.artifact_cap_bytes = artifact_cap_bytes
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.run_dir / "manifest.json"
        self.manifest = self._load_manifest()

    def cell_dir(self, cell_id: str) -> Path:
        """Return the canonical cell directory."""
        path = self.run_dir / "cells" / safe_path_segment(cell_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def write_text(self, cell_id: str, kind: str, filename: str, text: str) -> ArtifactRef:
        """Persist a text artifact and update manifest."""
        path = self.cell_dir(cell_id) / filename
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        tmp.write_text(text)
        tmp.replace(path)
        return self.index_file(cell_id, kind, path)

    def persist_harness_output(self, cell_id: str, text: str) -> ArtifactRef:
        """Persist the redacted raw harness JSON as ``harness-output.json``.

        A document over the artifact cap is never stored as a prefix (that
        would be invalid JSON): the file is left empty and the manifest entry
        carries ``warning=skipped_oversized``.
        """
        warning: str | None = None
        if len(text.encode()) > self.artifact_cap_bytes:
            text = ""
            warning = "skipped_oversized"
        artifact = self.write_text(cell_id, "harness_output", "harness-output.json", text)
        if warning:
            artifact.warning = warning
            self._upsert_artifact(artifact)
        return artifact

    def persist_workspace_observation(
        self,
        cell_id: str,
        observation: WorkspaceObservation,
        redactor: Redactor,
    ) -> tuple[ArtifactRef, ...]:
        """Persist a redacted, bounded workspace observation.

        The provider returns only raw facts. This boundary owns redaction,
        artifact caps, durable paths, and manifest references.
        """
        warnings = list(observation.warnings)
        if observation.diff_truncated:
            warnings.append("diff_truncated")
        if observation.diff_text is None and not warnings:
            return ()

        text = redactor.redact(observation.diff_text or "")
        encoded = text.encode()
        if len(encoded) > self.artifact_cap_bytes:
            # Do not persist an over-cap prefix: it could contain an
            # unbounded or incompletely redacted payload.
            text = ""
            warnings.append("skipped_oversized")
        warning = ";".join(dict.fromkeys(warnings)) or None
        artifact = self.write_text(cell_id, "diff", "workspace.diff", text)
        if warning:
            artifact.warning = warning
            self._upsert_artifact(artifact)
        return (artifact,)

    def persist_workspace_changes(
        self,
        cell_id: str,
        changes: WorkspaceChanges,
        redactor: Redactor,
    ) -> ArtifactRef:
        """Persist the redacted change list as ``workspace-changes.json``.

        Only path, change kind and sizes are written; digests and file content
        never reach this boundary. Paths pass through the redactor. An
        over-cap payload is replaced by an empty, ``truncated`` list rather
        than a partial prefix.
        """
        records = [
            {
                "path": safe_path_text(change.path, redactor),
                "change": change.change,
                "size_before": change.size_before,
                "size_after": change.size_after,
            }
            for change in changes.changes
        ]
        payload = {
            "changes": records,
            "entries_scanned": changes.entries_scanned,
            "truncated": False,
        }
        text = json.dumps(payload, indent=2, ensure_ascii=True)
        warning: str | None = None
        if len(text.encode()) > self.artifact_cap_bytes:
            payload = {"changes": [], "entries_scanned": changes.entries_scanned, "truncated": True}
            text = json.dumps(payload, indent=2, ensure_ascii=True)
            warning = "skipped_oversized"
            if len(text.encode()) > self.artifact_cap_bytes:
                text = ""
        filename = "workspace-changes.json"
        if (self.cell_dir(cell_id) / filename).exists() or (self.cell_dir(cell_id) / filename).is_symlink():
            # A directory-mode agent already exported a file with this name;
            # never overwrite it.
            filename = f"workspace-changes.{uuid.uuid4().hex[:8]}.json"
        artifact = self.write_text(cell_id, "file_changes", filename, text)
        if warning:
            artifact.warning = warning
            self._upsert_artifact(artifact)
        return artifact

    def index_file(self, cell_id: str, kind: str, path: Path) -> ArtifactRef:
        """Add an existing file to the manifest."""
        file_stat = path.lstat()
        if path.is_symlink() or not stat.S_ISREG(file_stat.st_mode) or file_stat.st_nlink > 1:
            path.unlink(missing_ok=True)
            artifact = ArtifactRef(
                artifact_id=f"{cell_id}::{kind}::skipped-{sha256_bytes(str(path).encode())[:12]}",
                kind=kind,
                path=str(path.relative_to(self.run_dir)),
                sha256="",
                size_bytes=0,
                media_type="application/octet-stream",
                redacted=False,
                warning="linked_artifact_skipped",
            )
            self._upsert_artifact(artifact)
            return artifact
        if file_stat.st_size > self.artifact_cap_bytes:
            artifact = ArtifactRef(
                artifact_id=f"{cell_id}::{kind}::skipped-{sha256_bytes(str(path).encode())[:12]}",
                kind=kind,
                path=str(path.relative_to(self.run_dir)),
                sha256="",
                size_bytes=file_stat.st_size,
                media_type="application/octet-stream",
                redacted=False,
                warning="skipped_oversized",
            )
            self._upsert_artifact(artifact)
            return artifact
        data = path.read_bytes()
        digest = sha256_bytes(data)
        warnings: list[str] = []
        is_binary = looks_binary(data)
        if is_binary:
            warnings.append("binary_redaction_skipped")
        artifact = ArtifactRef(
            artifact_id=f"{cell_id}::{kind}::{digest[:12]}",
            kind=kind,
            path=str(path.relative_to(self.run_dir)),
            sha256=digest,
            size_bytes=len(data),
            media_type="application/octet-stream" if is_binary else "text/plain",
            redacted=not is_binary,
            warning=";".join(warnings) if warnings else None,
        )
        self._upsert_artifact(artifact)
        return artifact

    def index_existing_outputs(
        self,
        cell_id: str,
        *,
        exclude_names: set[str] | None = None,
        include_paths: Iterable[str | Path] | None = None,
    ) -> list[ArtifactRef]:
        """Index output files already written by directory-mode agents."""
        excluded = exclude_names or set()
        artifacts: list[ArtifactRef] = []
        root = self.cell_dir(cell_id)
        root_real = root.resolve()
        included: set[Path] | None = None
        if include_paths is not None:
            included = set()
            for raw_path in include_paths:
                candidate = Path(raw_path)
                if not candidate.is_absolute():
                    candidate = root / candidate
                candidate = candidate.absolute()
                if _is_relative_to(candidate, root_real):
                    included.add(candidate)
        for path in sorted(root.rglob("*")):
            if path.name in excluded:
                continue
            if included is not None and path.absolute() not in included:
                continue
            if path.is_symlink() or not path.is_file():
                continue
            if path.name in {"result.json", "evaluation.json"}:
                continue
            try:
                file_stat = path.lstat()
                real_path = path.resolve(strict=True)
            except OSError:
                continue
            if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_nlink > 1 or not _is_relative_to(real_path, root_real):
                path.unlink(missing_ok=True)
                continue
            artifacts.append(self.index_file(cell_id, "file", path))
        return artifacts

    def add_evidence(self, evidence: EvidenceItem) -> EvidenceItem:
        """Add structured evidence and update manifest."""
        existing = [item for item in self.manifest.evidence if item.evidence_id != evidence.evidence_id]
        self.manifest.evidence = existing + [evidence]
        self.save()
        return evidence

    def add_trace(self, trace: TraceRef) -> TraceRef:
        """Add a normalized trace reference and update manifest."""
        existing = [
            item
            for item in self.manifest.traces
            if not (item.trace_id == trace.trace_id and item.provider == trace.provider)
        ]
        self.manifest.traces = existing + [trace]
        self.save()
        return trace

    def save(self) -> None:
        """Write manifest.json."""
        self.manifest_path.write_text(self.manifest.model_dump_json(indent=2))

    def _load_manifest(self) -> Manifest:
        if self.manifest_path.exists():
            return Manifest.model_validate_json(self.manifest_path.read_text())
        run_id = self.run_dir.name
        manifest = Manifest(run_id=run_id)
        self.manifest_path.write_text(manifest.model_dump_json(indent=2))
        return manifest

    def _upsert_artifact(self, artifact: ArtifactRef) -> None:
        existing = [item for item in self.manifest.artifacts if item.artifact_id != artifact.artifact_id]
        self.manifest.artifacts = existing + [artifact]
        self.save()


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False
