# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""``Trigger`` (async): the spec's front door for scheduled and webhook agent runs.

``Trigger.create`` calls ``Sandbox.trigger`` (a fresh session per run) or
``box.trigger`` (the session you pass as ``sandbox``), so it has the same rules
and errors, and returns a handle: ``t.url``, ``t.secret``, ``await t.pause()``,
``await t.resume()``, ``await t.rotate_secret()``, ``await t.delete()`` and
``t.executions``.
"""

from typing import Any, AsyncIterator, Callable, Mapping, Optional, Union

from pydo.sandbox._agent import (
    Agent,
    Manifest,
    WebhookTrigger,
    check_trigger_options,
    generated_trigger_name,
)
from pydo.sandbox.errors import NotFoundError, SandboxError, UnsupportedError

from ._transport import via_harness
from .agent_sandbox import AgentSandbox
from . import sandbox as sandbox_module
from .sandbox import Sandbox


class Executions:
    """A trigger's firings: ``t.executions.list()``, ``await .get(id)`` and ``await .cancel(id)``."""

    def __init__(self, trigger: "Trigger") -> None:
        self._trigger = trigger

    async def list(self, *, status: Optional[str] = None) -> AsyncIterator[Any]:
        """Yields one entry per firing, following the pages. Payload and output are left out: use :meth:`get`."""
        api = self._trigger._api()  # pylint: disable=protected-access
        token = None
        while True:
            page = await via_harness(
                api.list_executions,
                self._trigger.id,
                page_token=token,
                status=status,
            )
            for item in page.get("executions") or []:
                yield item
            token = page.get("next_page_token")
            if not token:
                return

    async def get(self, execution_id: str) -> Any:
        """One firing, with its status, failure reason, payload, output and sandbox id."""
        api = self._trigger._api()  # pylint: disable=protected-access
        return await via_harness(api.get_execution, self._trigger.id, execution_id)

    async def cancel(self, execution_id: str, *, force: bool = False) -> Any:
        """Ends a running firing. A fresh sandbox is deleted. A bound one is only paused, and its current turn can still finish."""
        api = self._trigger._api()  # pylint: disable=protected-access
        return await via_harness(
            api.cancel_execution, self._trigger.id, execution_id, force=force
        )


