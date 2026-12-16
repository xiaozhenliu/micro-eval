"""Security negative tests for server mode."""

import re

import pytest

from micro_eval.engine.subjects import SubjectRoot
from micro_eval.server.queue import QueueDB
from micro_eval.server.workspace import WorkspaceManager


@pytest.fixture
def data_root(tmp_path):
    root = tmp_path / ".micro-eval-server"
    root.mkdir()
    (root / "workspaces").mkdir()
    return root


class TestPathTraversal:
    def test_dot_dot(self, data_root):
        mgr = WorkspaceManager(data_root)
        assert mgr.resolve_path("ws-../../../etc") is None

    def test_null_byte(self, data_root):
        mgr = WorkspaceManager(data_root)
        assert mgr.resolve_path("ws-\x00-exploit") is None

    def test_invalid_format(self, data_root):
        mgr = WorkspaceManager(data_root)
        assert mgr.resolve_path("not-a-workspace-id") is None


class TestMemberNameValidation:
    def test_valid_names(self):
        pattern = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
        assert pattern.match("alice")
        assert pattern.match("Bob.Smith")
        assert pattern.match("user-123")
        assert pattern.match("a_b.c-d")

    def test_invalid_names(self):
        pattern = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
        assert not pattern.match("")
        assert not pattern.match("a" * 65)
        assert not pattern.match("alice; rm -rf /")
        assert not pattern.match("alice<script>")
        assert not pattern.match("alice bob")


class TestWorkspaceQueueInterlock:
    def test_delete_with_pending_job_blocked(self, data_root):
        mgr = WorkspaceManager(data_root)
        meta = mgr.create(name="test", owner="alice")
        db = QueueDB(data_root / "queue.db")
        db.enqueue(meta.workspace_id, "alice", '{"run_id": "r1"}')
        assert db.has_pending_jobs(meta.workspace_id)
        db.close()

    def test_no_pending_jobs_allows_delete(self, data_root):
        mgr = WorkspaceManager(data_root)
        meta = mgr.create(name="test", owner="alice")
        db = QueueDB(data_root / "queue.db")
        assert not db.has_pending_jobs(meta.workspace_id)
        assert mgr.delete(meta.workspace_id)
        db.close()


class TestSubjectRootBoundaries:
    """GRO-1063: subjects stay inside explicitly registered server roots."""

    def test_root_overlapping_the_data_root_is_refused(self, data_root):
        from micro_eval.server.subject_roots import ensure_roots_away_from_data_root

        inside = data_root / "workspaces"
        with pytest.raises(ValueError):
            ensure_roots_away_from_data_root(
                [SubjectRoot("sneaky", inside.resolve())], data_root
            )

    def test_symlink_escape_inside_a_root_is_refused_at_plan_time(self, data_root, tmp_path):
        from micro_eval.server.enqueue import EnqueueRefused, preview_workspace_run
        from micro_eval.server.subject_roots import (
            subject_roots_setting_from_flags,
            write_subject_roots_setting,
        )

        external = tmp_path / "external"
        external.mkdir()
        (external / "marker-skill").mkdir()
        (external / "marker-skill" / "SKILL.md").write_text("---\n---\nbody\n")
        skills = tmp_path / "team-skills"
        skills.mkdir()
        (skills / "marker-skill").symlink_to(
            external / "marker-skill", target_is_directory=True
        )
        write_subject_roots_setting(
            data_root / "server.json",
            subject_roots_setting_from_flags([f"team={skills}"]),
        )
        manager = WorkspaceManager(data_root)
        meta = manager.create(name="escape", owner="alice")
        ws_dir = data_root / "workspaces" / meta.workspace_id
        (ws_dir / "tasks").mkdir()
        (ws_dir / "tasks" / "t.yaml").write_text('id: t\nname: T\ninput_payload: "x"\n')
        (ws_dir / "eval.yaml").write_text(
            "project_name: x\n"
            "output_dir: .micro-eval/runs\n"
            "configurations:\n"
            "  - id: a\n"
            "    name: a\n"
            "    agent: {name: a, command: [cat]}\n"
            "    subject: {kind: skill, root: team, path: marker-skill}\n"
        )
        with pytest.raises(EnqueueRefused) as excinfo:
            preview_workspace_run(manager, meta.workspace_id)
        assert excinfo.value.kind == "plan_build_failed"
        assert str(external) not in str(excinfo.value.payload)
