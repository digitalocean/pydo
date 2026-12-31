# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Binds a token and API origin once."""

from datetime import datetime
from typing import Any, List, Mapping, Optional, Union

from ._connection import region_url
from ._metrics import Metric

from .agent_sandbox import AgentSandbox
from .errors import SandboxError
from .sandbox import Sandbox
from .snapshots import Snapshot
from .templates import Pages, Template
from .types import SandboxInfo
from .workspaces import Workspace


class _BoundSandbox:
    """``Sandbox`` with the client's token and API origin filled in."""

    def __init__(self, token: Optional[str], api_url: Optional[str]) -> None:
        self._conn = {"token": token, "api_url": api_url}

    def create(self, **options: Any) -> Union[Sandbox, AgentSandbox]:
        """:meth:`Sandbox.create`: a bare sandbox, or with ``agent`` or ``manifest`` an agent sandbox."""
        return Sandbox.create(**{**self._conn, **options})

    def get(self, sandbox_id: str) -> Union[Sandbox, AgentSandbox]:
        return Sandbox.get(sandbox_id, **self._conn)

    def trigger(self, name: str, prompt: str, **options: Any) -> Any:
        """:meth:`Sandbox.trigger`: runs an agent on a schedule or from a webhook."""
        return Sandbox.trigger(name, prompt, **{**self._conn, **options})

    def connect(self, sandbox_id: str) -> Union[Sandbox, AgentSandbox]:
        return Sandbox.connect(sandbox_id, **self._conn)

    def list(self, **options: Any) -> Any:
        """:meth:`Sandbox.list`: AgentSandbox items for sandboxes with an agent, else Sandbox."""
        return Sandbox.list(**{**self._conn, **options})

    def kill(self, sandbox_id: str) -> bool:
        return Sandbox.kill(sandbox_id, **self._conn)

    def pause(self, sandbox_id: str) -> SandboxInfo:
        return Sandbox.pause(sandbox_id, **self._conn)

    def get_metrics(
        self,
        sandbox_id: str,
        start: datetime,
        end: datetime,
        *,
        step: Optional[float] = None,
    ) -> List[Metric]:
        return Sandbox.get_metrics(
            sandbox_id,
            start,
            end,
            step=step,
            token=self._conn.get("token"),
            api_url=self._conn.get("api_url"),
        )


class _BoundTemplate:
    """``Template`` with the client's token and API origin filled in."""

    def __init__(self, token: Optional[str], api_url: Optional[str]) -> None:
        self._conn = {"token": token, "api_url": api_url}

    def create(
        self, *, name: str, source_oci_ref: str, base_template: Optional[str] = None
    ) -> Template:
        return Template.create(
            name=name,
            source_oci_ref=source_oci_ref,
            base_template=base_template,
            **self._conn,
        )

    def get(self, template_id: str) -> Template:
        return Template.get(template_id, **self._conn)

    def list(
        self, *, limit: Optional[int] = None, next_token: Optional[str] = None
    ) -> Pages:
        return Template.list(limit=limit, next_token=next_token, **self._conn)

    def delete(self, template_id: str) -> bool:
        return Template.delete(template_id, **self._conn)


class _BoundSnapshot:
    """``Snapshot`` with the client's token and API origin filled in."""

    def __init__(self, token: Optional[str], api_url: Optional[str]) -> None:
        self._conn = {"token": token, "api_url": api_url}

    def create(
        self,
        sandbox_id: str,
        *,
        name: Optional[str] = None,
        ttl: Optional[str] = None,
    ) -> Snapshot:
        return Snapshot.create(sandbox_id, name=name, ttl=ttl, **self._conn)

    def get(self, snapshot_id: str) -> Snapshot:
        return Snapshot.get(snapshot_id, **self._conn)

    def list(
        self,
        *,
        sandbox_id: Optional[str] = None,
        limit: Optional[int] = None,
        next_token: Optional[str] = None,
    ) -> Pages:
        return Snapshot.list(
            sandbox_id=sandbox_id, limit=limit, next_token=next_token, **self._conn
        )

    def delete(self, snapshot_id: str) -> bool:
        return Snapshot.delete(snapshot_id, **self._conn)


class _BoundWorkspace:
    """``Workspace`` with the client's token and API origin filled in."""

    def __init__(self, token: Optional[str], api_url: Optional[str]) -> None:
        self._conn = {"token": token, "api_url": api_url}

    def create(
        self,
        size_limit_gib: int,
        *,
        name: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Workspace:
        return Workspace.create(
            size_limit_gib, name=name, idempotency_key=idempotency_key, **self._conn
        )

    def get(self, workspace_id: str) -> Workspace:
        return Workspace.get(workspace_id, **self._conn)

    def list(
        self,
        *,
        state: Optional[str] = None,
        limit: Optional[int] = None,
        next_token: Optional[str] = None,
    ) -> Pages:
        return Workspace.list(
            state=state, limit=limit, next_token=next_token, **self._conn
        )

    def delete(self, workspace_id: str) -> bool:
        return Workspace.delete(workspace_id, **self._conn)


class SandboxClient:
    """Binds connection options once.

    .. code-block:: python

        client = SandboxClient(region="ric1")
        sandbox = client.Sandbox.create(template="coding-base")
    """

    def __init__(
        self,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
        region: Optional[str] = None,
    ) -> None:
        """Binds the token and the API origin once.

        :keyword region: The region every call through this client goes to, such as ``ric1``.
            Sandboxes, snapshots, templates and workspaces exist in one region, so use one
            client per region. Cannot be combined with ``api_url``.
        """
        if region is not None:
            if api_url is not None:
                raise SandboxError(
                    "SandboxClient: pass `region` or `api_url`, not both"
                )
            api_url = region_url(region)
        self.region = region
        self.Sandbox = _BoundSandbox(token, api_url)  # pylint: disable=invalid-name
        self.Template = _BoundTemplate(token, api_url)  # pylint: disable=invalid-name
        self.Snapshot = _BoundSnapshot(token, api_url)  # pylint: disable=invalid-name
        self.Workspace = _BoundWorkspace(token, api_url)  # pylint: disable=invalid-name


__all__ = ["SandboxClient"]
