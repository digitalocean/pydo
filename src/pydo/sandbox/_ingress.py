# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Sandbox preview URLs (``GET /v2/sandboxes/{id}/ingress?port=N``).

Hand-written; preserved across ``make generate``. The generated client does not
yet expose this route, so the request is built here and sent through the same
pipeline the rest of the sandbox SDK uses.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import quote

from azure.core.exceptions import HttpResponseError
from azure.core.rest import HttpRequest

from .errors import (
    TRANSPORT_ERRORS,
    SandboxError,
    SandboxTimeoutError,
    build_error,
    to_sandbox_error,
    transport_error,
)
from ._transport import guard_response

#: Publish state while the platform is still wiring the hostname.
PENDING = "INGRESS_URL_STATE_PENDING"

#: Publish state when the URL serves requests.
READY = "INGRESS_URL_STATE_READY"

#: Default guest ports when ``ingress_ports`` is omitted on create.
DEFAULT_PREVIEW_PORTS = (8642, 8080, 9090, 8000, 9000)

#: Ports the platform uses inside the sandbox; refused as preview ports.
PLATFORM_PORTS = frozenset({4317, 4318, 8443, 9100, 9101, 9119, 18000, 49983, 50051})

MAX_INGRESS_PORTS = 5
MIN_INGRESS_PORT = 1024
MAX_INGRESS_PORT = 65535


@dataclass
class PreviewURL:
    """An HTTPS preview URL for one port of a sandbox."""

    ingress_url_id: str
    sandbox_id: str
    port: int
    url: str
    state: str
    created_at: Optional[datetime] = None

    @property
    def ready(self) -> bool:
        """True when the URL serves requests."""
        return self.state == READY


def require_port(port: Any, *, where: str = "get_preview_url") -> int:
    """Validates a single preview port."""
    try:
        value = int(port)
    except (TypeError, ValueError) as err:
        raise SandboxError("%s: `port` must be an integer" % where) from err
    if value < MIN_INGRESS_PORT or value > MAX_INGRESS_PORT:
        raise SandboxError(
            "%s: `port` must be between %d and %d"
            % (where, MIN_INGRESS_PORT, MAX_INGRESS_PORT)
        )
    if value in PLATFORM_PORTS:
        raise SandboxError("%s: port %d is reserved by the platform" % (where, value))
    return value


def validate_ingress_ports(ports: Sequence[Any]) -> list:
    """Validates create-time ``ingress_ports`` and returns ints."""
    if len(ports) > MAX_INGRESS_PORTS:
        raise SandboxError(
            "Sandbox.create: at most %d `ingress_ports`" % MAX_INGRESS_PORTS
        )
    out: list = []
    seen = set()
    for i, raw in enumerate(ports):
        where = "Sandbox.create: ingress_ports[%d]" % i
        value = require_port(raw, where=where)
        if value in seen:
            raise SandboxError("%s: duplicate port %d" % (where, value))
        seen.add(value)
        out.append(value)
    return out


def to_preview_url(body: Any) -> PreviewURL:
    """Builds a :class:`PreviewURL` from ``{"ingress_url": {...}}``."""
    raw: Optional[Mapping[str, Any]] = None
    if isinstance(body, dict):
        raw = body.get("ingress_url") if "ingress_url" in body else body
    if not isinstance(raw, dict) or not raw.get("url"):
        raise SandboxError("the API response did not include the preview URL")
    created = raw.get("created_at")
    return PreviewURL(
        ingress_url_id=str(raw.get("ingress_url_id") or ""),
        sandbox_id=str(raw.get("sandbox_id") or ""),
        port=int(raw.get("port") or 0),
        url=str(raw["url"]),
        state=str(raw.get("state") or "INGRESS_URL_STATE_UNSPECIFIED"),
        created_at=_parse_time(created) if created else None,
    )


def _parse_time(value: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _build_request(sandbox_id: str, port: int) -> HttpRequest:
    path = "/v2/sandboxes/%s/ingress" % quote(sandbox_id, safe="")
    return HttpRequest(
        "GET",
        path,
        params={"port": port},
        headers={"Accept": "application/json"},
    )


def get_once(client: Any, sandbox_id: str, port: int) -> PreviewURL:
    """Calls ``GET …/ingress?port=N`` once and returns the preview URL."""
    # pylint: disable=protected-access
    request = _build_request(sandbox_id, port)
    request.url = client._client.format_url(request.url)
    try:
        pipeline_response = client._client._pipeline.run(
            request, stream=False, raw_response_hook=guard_response
        )
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err
    response = pipeline_response.http_response
    status = response.status_code
    try:
        body = response.json() if response.content else None
    except Exception:  # pylint: disable=broad-except
        body = None
    if status >= 400:
        raise build_error(status, body, None, response.headers)
    return to_preview_url(body)


async def get_once_async(client: Any, sandbox_id: str, port: int) -> PreviewURL:
    """Async twin of :func:`get_once`."""
    # pylint: disable=protected-access
    request = _build_request(sandbox_id, port)
    request.url = client._client.format_url(request.url)
    try:
        pipeline_response = await client._client._pipeline.run(
            request, stream=False, raw_response_hook=guard_response
        )
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err
    except HttpResponseError as err:
        raise to_sandbox_error(err) from err
    response = pipeline_response.http_response
    status = response.status_code
    try:
        body = response.json() if response.content else None
    except Exception:  # pylint: disable=broad-except
        body = None
    if status >= 400:
        raise build_error(status, body, None, response.headers)
    return to_preview_url(body)


def wait_until_ready(
    client: Any,
    sandbox_id: str,
    port: int,
    *,
    timeout: float = 60.0,
    poll_interval: float = 1.0,
) -> PreviewURL:
    """Polls until the preview URL is ready, or the wait runs out."""
    deadline = time.monotonic() + timeout
    preview = get_once(client, sandbox_id, port)
    while not preview.ready:
        if time.monotonic() >= deadline:
            raise SandboxTimeoutError(
                "preview URL for port %d was not ready in time (last state %s)"
                % (port, preview.state)
            )
        time.sleep(poll_interval)
        preview = get_once(client, sandbox_id, port)
    return preview


async def wait_until_ready_async(
    client: Any,
    sandbox_id: str,
    port: int,
    *,
    timeout: float = 60.0,
    poll_interval: float = 1.0,
) -> PreviewURL:
    """Async twin of :func:`wait_until_ready`."""
    import asyncio  # pylint: disable=import-outside-toplevel

    deadline = time.monotonic() + timeout
    preview = await get_once_async(client, sandbox_id, port)
    while not preview.ready:
        if time.monotonic() >= deadline:
            raise SandboxTimeoutError(
                "preview URL for port %d was not ready in time (last state %s)"
                % (port, preview.state)
            )
        await asyncio.sleep(poll_interval)
        preview = await get_once_async(client, sandbox_id, port)
    return preview
