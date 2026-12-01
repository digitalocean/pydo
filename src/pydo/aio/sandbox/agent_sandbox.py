# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""A sandbox created from an agent manifest (async). See :mod:`pydo.sandbox.agent_sandbox`.

``box.<call>`` is the sandbox API, keyed by the session's ``sandbox_id``, except
``kill`` and ``delete``, which destroy the session. ``box.agent.<call>`` is the harness API.

.. code-block:: python

    async with await Sandbox.create(agent=Agent("opencode", model="anthropic-claude-sonnet-5.5")) as box:
        await box.exec("pytest -x", check=True)           # sandbox API
        await box.agent.run("Fix the failing test")       # harness API
        await box.agent.checkpoint()                      # harness API
"""

import inspect
from typing import Any, Awaitable, Callable, Optional, Union

from pydo.agents.custom_models import HITLOutcome, ResolutionSource
from pydo.agents.session import AgentEventType, RunResult
from pydo.aio.agents.session import AsyncAgentSession
from pydo.sandbox import _agent
from pydo.sandbox import _snapshots as _snap
from pydo.sandbox import types as _t
from pydo.sandbox._agent import ApprovalRequest
from pydo.sandbox.errors import (
    ConflictError,
    NotFoundError,
    SandboxError,
    UnsupportedError,
    from_harness_error,
)
from pydo.sandbox.types import SandboxInfo, to_info

from ._transport import call as _call, via_harness
from .commands import Commands
from .exec import Exec, ExecStream
from .files import Files
from .snapshots import Snapshot, _create as _create_snapshot
from .triggers import create_trigger

_OUTCOMES = {
    "approve": HITLOutcome.APPROVE,
    "reject": HITLOutcome.REJECT,
    "defer": HITLOutcome.DEFER,
}

#: ``box.agent`` names the harness session calls under the spec's names.
_ALIASES = {"checkpoint": "create_checkpoint", "port_forward": "port_forward_url"}

#: An approval handler may be a plain function or a coroutine function.
ApprovalHandler = Callable[[ApprovalRequest], Union[Any, Awaitable[Any]]]


class AgentHandle:
    """``box.agent``: the agent, and every other harness session call (async).

    ``run``, ``send``, ``events``, ``history``, ``approve``, ``reject`` and
    ``defer`` talk to the agent. Every other call (``checkpoint``, ``fork``,
    ``rollback``, ``pause``, ``resume``, ``refresh``, ``wait_until_ready``,
    ``update_config``, ``exec``, ``destroy``) is the harness session's own
    method. Their errors are sandbox errors, by HTTP status.
    """

    def __init__(self, session: AsyncAgentSession) -> None:
        self._session = session
        self._handler: Optional[ApprovalHandler] = None

    def __call__(self, *args: Any, **kwargs: Any) -> "AgentHandle":
        """``box.agent()`` is the handle itself. Attaching an agent after create is not built."""
        if args or kwargs:
            raise UnsupportedError(
                "attaching an agent after create is not supported: the harness is fixed "
                "when the session is created. Pass `agent` to Sandbox.create instead."
            )
        return self

    async def run(
        self,
        text: str,
        *,
        on_text: Optional[Callable[[str], Any]] = None,
        on_approval: Optional[ApprovalHandler] = None,
        timeout: Optional[float] = 300.0,
    ) -> RunResult:
        """Sends a prompt and returns when the turn ends.

        ``on_text`` gets the answer as it streams. ``on_approval`` answers requests
        (``req.approve()``, ``req.reject(reason)`` or ``req.defer()``); without it
        the handler from :meth:`on_approval` is used. A request nobody answers stays pending.
        """
        handler = on_approval or self._handler
        stream = await via_harness(
            self._session.run_streamed, text, hitl=None, timeout=timeout
        )
        try:
            async for event in stream:
                if event.type == AgentEventType.TOKEN and on_text:
                    await _maybe_await(on_text(event.text))
                elif event.type == AgentEventType.HITL_REQUESTED and handler:
                    request = ApprovalRequest(event)
                    await _maybe_await(handler(request))
                    if request.outcome and request.id:
                        await self.resolve_approval(
                            request.id, request.outcome, request.reason
                        )
        except Exception as err:
            mapped = from_harness_error(err)
            if mapped is err:
                raise
            raise mapped from err
        return stream.result

    def on_approval(self, handler: Optional[ApprovalHandler]) -> "AgentHandle":
        """Sets the handler :meth:`run` uses for approvals when the call passes none. Returns the handle."""
        self._handler = handler
        return self

    async def approve(self, request_id: str, reason: Optional[str] = None) -> None:
        """Approves a request by its id, from any process that can read the session."""
        await self.resolve_approval(request_id, "approve", reason)

    async def reject(self, request_id: str, reason: Optional[str] = None) -> None:
        """Rejects a request by its id."""
        await self.resolve_approval(request_id, "reject", reason)

    async def defer(self, request_id: str, reason: Optional[str] = None) -> None:
        """Leaves a request for a person: it stays pending."""
        await self.resolve_approval(request_id, "defer", reason)

    async def resolve_approval(
        self, request_id: str, outcome: str, reason: Optional[str] = None
    ) -> None:
        """Answers an approval request by its id with ``approve``, ``reject`` or ``defer``."""
        if outcome not in _OUTCOMES:
            raise SandboxError('outcome must be "approve", "reject" or "defer"')
        await via_harness(
            self._session.resolve_hitl,
            request_id,
            outcome=_OUTCOMES[outcome],
            reason=reason,
            source=ResolutionSource.OUT_OF_BAND,
        )

    async def send(self, text: str) -> Optional[str]:
        """Sends a prompt without waiting. Returns the run id."""
        sent = await via_harness(self._session.send_input, text)
        return (getattr(sent, "get", lambda *_: None))("run_id")

    async def events(self, **options: Any) -> Any:
        """The live event stream: ``async for`` over it, and ``await close()`` it to disconnect.

        Takes the harness ``stream`` options, such as ``replay_from``. There is no ``timeout``
        option: the feed stays open, so close it yourself (a timer, or leave the loop).
        """
        return await via_harness(self._session.stream, **options)

    async def history(self, *, before: str, limit: Optional[int] = None) -> Any:
        """One page of events older than the event id ``before``, oldest first.

        ``before`` is required: the API only pages backwards from an event id. To read the
        newest events, iterate :meth:`events`, which replays them first.
        """
        return await via_harness(self._session.history, before=before, limit=limit)

    def cancel(self, run_id: Optional[str] = None) -> Any:
        """Not built: the Hosted Agents API this SDK calls has no cancel."""
        raise UnsupportedError(
            "agent.cancel is not supported: the sessions API has no cancel"
        )

    def detach(self) -> Any:
        """Not built: the agent is fixed when the session is created, so it cannot be detached."""
        raise UnsupportedError(
            "agent.detach is not supported: the agent is fixed when the session is created"
        )

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        member = getattr(self._session, _ALIASES.get(name, name))
        if not inspect.iscoroutinefunction(member):
            return member

        async def call(*args: Any, **kwargs: Any) -> Any:
            return await via_harness(member, *args, **kwargs)

        call.__name__ = name
        call.__doc__ = member.__doc__
        return call

    def __repr__(self) -> str:
        return "AgentHandle(session_id=%r)" % self._session.session_id


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


class AgentSandbox:
    """A sandbox with an agent in it, from ``Sandbox.create(agent=...)`` or ``Sandbox.get_session(id)`` (async).

    ``kind`` is ``"session"``. ``box.agent`` is the harness API, and every other
    ``box.<call>`` is the sandbox API. ``kill()`` destroys the session, which
    deletes its sandbox and saved config. Use ``async with`` to do that at the
    end of the block.
    """

    #: Tells this apart from a bare :class:`~pydo.aio.sandbox.Sandbox`, which has ``kind == "sandbox"``.
    kind = "session"

    def __init__(self, client: Any, session: AsyncAgentSession) -> None:
        self._client = client
        self._session = session
        #: The harness API: :class:`AgentHandle`.
        self.agent = AgentHandle(session)

    def __repr__(self) -> str:
        return "AgentSandbox(session_id=%r, status=%r)" % (self.session_id, self.status)

    @property
    def session_id(self) -> str:
        return self._session.session_id

    @property
    def sandbox_id(self) -> str:
        """The sandbox every ``box.<call>`` is made on. A rollback replaces it, so this reads the session each time."""
        sandbox_id = (getattr(self._session.info, "get", lambda *_: None))("sandbox_id")
        if not sandbox_id:
            raise SandboxError(
                "session %s has no sandbox yet: call await box.agent.wait_until_ready() first"
                % self.session_id
            )
        return sandbox_id

    @property
    def status(self) -> Optional[str]:
        """The raw session status, such as ``SESSION_STATUS_READY``. The session's record, not an API call."""
        return self._session.status

    @property
    def commands(self) -> Commands:
        """Start, list and stream the commands running in this sandbox. The sandbox API."""
        return Commands(self._client, self.sandbox_id)

    @property
    def processes(self) -> Commands:
        """The background commands: ``box.processes.list()``. The sandbox API."""
        return self.commands

    @property
    def files(self) -> Files:
        """Read, write and manage the files in this sandbox. The sandbox API."""
        return Files(self._client, self.sandbox_id)

    @property
    def exec(self) -> Exec:
        """Run processes in this sandbox: ``await box.exec("ls", check=True)``. The sandbox API."""
        return Exec(self._client, self.sandbox_id)

    def exec_stream(self, command: Any, **options: Any) -> ExecStream:
        """Runs a command and streams its output as it arrives: ``async for chunk in box.exec_stream("npm ci")``. The sandbox API."""
        return self.exec.stream(command, **options)

    async def spawn(self, command: str, **options: Any) -> Any:
        """Starts a shell command (``bash -lc``) in the background and returns while it runs. The sandbox API."""
        return await self.commands.start("bash", args=["-lc", command], **options)

    async def get_info(self) -> SandboxInfo:
        """Reads the sandbox record. The sandbox API. For the session record use ``await box.agent.refresh()``."""
        return to_info(await _call(self._client.sandboxes.get, self.sandbox_id))

    async def is_running(self) -> bool:
        """True when the sandbox is running right now. The sandbox API."""
        return (await self.get_info()).state == _t.RUNNING

    async def pause(self) -> SandboxInfo:
        """Pauses the sandbox. The sandbox API."""
        return to_info(await _call(self._client.sandboxes.post_pause, self.sandbox_id))

    async def resume(self) -> SandboxInfo:
        """Resumes a paused sandbox. The sandbox API."""
        return to_info(await _call(self._client.sandboxes.post_resume, self.sandbox_id))

    async def create_snapshot(
        self, *, name: Optional[str] = None, ttl: Optional[str] = None
    ) -> Snapshot:
        """Starts a snapshot of this sandbox. The sandbox API. See :meth:`pydo.aio.sandbox.Sandbox.create_snapshot`."""
        body = _snap.create_body(name, ttl)
        return await _create_snapshot(self._client, self.sandbox_id, body, False)

    async def trigger(
        self,
        name: str,
        prompt: str,
        *,
        cron: Optional[str] = None,
        webhook: Optional[str] = None,
        timezone: Optional[str] = None,
        output: Any = None,
        pause: bool = False,
    ) -> Any:
        """Runs this session's agent on a schedule or from a webhook.

        The trigger is bound to this session: each run resumes it, so the agent
        keeps its files and history. Pass ``pause=True`` to pause the session
        first. ``cron`` returns the trigger record; ``webhook`` returns a
        :class:`~pydo.sandbox.WebhookTrigger`, whose ``setup.secret`` is shown
        only once. The harness API.
        """
        _agent.check_trigger_request(name, prompt, cron, webhook, "box.trigger")
        body = _agent.trigger_body(
            name, prompt, cron, webhook, timezone, output, session_id=self.session_id
        )
        if pause:
            await via_harness(self._session.pause)
        return await create_trigger(self._client, body)

    async def kill(self) -> bool:
        """Destroys the session for good. Returns ``False`` when it is already gone.

        This is the one call that goes to the harness API instead of the sandbox
        API: it deletes the sandbox and the config saved for the session, and
        revokes its managed key. Deleting only the sandbox would leave those behind.
        """
        try:
            await via_harness(self._session.destroy)
            destroyed = True
        except NotFoundError:
            destroyed = False
        await self._delete_config()
        return destroyed

    async def delete(self, *, purge_history: bool = False) -> bool:
        """The same as :meth:`kill`. ``purge_history`` is refused: no API purges a session's records yet."""
        if purge_history:
            raise UnsupportedError(
                "box.delete: `purge_history` is not supported: no API purges a session's records yet"
            )
        return await self.kill()

    async def _delete_config(self) -> None:
        config_id = (getattr(self._session.info, "get", lambda *_: None))("config_id")
        if not config_id:
            return
        try:
            await via_harness(self._client.agents.configs.delete, config_id)
        except (NotFoundError, ConflictError):
            pass  # already gone, or a fork still uses it and deletes it when it is destroyed

    async def close(self) -> None:
        """Closes the HTTP connection. Does not destroy the session."""
        await self._client.close()

    async def __aenter__(self) -> "AgentSandbox":
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        """Destroys the session and closes the connection."""
        try:
            await self.kill()
        finally:
            await self.close()
