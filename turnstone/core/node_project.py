"""Project assignment for compute nodes.

A node may be bound to at most one project through ``TURNSTONE_PROJECT_ID``.
The assignment is published as reserved node metadata key ``project_id``.
Unassigned nodes keep today's behavior and accept any workstream. Assigned
nodes accept only workstreams whose ``project_id`` matches. Empty strings
mean unassigned / unfiled.
"""

from __future__ import annotations

import json
import os
from typing import Any

PROJECT_METADATA_KEY = "project_id"
PROJECT_ENV_VAR = "TURNSTONE_PROJECT_ID"
WRONG_PROJECT_NODE_CODE = "wrong_project_node"


class NodeProjectReadError(RuntimeError):
    """Node project metadata could not be read."""


class NodeProjectError(RuntimeError):
    """The workstream's project does not match this node's assignment."""

    def __init__(
        self,
        *,
        node_project_id: str,
        workstream_project_id: str,
        node_id: str = "",
    ) -> None:
        self.node_project_id = node_project_id
        self.workstream_project_id = workstream_project_id
        self.node_id = node_id
        self.status_code = 409
        self.code = WRONG_PROJECT_NODE_CODE
        if node_project_id and workstream_project_id:
            message = (
                f"This node is assigned to project '{node_project_id}', "
                f"not '{workstream_project_id}'."
            )
        elif node_project_id:
            message = (
                f"This node is assigned to project '{node_project_id}' "
                "and cannot run an unfiled workstream."
            )
        else:
            message = (
                "This node is assigned to a project and cannot run "
                f"workstream project '{workstream_project_id}'."
            )
        super().__init__(message)

    def as_dict(self) -> dict[str, str]:
        payload = {
            "error": str(self),
            "code": self.code,
            "node_project_id": self.node_project_id,
            "project_id": self.workstream_project_id,
        }
        if self.node_id:
            payload["node_id"] = self.node_id
        return payload


def normalize_project_id(value: object) -> str:
    """Return a stripped project id, or empty when unset or not a string."""
    if not isinstance(value, str):
        return ""
    return value.strip()


def assigned_project_id_from_env() -> str:
    """Project assignment for this process, from ``TURNSTONE_PROJECT_ID``."""
    return normalize_project_id(os.environ.get(PROJECT_ENV_VAR, ""))


def decode_metadata_value(raw: object) -> str:
    """Decode a stored node-metadata value to a project id string."""
    if raw is None:
        return ""
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return ""
        try:
            decoded = json.loads(text)
        except (ValueError, TypeError, RecursionError):
            return text
        return normalize_project_id(decoded) if isinstance(decoded, str) else ""
    return normalize_project_id(raw)


def node_project_id(metadata: Any) -> str:
    """Read ``project_id`` from a metadata mapping or row list."""
    if metadata is None:
        return ""
    if isinstance(metadata, dict):
        if PROJECT_METADATA_KEY in metadata:
            return decode_metadata_value(metadata.get(PROJECT_METADATA_KEY))
        rows = metadata.get("metadata")
        if isinstance(rows, list):
            return node_project_id(rows)
        return ""
    if isinstance(metadata, list):
        for row in metadata:
            if isinstance(row, dict) and row.get("key") == PROJECT_METADATA_KEY:
                return decode_metadata_value(row.get("value"))
        return ""
    return ""


def node_accepts_project(node_assignment: str, workstream_project_id: str) -> bool:
    """True when the node may run a workstream for *workstream_project_id*.

    An unassigned node accepts every workstream, matching deployments that
    have not opted into project isolation. An assigned node accepts only
    that project's workstreams.
    """
    assignment = normalize_project_id(node_assignment)
    if not assignment:
        return True
    return assignment == normalize_project_id(workstream_project_id)


def require_node_project(
    workstream_project_id: object,
    *,
    node_assignment: str | None = None,
    node_id: str = "",
) -> None:
    """Refuse a create or reopen whose project does not match this node."""
    assignment = (
        assigned_project_id_from_env()
        if node_assignment is None
        else normalize_project_id(node_assignment)
    )
    ws_project = normalize_project_id(workstream_project_id)
    if not node_accepts_project(assignment, ws_project):
        raise NodeProjectError(
            node_project_id=assignment,
            workstream_project_id=ws_project,
            node_id=node_id,
        )


def load_node_project_ids(storage: Any) -> dict[str, str]:
    """Return ``{node_id: project_id}`` for nodes that have the reserved key.

    A missing store or a failed metadata read is an error, never an empty
    assignment map.
    """
    if storage is None:
        raise NodeProjectReadError("node project metadata storage is unavailable")
    grouped = storage.get_all_node_metadata()
    if not isinstance(grouped, dict):
        raise NodeProjectReadError("node project metadata read returned an invalid result")
    assignments: dict[str, str] = {}
    for nid, rows in grouped.items():
        if not isinstance(rows, list):
            raise NodeProjectReadError("node project metadata read returned an invalid result")
        pid = node_project_id(rows)
        if pid:
            assignments[str(nid)] = pid
    return assignments


def eligible_node_ids(
    workstream_project_id: str,
    live_node_ids: list[str] | set[str],
    assignments: dict[str, str],
) -> set[str]:
    """Live node ids whose assignment accepts *workstream_project_id*."""
    wanted = normalize_project_id(workstream_project_id)
    return {nid for nid in live_node_ids if node_accepts_project(assignments.get(nid, ""), wanted)}


def reserved_metadata_key(key: str) -> bool:
    """True when *key* is owned by node bootstrap and cannot be overridden."""
    return key == PROJECT_METADATA_KEY


def assignment_for_node(storage: Any, node_id: str) -> str:
    """Return one node's published project assignment, or empty if unassigned."""
    if storage is None:
        raise NodeProjectReadError("node project metadata storage is unavailable")
    if not node_id:
        raise NodeProjectReadError("node id is required to read project assignment")
    rows = storage.get_node_metadata(node_id)
    if not isinstance(rows, list):
        raise NodeProjectReadError("node project metadata read returned an invalid result")
    return node_project_id(rows)


def effective_create_project_id(
    storage: Any,
    body: dict[str, Any],
    *,
    source_row: dict[str, Any] | None = None,
) -> str:
    """Resolve the project a create will attach, for placement.

    Forks inherit the source project. Coordinator children inherit the
    parent coordinator's project unless the spawn named one. Otherwise
    the request's ``project_id`` is used.
    """
    if source_row is not None:
        return normalize_project_id(source_row.get("project_id"))
    explicit = normalize_project_id(body.get("project_id"))
    if explicit:
        return explicit
    parent_id = normalize_project_id(body.get("parent_ws_id"))
    if parent_id:
        if storage is None:
            raise NodeProjectReadError("node project metadata storage is unavailable")
        parent = storage.get_workstream(parent_id)
        if parent is not None:
            if not isinstance(parent, dict):
                raise NodeProjectReadError("parent workstream read returned an invalid result")
            return normalize_project_id(parent.get("project_id"))
    return ""


def attach_project_ids(nodes: list[dict[str, Any]], assignments: dict[str, str]) -> None:
    """Stamp ``project_id`` onto collector node dicts for the launcher."""
    for node in nodes:
        nid = str(node.get("node_id") or "")
        node[PROJECT_METADATA_KEY] = assignments.get(nid, "")
