# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Async sandbox preview URLs: ``GET /v2/sandboxes/{sandbox_id}/ingress``.

Hand-written; preserved across ``make generate``. The async twin of
:mod:`pydo.sandbox.ingress`.

.. code-block:: python

    sandbox = await Sandbox.create(ingress_ports=[3000])
    site = await sandbox.expose(3000)
    print(site.url)
"""

import asyncio
import time
from typing import Any

from pydo.sandbox import _ingress as _i
from pydo.sandbox._ingress import PreviewUrlInfo, PreviewUrlState
from pydo.sandbox.errors import SandboxTimeoutError

from ._transport import call as _call


class PreviewUrl:
    """An HTTPS preview URL for one port of a sandbox."""

    def __init__(self, client: Any, info: PreviewUrlInfo) -> None:
        self._client = client
        self.info = info

    def __repr__(self) -> str:
        return "PreviewUrl(port=%s, state=%s, url=%s)" % (
            self.port,
            self.state,
            self.url,
        )

    @property
    def url(self) -> str:
        return self.info.url

    @property
    def port(self) -> int:
        return self.info.port

    @property
    def sandbox_id(self) -> str:
        return self.info.sandbox_id

    @property
    def state(self) -> PreviewUrlState:
        return self.info.state

    @property
    def ready(self) -> bool:
        """Whether the URL served requests when it was last read."""
        return self.info.state == _i.READY

    async def refresh(self) -> PreviewUrlInfo:
        """Reads the URL again."""
        self.info = await _fetch(self._client, self.info.sandbox_id, self.info.port)
        return self.info

    async def wait_until_ready(
        self, *, timeout: float = 120.0, poll_interval: float = 1.0
    ) -> "PreviewUrl":
        """Polls until the URL serves requests. Raises :class:`SandboxTimeoutError` when the wait runs out."""
        deadline = time.monotonic() + timeout
        while not self.ready:
            if time.monotonic() >= deadline:
                raise SandboxTimeoutError(_i.timeout_message(self.info))
            await asyncio.sleep(poll_interval)
            await self.refresh()
        return self


async def _fetch(client: Any, sandbox_id: str, port: int) -> PreviewUrlInfo:
    _i.check_port(port, "expose")
    res = await _call(client.sandboxes.get_ingress, sandbox_id, port=port) or {}
    return _i.to_preview_url(res.get("ingress_url"))


async def expose(
    client: Any,
    sandbox_id: str,
    port: int,
    *,
    wait: bool = True,
    timeout: float = 120.0,
    poll_interval: float = 1.0,
) -> PreviewUrl:
    """Publishes ``port`` (on the first call) and returns its preview URL."""
    url = PreviewUrl(client, await _fetch(client, sandbox_id, port))
    if wait:
        await url.wait_until_ready(timeout=timeout, poll_interval=poll_interval)
    return url


__all__ = ["PreviewUrl", "PreviewUrlInfo", "PreviewUrlState", "expose"]