class Trigger:
    """A trigger that runs an agent on a schedule (``cron``, with an optional ``timezone``) or when a webhook is called (``webhook``).

    ``Trigger.create`` returns this handle. For a webhook, ``url`` and ``secret``
    are set (the secret is shown only on create and after ``rotate_secret``). The
    handle also reads like the trigger record: ``t["name"]``, ``t.get("cron")``.
    """

    def __init__(
        self,
        record: Any,
        *,
        client: Any = None,
        connect: Optional[Callable[[], Any]] = None,
        setup: Any = None,
    ) -> None:
        self.record = record
        self.setup = setup
        self.secret: Optional[str] = setup.secret if setup is not None else None
        self.executions = Executions(self)
        self._client = client
        self._connect = connect
        self._owns_client = client is None

    @property
    def id(self) -> str:
        return self.record["trigger_id"]

    @property
    def trigger_id(self) -> str:
        return self.id

    @property
    def name(self) -> Optional[str]:
        return self.record.get("name")

    @property
    def kind(self) -> Optional[str]:
        return self.record.get("kind")

    @property
    def status(self) -> Optional[str]:
        return self.record.get("status")

    @property
    def url(self) -> Optional[str]:
        """The webhook URL, or ``None`` for a cron trigger."""
        return (self.record.get("webhook") or {}).get("webhook_url")

    def get(self, key: str, default: Any = None) -> Any:
        return self.record.get(key, default)

    def __getitem__(self, key: str) -> Any:
        return self.record[key]

    def __contains__(self, key: object) -> bool:
        return key in self.record

    def __repr__(self) -> str:
        return "Trigger(id=%r, name=%r, kind=%r, status=%r)" % (
            self.record.get("trigger_id"),
            self.name,
            self.kind,
            self.status,
        )

    def _api(self) -> Any:
        if self._client is None:
            if self._connect is None:
                raise SandboxError("this trigger has no connection")
            self._client = self._connect()
            self._owns_client = True
        return self._client.agents.triggers

    async def close(self) -> None:
        """Closes the connection this handle opened. A bound session's connection is left to the session."""
        if self._client is not None and self._owns_client:
            await self._client.close()
        if self._owns_client:
            self._client = None

    async def __aenter__(self) -> "Trigger":
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()

    async def refresh(self) -> "Trigger":
        """Reads the trigger again."""
        self.record = _record(await via_harness(self._api().get, self.id))
        return self

    async def update(
        self, *, name: Optional[str] = None, prompt: Optional[str] = None
    ) -> "Trigger":
        """Changes the name or the prompt. The kind and the webhook provider cannot change."""
        body = {
            key: value
            for key, value in (("name", name), ("prompt_template", prompt))
            if value is not None
        }
        if not body:
            raise SandboxError("Trigger.update: pass `name` or `prompt`")
        self.record = _record(await via_harness(self._api().update, self.id, body))
        return self

    async def pause(self) -> "Trigger":
        """Stops the trigger from firing. Missed firings are not replayed on ``resume``."""
        self.record = _record(
            await via_harness(self._api().update, self.id, {"status": "paused"})
        )
        return self

    async def resume(self) -> "Trigger":
        """Lets a paused trigger fire again."""
        self.record = _record(
            await via_harness(self._api().update, self.id, {"status": "active"})
        )
        return self

    async def rotate_secret(self, *, grace_period_seconds: Optional[int] = None) -> str:
        """Issues a new webhook secret, keeps it as ``t.secret`` and returns it. The old one keeps working for a grace period (5 minutes by default; ``0`` ends it now)."""
        rotated = await via_harness(
            self._api().rotate_secret,
            self.id,
            grace_period_seconds=grace_period_seconds,
        )
        secret = (rotated or {}).get("webhook_secret")
        if not secret:
            raise SandboxError("the API response did not include the new secret")
        self.secret = secret
        return secret

    async def delete(self) -> None:
        """Deletes the trigger. A bound sandbox is unbound, not deleted."""
        await via_harness(self._api().delete, self.id)

    @staticmethod
    async def get_by_id(
        trigger_id: str, *, token: Optional[str] = None, api_url: Optional[str] = None
    ) -> "Trigger":
        """Reads one trigger by its id."""

        def connect() -> Any:
            return sandbox_module._make_client(token, api_url)

        handle = Trigger({"trigger_id": trigger_id}, connect=connect)
        try:
            return await handle.refresh()
        except Exception:
            await handle.close()
            raise

    @staticmethod
    async def for_sandbox(sandbox: AgentSandbox) -> Optional["Trigger"]:
        """The trigger that produced or binds a session, or ``None`` when there is none."""
        if getattr(sandbox, "kind", None) != "session":
            raise UnsupportedError(
                "Trigger.for_sandbox: only an agent session has a trigger. "
                "Create the sandbox with `agent`"
            )
        client = sandbox._client  # pylint: disable=protected-access
        try:
            found = await via_harness(
                client.agents.triggers.get_by_session, sandbox.session_id
            )
        except NotFoundError:
            return None
        record = _record(found)
        return Trigger(record, client=client) if record else None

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
    ) -> "Trigger":
        """Creates a trigger that runs a fresh ``agent`` or ``manifest`` each time, or the session you pass as ``sandbox``.

        Returns a :class:`Trigger`. For a ``webhook`` (``"github"``, ``"gitlab"``
        or ``"custom"``) ``t.url`` is the address to call and ``t.secret`` is
        shown only now. ``pause=True`` pauses a bound session first.
        """
        check_trigger_options(unsupported)
        if sandbox is None:
            if pause:
                raise SandboxError("Trigger.create: `pause` is for a bound `sandbox`")
            made = await Sandbox.trigger(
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
            return _wrap(
                made, connect=lambda: sandbox_module._make_client(token, api_url)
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
        made = await sandbox.trigger(
            name,
            prompt,
            cron=cron,
            webhook=webhook,
            timezone=timezone,
            output=output,
            pause=pause,
        )
        return _wrap(made, client=sandbox._client)  # pylint: disable=protected-access

    @staticmethod
    async def cron(
        expression: str,
        *,
        name: Optional[str] = None,
        tz: Optional[str] = None,
        timezone: Optional[str] = None,
        **options: Any,
    ) -> "Trigger":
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


def _record(response: Any) -> Any:
    """The trigger inside an API answer (``{"trigger": {...}}``), or the answer itself."""
    if isinstance(response, Mapping) and isinstance(response.get("trigger"), Mapping):
        return response["trigger"]
    return response


def _wrap(made: Any, **connection: Any) -> Trigger:
    """A :class:`Trigger` for what ``Sandbox.trigger`` or ``box.trigger`` returned."""
    if isinstance(made, WebhookTrigger):
        return Trigger(made.trigger, setup=made.setup, **connection)
    return Trigger(made, **connection)
