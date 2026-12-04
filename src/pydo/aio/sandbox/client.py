# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Binds a token and API origin once (async)."""

from datetime import datetime
from typing import List, Mapping, Optional

from pydo.sandbox._metrics import DEFAULT_INSIGHTS_REGION, Metric, resolve_region
from pydo.sandbox.types import SandboxInfo, SandboxState

from .sandbox import Sandbox, SandboxPaginator
from .snapshots import Snapshot
from .templates import Pages, Template
from .workspaces import Workspace


class _BoundSandbox:
    """``Sandbox`` with the client's token and API origin filled in."""

    def __init__(
        self,
        token: Optional[str],
        api_url: Optional[str],
        region: str = DEFAULT_INSIGHTS_REGION,
    ) -> None:
        self._conn = {"token": token, "api_url": api_url}
        # Insights cell for get_metrics only — never passed to create/get/list.
        self._region = resolve_region(region)

    async def create(
        self,
        *,
        template: Optional[str] = None,
        size: Optional[str] = None,
        allow_internet_access: Optional[bool] = None,
        env_vars: Optional[Mapping[str, str]] = None,
        workspace_id: Optional[str] = None,
    ) -> Sandbox:
        return await Sandbox.create(
            template=template,
            size=size,
            allow_internet_access=allow_internet_access,
            env_vars=env_vars,
            workspace_id=workspace_id,
            **self._conn,
        )

    async def get(self, sandbox_id: str) -> Sandbox:
        return await Sandbox.get(sandbox_id, **self._conn)

    async def connect(self, sandbox_id: str) -> Sandbox:
        return await Sandbox.connect(sandbox_id, **self._conn)

    def list(
        self,
        *,
        state: Optional[SandboxState] = None,
        limit: Optional[int] = None,
        next_token: Optional[str] = None,
    ) -> SandboxPaginator:
        return Sandbox.list(
            state=state, limit=limit, next_token=next_token, **self._conn
        )

    async def kill(self, sandbox_id: str) -> bool:
        return await Sandbox.kill(sandbox_id, **self._conn)

    async def pause(self, sandbox_id: str) -> SandboxInfo:
        return await Sandbox.pause(sandbox_id, **self._conn)

    async def get_metrics(
        self,
        sandbox_id: str,
        start: datetime,
        end: datetime,
        *,
        step: Optional[float] = None,
    ) -> List[Metric]:
        return await Sandbox.get_metrics(
            sandbox_id,
            start,
            end,
            step=step,
            token=self._conn.get("token"),
            api_url=self._conn.get("api_url"),
            region=self._region,
        )


class _BoundTemplate:
    """``Template`` with the client's token and API origin filled in."""

    def __init__(self, token: Optional[str], api_url: Optional[str]) -> None:
        self._conn = {"token": token, "api_url": api_url}

    async def create(
        self, *, name: str, source_oci_ref: str, base_template: Optional[str] = None
    ) -> Template:
        return await Template.create(
            name=name,
            source_oci_ref=source_oci_ref,
            base_template=base_template,
            **self._conn,
        )

    async def get(self, template_id: str) -> Template:
        return await Template.get(template_id, **self._conn)

    def list(
        self, *, limit: Optional[int] = None, next_token: Optional[str] = None
    ) -> Pages:
        return Template.list(limit=limit, next_token=next_token, **self._conn)

    async def delete(self, template_id: str) -> bool:
        return await Template.delete(template_id, **self._conn)


class _BoundSnapshot:
    """``Snapshot`` with the client's token and API origin filled in."""

    def __init__(self, token: Optional[str], api_url: Optional[str]) -> None:
        self._conn = {"token": token, "api_url": api_url}

    async def create(
        self,
        sandbox_id: str,
        *,
        name: Optional[str] = None,
        ttl: Optional[str] = None,
    ) -> Snapshot:
        return await Snapshot.create(sandbox_id, name=name, ttl=ttl, **self._conn)

    async def get(self, snapshot_id: str) -> Snapshot:
        return await Snapshot.get(snapshot_id, **self._conn)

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

    async def delete(self, snapshot_id: str) -> bool:
        return await Snapshot.delete(snapshot_id, **self._conn)


class _BoundWorkspace:
    """``Workspace`` with the client's token and API origin filled in."""

    def __init__(self, token: Optional[str], api_url: Optional[str]) -> None:
        self._conn = {"token": token, "api_url": api_url}

    async def create(
        self, size_limit_gib: int, *, name: Optional[str] = None
    ) -> Workspace:
        return await Workspace.create(size_limit_gib, name=name, **self._conn)

    async def get(self, workspace_id: str) -> Workspace:
        return await Workspace.get(workspace_id, **self._conn)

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

    async def delete(self, workspace_id: str) -> bool:
        return await Workspace.delete(workspace_id, **self._conn)


class SandboxClient:
    """Binds connection options once.

    .. code-block:: python

        client = SandboxClient(token=os.environ["DIGITALOCEAN_ACCESS_TOKEN"])
        sandbox = await client.Sandbox.create(template="coding-base")
    """

    def __init__(
        self,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
        region: str = DEFAULT_INSIGHTS_REGION,
    ) -> None:
        """Bind token/API origin once.

        ``region`` is used only by :meth:`~pydo.aio.sandbox.Sandbox.get_metrics`
        (Insights cell, default ``mem1``). Create/get/list ignore it.
        """
        self.Sandbox = _BoundSandbox(  # pylint: disable=invalid-name
            token, api_url, resolve_region(region)
        )
        self.Template = _BoundTemplate(token, api_url)  # pylint: disable=invalid-name
        self.Snapshot = _BoundSnapshot(token, api_url)  # pylint: disable=invalid-name
        self.Workspace = _BoundWorkspace(token, api_url)  # pylint: disable=invalid-name


__all__ = ["SandboxClient"]
