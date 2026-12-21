"""Project-assigned node isolation helpers and admission policy."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from turnstone.core.node_project import (
    NodeProjectError,
    assigned_project_id_from_env,
    effective_create_project_id,
    eligible_node_ids,
    load_node_project_ids,
    node_accepts_project,
    node_project_id,
    require_node_project,
)


class TestMatchPolicy:
    def test_unassigned_accepts_any_workstream(self) -> None:
        assert node_accepts_project("", "") is True
        assert node_accepts_project("", "proj-a") is True

    def test_assigned_accepts_only_matching_project(self) -> None:
        assert node_accepts_project("proj-a", "proj-a") is True
        assert node_accepts_project("proj-a", "proj-b") is False
        assert node_accepts_project("proj-a", "") is False

    def test_require_raises_with_stable_code(self) -> None:
        with pytest.raises(NodeProjectError) as caught:
            require_node_project("proj-b", node_assignment="proj-a", node_id="node-1")
        assert caught.value.code == "wrong_project_node"
        assert caught.value.status_code == 409
        assert caught.value.as_dict()["node_id"] == "node-1"

    def test_env_assignment(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("TURNSTONE_PROJECT_ID", "  proj-a  ")
        assert assigned_project_id_from_env() == "proj-a"
        monkeypatch.delenv("TURNSTONE_PROJECT_ID")
        assert assigned_project_id_from_env() == ""


class TestMetadataDecode:
    def test_reads_json_encoded_row(self) -> None:
        rows = [{"key": "project_id", "value": json.dumps("proj-a"), "source": "auto"}]
        assert node_project_id(rows) == "proj-a"

    def test_load_assignments(self) -> None:
        storage = MagicMock()
        storage.get_all_node_metadata.return_value = {
            "node-a": [{"key": "project_id", "value": json.dumps("proj-a")}],
            "node-b": [{"key": "hostname", "value": json.dumps("b")}],
        }
        assert load_node_project_ids(storage) == {"node-a": "proj-a"}

    def test_load_assignments_requires_storage(self) -> None:
        from turnstone.core.node_project import NodeProjectReadError

        with pytest.raises(NodeProjectReadError):
            load_node_project_ids(None)

    def test_eligible_nodes(self) -> None:
        assignments = {"node-a": "proj-a", "node-b": "proj-b"}
        live = ["node-a", "node-b", "node-c"]
        assert eligible_node_ids("proj-a", live, assignments) == {"node-a", "node-c"}
        assert eligible_node_ids("", live, assignments) == {"node-c"}


class TestEffectiveCreateProject:
    def test_fork_uses_source_project(self) -> None:
        storage = MagicMock()
        assert (
            effective_create_project_id(
                storage,
                {"project_id": "other"},
                source_row={"project_id": "proj-a"},
            )
            == "proj-a"
        )

    def test_child_inherits_parent_project(self) -> None:
        storage = MagicMock()
        storage.get_workstream.return_value = {"project_id": "proj-a"}
        assert effective_create_project_id(storage, {"parent_ws_id": "coord-1"}) == "proj-a"

    def test_explicit_project_wins_over_parent(self) -> None:
        storage = MagicMock()
        storage.get_workstream.return_value = {"project_id": "proj-a"}
        assert (
            effective_create_project_id(
                storage, {"parent_ws_id": "coord-1", "project_id": "proj-b"}
            )
            == "proj-b"
        )


class TestReservedMetadata:
    def test_admin_cli_refuses_project_id(self) -> None:
        from turnstone.admin import _cmd_delete_node_metadata, _cmd_set_node_metadata

        args = MagicMock()
        args.node_id = "node-1"
        args.key = "project_id"
        args.value = "proj-a"
        with pytest.raises(SystemExit):
            _cmd_set_node_metadata(args)
        with pytest.raises(SystemExit):
            _cmd_delete_node_metadata(args)


def test_require_node_project_uses_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TURNSTONE_PROJECT_ID", "proj-a")
    require_node_project("proj-a")
    with pytest.raises(NodeProjectError):
        require_node_project("")


def test_manager_refuses_mismatched_project(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_session_manager import FakeAdapter, FakeStorage
    from turnstone.core.session_manager import SessionManager

    monkeypatch.setenv("TURNSTONE_PROJECT_ID", "proj-a")
    mgr = SessionManager(
        FakeAdapter(),
        storage=FakeStorage(),
        max_active=5,
        node_id="node-a",
    )
    with pytest.raises(NodeProjectError):
        mgr.create(user_id="alice", project_id="proj-b")
    ws = mgr.create(user_id="alice", project_id="proj-a")
    assert ws.project_id == "proj-a"
