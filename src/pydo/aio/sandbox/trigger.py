# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""``Trigger`` (async): the spec's front door for scheduled and webhook agent runs.

It calls ``Sandbox.trigger`` (a fresh session per run) or ``box.trigger`` (the
session you pass as ``sandbox``), so it has the same rules and errors.
"""

from typing import Any, Mapping, Optional, Union

from pydo.sandbox._agent import (
    Agent,
    Manifest,
    WebhookTrigger,
    check_trigger_options,
    generated_trigger_name,
)
from pydo.sandbox.errors import SandboxError, UnsupportedError

from .agent_sandbox import AgentSandbox
from .sandbox import Sandbox


class Trigger:
    """Runs an agent on a schedule (``cron``, with an optional ``timezone``) or when a webhook is called (``webhook``)."""

    @staticmethod
    async def create(
        *,
        name: str,
        prompt: str,
        cron: Optional[str] = None,
        webhook: Optional[str] = None,
        timezone: Optional[str] = None,
        output: Any = None,
        agent: Union[Agent, Mapping[str, Any], None] = None,
        manifest: Optional[Manifest] = None,
        sandbox: Optional[AgentSandbox] = None,
        pause: bool = False,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
        **unsupported: Any,
    ) -> Union[Any, WebhookTrigger]:
        """Creates a trigger that runs a fresh ``agent`` or ``manifest`` each time, or the session you pass as ``sandbox``.

        ``cron`` returns the trigger record. ``webhook`` (``"github"``,
        ``"gitlab"`` or ``"custom"``) returns a :class:`~pydo.sandbox.WebhookTrigger`
        whose ``setup.secret`` is shown only once. ``pause=True`` pauses a bound
        session first.
        """
        check_trigger_options(unsupported)
        if sandbox is None:
            if pause:
                raise SandboxError("Trigger.create: `pause` is for a bound `sandbox`")
            return await Sandbox.trigger(
                name,
                prompt,
                agent=agent,
                manifest=manifest,
                cron=cron,
                webhook=webhook,
                timezone=timezone,
                output=output,
                token=token,
                api_url=api_url,
            )
        if getattr(sandbox, "kind", None) != "session":
            raise UnsupportedError(
                "Trigger.create: a trigger can only bind an agent session. "
                "Create the sandbox with `agent`"
            )
        if agent is not None or manifest is not None:
            raise SandboxError(
                "Trigger.create: pass `sandbox` or `agent`/`manifest`, not both"
            )
        if token is not None or api_url is not None:
            raise SandboxError(
                "Trigger.create: a bound sandbox already has its connection; "
                "drop `token` and `api_url`"
            )
        return await sandbox.trigger(
            name,
            prompt,
            cron=cron,
            webhook=webhook,
            timezone=timezone,
            output=output,
            pause=pause,
        )

    @staticmethod
    async def cron(
        expression: str,
        *,
        name: Optional[str] = None,
        tz: Optional[str] = None,
        timezone: Optional[str] = None,
        **options: Any,
    ) -> Any:
        """A cron trigger: ``Trigger.cron("0 9 * * 1-5", tz="America/Los_Angeles", agent=agent, prompt="...")``.

        ``tz`` is the time zone (the same as ``timezone``). ``name`` defaults to a
        generated one, because the API needs a unique name.
        """
        if tz is not None and timezone is not None:
            raise SandboxError("Trigger.cron: pass `tz` or `timezone`, not both")
        return await Trigger.create(
            name=name or generated_trigger_name(),
            cron=expression,
            timezone=timezone or tz,
            **options,
        )
