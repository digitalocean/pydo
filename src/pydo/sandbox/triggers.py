# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Triggers for agent sessions: run an agent on a schedule (cron) or from a webhook.

``box.trigger(...)`` binds the trigger to that session (reuse mode: the same
session, resumed for each run). ``Sandbox.trigger(...)`` starts a fresh session
per run, from an ``Agent`` or a manifest. Both call the Hosted Agents triggers
API through :func:`create_trigger`. Trigger calls go to the ``mem1`` region host
(https://api-mem1.digitalocean.com) when the API URL is the default; a custom API URL
is used as given. There is no region option.
"""

from typing import Any, Dict

from ._agent import WebhookTrigger, webhook_setup
from .errors import SandboxError, via_harness


def create_trigger(client: Any, body: Dict[str, Any]) -> Any:
    """Creates the trigger and returns its record, or a :class:`WebhookTrigger` for a webhook."""
    created = via_harness(client.agents.triggers.create, body)
    if body["kind"] == "webhook":
        return webhook_setup(created, body["webhook"]["provider"], _providers(client))
    trigger = created.get("trigger") if created else None
    if not trigger:
        raise SandboxError("the API response did not include the trigger")
    return trigger


def _providers(client: Any) -> Any:
    # Best effort: the trigger exists and its secret is shown only once, so a
    # failure here must not lose it. Without the list the setup text has no hint.
    try:
        return via_harness(client.agents.triggers.list_webhook_providers).get(
            "providers"
        )
    except Exception:  # pylint: disable=broad-except
        return None


__all__ = ["WebhookTrigger", "create_trigger"]
