# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Triggers for agent sessions (async). See :mod:`pydo.sandbox.triggers`.

Trigger calls go to the ``mem1`` region host (https://api-mem1.digitalocean.com) when
the API URL is the default; a custom API URL is used as given. No region option.
"""

from typing import Any, Dict

from pydo.sandbox._agent import webhook_setup
from pydo.sandbox.errors import SandboxError

from ._transport import via_harness


async def create_trigger(client: Any, body: Dict[str, Any]) -> Any:
    """Creates the trigger and returns its record, or a ``WebhookTrigger`` for a webhook."""
    created = await via_harness(client.agents.triggers.create, body)
    if body["kind"] == "webhook":
        return webhook_setup(
            created, body["webhook"]["provider"], await _providers(client)
        )
    trigger = created.get("trigger") if created else None
    if not trigger:
        raise SandboxError("the API response did not include the trigger")
    return trigger


async def _providers(client: Any) -> Any:
    # Best effort: the trigger exists and its secret is shown only once, so a
    # failure here must not lose it. Without the list the setup text has no hint.
    try:
        listed = await via_harness(client.agents.triggers.list_webhook_providers)
        return listed.get("providers")
    except Exception:  # pylint: disable=broad-except
        return None
