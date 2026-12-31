# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Token and endpoint resolution shared by the sync and async Sandbox SDK."""

import os
import re
from typing import Optional, Tuple

from .errors import AuthenticationError, SandboxError

DEFAULT_API_URL = "https://api.digitalocean.com"
#: Sandbox triggers always use the Harness API in the ``mem1`` region. The region is
#: chosen by host and is not user-selectable.
TRIGGERS_URL = "https://api-mem1.digitalocean.com"


def region_url(region: str) -> str:
    """Returns the API host of one region, such as https://api-ric1.digitalocean.com."""
    # The slug goes into the host name the token is sent to.
    if not re.fullmatch(r"[a-z0-9]+", region):
        raise SandboxError("not a region slug: %r" % region)
    return "https://api-%s.digitalocean.com" % region


def triggers_url(api_url: str) -> str:
    """Returns the host for trigger calls: ``mem1`` for the default API URL, else ``api_url`` unchanged."""
    if api_url.rstrip("/") == DEFAULT_API_URL:
        return TRIGGERS_URL
    return api_url


def resolve(token: Optional[str], api_url: Optional[str]) -> Tuple[str, str]:
    """Returns ``(token, api_url)``.

    The token defaults to ``DIGITALOCEAN_ACCESS_TOKEN``, then ``DIGITALOCEAN_TOKEN``; the API origin to
    ``DIGITALOCEAN_API_URL`` or the host of ``DIGITALOCEAN_REGION``, then https://api.digitalocean.com.
    Setting both variables to different hosts is an error, unless ``api_url`` is passed.
    """
    resolved = (
        token
        or os.environ.get("DIGITALOCEAN_ACCESS_TOKEN")
        or os.environ.get("DIGITALOCEAN_TOKEN")
        or ""
    ).strip()
    if not resolved:
        raise AuthenticationError(
            "no API token: pass `token`, or set DIGITALOCEAN_ACCESS_TOKEN"
        )
    return resolved, (api_url or _env_api_url()).rstrip("/")


def _env_api_url() -> str:
    """Returns the API origin the environment names. Refuses two variables that name different hosts."""
    url = os.environ.get("DIGITALOCEAN_API_URL")
    region = os.environ.get("DIGITALOCEAN_REGION")
    if not region:
        return url or DEFAULT_API_URL
    regional = region_url(region)
    if url and url.rstrip("/") != regional:
        raise SandboxError(
            "DIGITALOCEAN_API_URL and DIGITALOCEAN_REGION disagree: unset one"
        )
    return regional
