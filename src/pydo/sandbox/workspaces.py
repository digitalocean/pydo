# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Persistent sandbox workspaces: ``/v2/sandboxes/workspaces``.

Hand-written; preserved across ``make generate``. A workspace is a set of files
that is mounted at ``/workspace`` in the sandbox it is attached to and is kept
when that sandbox is deleted. Attach it by passing ``workspace_id`` to
``Sandbox.create``. After the sandbox is gone the workspace is briefly
``RELEASING``: :meth:`Workspace.wait_until_available` polls until it can be
reused or deleted.

.. code-block:: python

    workspace = Workspace.create(size_limit_gib=1)
    sandbox = Sandbox.create(workspace_id=workspace.workspace_id)
    sandbox.kill()
    workspace.wait_until_available()
    workspace.delete()
"""

import time
import uuid
from typing import Any, Optional

from . import _workspaces as _w
from ._connection import resolve
from ._hybrid import by_id_or_self
from ._transport import call as _call
from ._workspaces import WorkspaceInfo, WorkspaceState
from .errors import NotFoundError, SandboxError, SandboxTimeoutError
from .templates import Pages


def _make_client(token: Optional[str], api_url: Optional[str]) -> Any:
    from pydo import Client  # pylint: disable=import-outside-toplevel

    resolved, url = resolve(token, api_url)
    return Client(resolved, endpoint=url)


class Workspace:
    """A persistent sandbox workspace."""

    def __init__(
        self, client: Any, info: WorkspaceInfo, owns_client: bool = True
    ) -> None:
        self._client = client
        self._owns_client = owns_client
        #: The record as last returned by the API. Call :meth:`refresh` to update it.
        self.info = info

    def __repr__(self) -> str:
        return "Workspace(workspace_id=%r, name=%r, state=%r)" % (
            self.workspace_id,
            self.name,
            self.state,
        )

    @property
    def workspace_id(self) -> str:
        return self.info.workspace_id

    @property
    def name(self) -> Optional[str]:
        return self.info.name

    @property
    def state(self) -> WorkspaceState:
        return self.info.state

    @property
    def size_limit_gib(self) -> Optional[int]:
        return self.info.size_limit_gib

    @property
    def attached_sandbox_id(self) -> Optional[str]:
        """The sandbox the workspace is attached to, if any."""
        return self.info.attached_sandbox_id

    @classmethod
    def create(
        cls,
        size_limit_gib: int,
        *,
        name: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> "Workspace":
        """Creates a workspace.

        :param size_limit_gib: The size limit in GiB, from 1 to 100.
        :keyword name: Optional name.
        :keyword idempotency_key: Makes a retried create safe: within 24 hours the same
            key and arguments return the first workspace, and the same key with
            different arguments raises :class:`~pydo.sandbox.InvalidRequestError`
            (422). Defaults to a new random UUID per call, sent again on every retry of that call.
        """
        body = _w.create_body(size_limit_gib, name)
        idempotency_key = idempotency_key or str(uuid.uuid4())
        client = _make_client(token, api_url)
        try:
            res = (
                _call(
                    client.sandboxes.create_workspace,
                    body,
                    idempotency_key=idempotency_key,
                )
                or {}
            )
            return cls(client, _w.to_workspace(res.get("workspace")))
        except BaseException:
            client.close()
            raise

    @classmethod
    def get(
        cls,
        workspace_id: str,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> "Workspace":
        """Fetches a workspace by id."""
        client = _make_client(token, api_url)
        try:
            return cls(client, _fetch(client, workspace_id))
        except BaseException:
            client.close()
            raise

    @classmethod
    def list(
        cls,
        *,
        state: Optional[WorkspaceState] = None,
        limit: Optional[int] = None,
        next_token: Optional[str] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> Pages:
        """Lists your team's workspaces.

        :keyword state: Only the workspaces in this state, such as ``WORKSPACE_STATE_AVAILABLE``.
        """
        client = _make_client(token, api_url)

        def fetch(page_token: Optional[str]):
            res = (
                _call(
                    client.sandboxes.list_workspaces,
                    state=state,
                    page_size=limit,
                    page_token=page_token,
                )
                or {}
            )
            items = [
                cls(client, _w.to_workspace(r), False)
                for r in res.get("workspaces") or []
            ]
            return items, res.get("next_page_token")

        return Pages(fetch, next_token)

    def refresh(self) -> WorkspaceInfo:
        """Reads the workspace again."""
        self.info = _fetch(self._client, self.workspace_id)
        return self.info

    @by_id_or_self
    def delete(self) -> bool:
        """Deletes the workspace and its files. Returns ``False`` when it is already gone.

        Raises :class:`ConflictError` while a sandbox still holds it. Also
        callable as ``Workspace.delete(workspace_id)``.
        """
        return _delete(self._client, self.workspace_id)

    @delete.by_id
    def delete(  # type: ignore[no-redef]  # pylint: disable=function-redefined
        cls,
        workspace_id: str,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> bool:
        with _make_client(token, api_url) as client:
            return _delete(client, _w.require_workspace_id(workspace_id))

    def wait_until_available(
        self, *, timeout: float = 120.0, poll_interval: float = 1.0
    ) -> "Workspace":
        """Reads the workspace, then polls until it is available, so it can be attached or deleted.

        Raises if the workspace failed or the wait runs out.
        """
        deadline = time.monotonic() + timeout
        while True:
            # Read first: the cached state may be from before the sandbox went away.
            self.refresh()
            if self.state == _w.AVAILABLE:
                return self
            if self.state == _w.FAILED:
                raise SandboxError(_w.failure_message(self.info))
            if time.monotonic() >= deadline:
                raise SandboxTimeoutError(
                    "workspace %s was not available in time (last state %s)"
                    % (self.workspace_id, self.state)
                )
            time.sleep(poll_interval)

    def close(self) -> None:
        """Closes the HTTP connection. Does not delete the workspace."""
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "Workspace":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()


def _fetch(client: Any, workspace_id: str) -> WorkspaceInfo:
    res = (
        _call(client.sandboxes.get_workspace, _w.require_workspace_id(workspace_id))
        or {}
    )
    return _w.to_workspace(res.get("workspace"))


def _delete(client: Any, workspace_id: str) -> bool:
    try:
        _call(client.sandboxes.delete_workspace, workspace_id)
        return True
    except NotFoundError:
        return False


__all__ = ["Workspace", "WorkspaceInfo", "WorkspaceState"]
