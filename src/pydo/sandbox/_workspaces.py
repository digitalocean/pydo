# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Types and helpers shared by the sync and async sandbox workspaces.

Hand-written; preserved across ``make generate``.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Optional

from .errors import SandboxError
from .types import _parse_time

#: Workspace state values: ``WORKSPACE_STATE_CREATING``, ``..._AVAILABLE``,
#: ``..._ATTACHING``, ``..._ATTACHED``, ``..._RELEASING``, ``..._DELETING`` and
#: ``..._FAILED`` (and ``..._UNSPECIFIED``).
WorkspaceState = str
AVAILABLE = "WORKSPACE_STATE_AVAILABLE"
FAILED = "WORKSPACE_STATE_FAILED"


@dataclass
class WorkspaceInfo:
    """A workspace record as the API last returned it."""

    workspace_id: str
    state: WorkspaceState
    #: The size limit in GiB.
    size_limit_gib: Optional[int] = None
    #: The name given at creation, if any.
    name: Optional[str] = None
    #: The sandbox the workspace is attached to. Set while it is attached.
    attached_sandbox_id: Optional[str] = None
    #: When the files were last saved.
    last_saved_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


def _int(raw: Any) -> Optional[int]:
    try:
        return int(raw) if raw not in (None, "") else None
    except (TypeError, ValueError):
        return None


def to_workspace(raw: Any) -> WorkspaceInfo:
    """Builds a :class:`WorkspaceInfo` from a workspace object."""
    if not isinstance(raw, dict) or not raw.get("workspace_id"):
        raise SandboxError("the API response did not include the workspace")
    saved = raw.get("last_saved_at")
    created = raw.get("created_at")
    return WorkspaceInfo(
        workspace_id=raw["workspace_id"],
        state=raw.get("state") or "WORKSPACE_STATE_UNSPECIFIED",
        size_limit_gib=_int(raw.get("size_limit_gib")),
        name=raw.get("name") or None,
        attached_sandbox_id=raw.get("attached_sandbox_id") or None,
        last_saved_at=_parse_time(saved) if saved else None,
        created_at=_parse_time(created) if created else None,
    )


def create_body(size_limit_gib: int, name: Optional[str]) -> Dict[str, Any]:
    """Validates create arguments and builds the request body."""
    if (
        isinstance(size_limit_gib, bool)
        or not isinstance(size_limit_gib, int)
        or not 1 <= size_limit_gib <= 100
    ):
        raise SandboxError(
            "workspace `size_limit_gib` must be a whole number from 1 to 100"
        )
    body: Dict[str, Any] = {"size_limit_gib": size_limit_gib}
    if name is not None:
        if not isinstance(name, str) or not name.strip():
            raise SandboxError("workspace `name` must not be empty")
        body["name"] = name
    return body


def require_workspace_id(workspace_id: str) -> str:
    if not workspace_id or not str(workspace_id).strip():
        raise SandboxError("`workspace_id` is required")
    return workspace_id


def failure_message(workspace: WorkspaceInfo) -> str:
    return "workspace %s failed" % workspace.workspace_id
