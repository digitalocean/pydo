# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Types and helpers shared by the sync and async sandbox preview URLs.

Hand-written; preserved across ``make generate``.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional, Sequence

from .errors import SandboxError
from .types import _parse_time

#: Preview URL state values: ``INGRESS_URL_STATE_PENDING`` (being published, does
#: not serve requests yet) and ``INGRESS_URL_STATE_READY``.
PreviewUrlState = str
READY = "INGRESS_URL_STATE_READY"

#: The ports a sandbox publishes when ``ingress_ports`` is left out.
DEFAULT_PREVIEW_PORTS = (8642, 8080, 9090, 8000, 9000)

MAX_INGRESS_PORTS = 5
_MIN_PORT = 1024
_MAX_PORT = 65535
# Ports the platform uses inside the sandbox. The API refuses them, so they are
# refused before the request.
_PLATFORM_PORTS = frozenset([4317, 4318, 8443, 9100, 9101, 9119, 18000, 49983, 50051])


@dataclass
class PreviewUrlInfo:
    """A preview URL record as the API last returned it."""

    ingress_url_id: str
    sandbox_id: str
    #: The guest port the URL routes to.
    port: int
    #: The HTTPS URL.
    url: str
    state: PreviewUrlState
    created_at: Optional[datetime] = None


def check_port(port: Any, where: str) -> int:
    """Checks one preview port and returns it."""
    if (
        isinstance(port, bool)
        or not isinstance(port, int)
        or not _MIN_PORT <= port <= _MAX_PORT
    ):
        raise SandboxError(
            "%s: the port must be a whole number from %d to %d, got %r"
            % (where, _MIN_PORT, _MAX_PORT, port)
        )
    if port in _PLATFORM_PORTS:
        raise SandboxError(
            "%s: port %d is used by the platform inside the sandbox" % (where, port)
        )
    return port


def check_ports(ports: Sequence[int]) -> list:
    """Checks the ``ingress_ports`` of ``Sandbox.create`` and returns them as a list."""
    if len(ports) > MAX_INGRESS_PORTS:
        raise SandboxError(
            "Sandbox.create: at most %d `ingress_ports`" % MAX_INGRESS_PORTS
        )
    seen = set()
    for i, port in enumerate(ports):
        where = "Sandbox.create: ingress_ports[%d]" % i
        check_port(port, where)
        if port in seen:
            raise SandboxError("%s: port %d is given twice" % (where, port))
        seen.add(port)
    return list(ports)


def to_preview_url(raw: Any) -> PreviewUrlInfo:
    """Builds a :class:`PreviewUrlInfo` from an ``ingress_url`` object."""
    if not isinstance(raw, dict) or not raw.get("url"):
        raise SandboxError("the API response did not include the preview URL")
    created = raw.get("created_at")
    port = raw.get("port")
    return PreviewUrlInfo(
        ingress_url_id=raw.get("ingress_url_id") or "",
        sandbox_id=raw.get("sandbox_id") or "",
        port=int(port) if port not in (None, "") else 0,
        url=raw["url"],
        state=raw.get("state") or "INGRESS_URL_STATE_UNSPECIFIED",
        created_at=_parse_time(created) if created else None,
    )


def timeout_message(info: PreviewUrlInfo) -> str:
    return "the preview URL for port %d was not ready in time (last state %s)" % (
        info.port,
        info.state,
    )
