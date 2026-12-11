# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""A sandbox created with an agent (async). See :mod:`pydo.sandbox.agent_sandbox`.

``box.<call>`` is the ordinary sandbox API of a bare :class:`~pydo.aio.sandbox.Sandbox`
(``exec``, ``files``, ``commands``, ``pause``, ``create_snapshot``, ``kill``, ...).
``box.agent.<call>`` is the agent, on the sandbox's ``agent/`` routes. The sandbox id is
also the agent's session id.

.. code-block:: python

    async with await Sandbox.create(agent=Agent("opencode", model="anthropic-claude-sonnet-5.5")) as box:
        await box.exec("pytest -x", check=True)       # the sandbox API
        await box.agent.run("Fix the failing test")   # the agent
"""

import asyncio
import inspect
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union

from pydo.agents.session import AgentEventType, RunResult
from pydo.aio.agents.custom_sessions import AsyncHarnessEventStream
from pydo.aio.agents.session import AsyncAgentSession
from pydo.custom_extensions import AsyncSSEStream
from pydo.sandbox import _agent
from pydo.sandbox._agent import AgentHistory, ApprovalRequest, RunCollector
from pydo.sandbox.errors import SandboxError, UnsupportedError, from_harness_error

from ._transport import call as _call, open_agent_events, via_harness
from .triggers import create_trigger

#: ``box.agent`` names the harness session calls under the spec's names.
_ALIASES = {"checkpoint": "create_checkpoint", "port_forward": "port_forward_url"}

#: An approval handler may be a plain function or a coroutine function.
ApprovalHandler = Callable[[ApprovalRequest], Union[Any, Awaitable[Any]]]


class AgentEvents:
    """The agent's live event feed: ``async for`` over it, and ``await close()`` it to disconnect.

    Delivery is at-least-once, so an event seen twice is yielded once (by ``event_id``).
    ``last_event_id`` is the newest event yielded: pass it as ``last_event_id`` to
    ``box.agent.events`` to resume after a dropped connection.
    """

    def __init__(self, response: Any) -> None:
        self._stream = AsyncHarnessEventStream(AsyncSSEStream(response))
        self._seen: set = set()
        #: The id of the newest event yielded, or ``None``.
        self.last_event_id: Optional[str] = None

    @property
    def has_more(self) -> Optional[bool]:
        """What the server said about events beyond a ``replay_only`` slice, or ``None``."""
        return self._stream.has_more

    async def __aiter__(self) -> Any:
        try:
            async for event in self._stream:
                event_id = event.get("event_id")
                if event_id:
                    if event_id in self._seen:
                        continue
                    self._seen.add(event_id)
                    self.last_event_id = event_id
                yield event
        except Exception as err:  # pylint: disable=broad-except
            mapped = from_harness_error(err)
            if mapped is err:
                raise
            raise mapped from err

    async def close(self) -> None:
        await self._stream.close()

    async def __aenter__(self) -> "AgentEvents":
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        await self.close()


class AgentHandle:
    """``box.agent``: the agent in the sandbox (async).

    ``run``, ``send``, ``events``, ``history``, ``cancel``, ``approve``, ``reject``
    and ``defer`` use the sandbox's ``agent/`` routes. ``pause``, ``resume`` and
    ``destroy`` are the sandbox's own. Every other call (``checkpoint``, ``fork``,
    ``rollback``, ``refresh``, ``wait_until_ready``, ``update_config``,
    ``upload_file``, ``download_file``, ``port_forward``, ...) is the Hosted Agents
    session API with the sandbox id as the session id. Their errors are sandbox
    errors, by HTTP status.
    """

    def __init__(self, box: "AgentSandbox") -> None:
        self._box = box
        self._handler: Optional[ApprovalHandler] = None
        self._session: Optional[AsyncAgentSession] = None

    def __call__(self, *args: Any, **kwargs: Any) -> "AgentHandle":
        """``box.agent()`` is the handle itself. Attaching an agent after create is not built."""
        if args or kwargs:
            raise UnsupportedError(
                "attaching an agent after create is not supported: the agent is fixed "
                "when the sandbox is created. Pass `agent` to Sandbox.create instead."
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
        the handler from :meth:`on_approval` is used. A request nobody answers stays
        pending. After ``timeout`` seconds (``None`` waits for ever) the result has
        ``status == "timeout"`` and the run keeps going: read it from :meth:`events`.
        """
        handler = on_approval or self._handler
        events = await self._open_events()
        try:
            collector = RunCollector(await self.send(text))

            async def read() -> None:
                async for raw in events:
                    event = collector.feed(raw)
                    if event is None:
                        continue
                    if event.type == AgentEventType.TOKEN and on_text:
                        await _maybe_await(on_text(event.text))
                    elif event.type == AgentEventType.HITL_REQUESTED and handler:
                        request = ApprovalRequest(event)
                        await _maybe_await(handler(request))
                        if request.outcome and request.id:
                            await self.resolve_approval(
                                request.id, request.outcome, request.reason
                            )
                    if collector.done(event):
                        return

            try:
                await asyncio.wait_for(read(), timeout or None)
            except asyncio.TimeoutError:
                collector.status = "timeout"
            return collector.result()
        finally:
            await events.close()

    def on_approval(self, handler: Optional[ApprovalHandler]) -> "AgentHandle":
        """Sets the handler :meth:`run` uses for approvals when the call passes none. Returns the handle."""
        self._handler = handler
        return self

    async def approve(self, request_id: str, reason: Optional[str] = None) -> None:
        """Approves a request by its id, from any process that can reach the sandbox."""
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
        """Answers an approval request by its id with ``approve``, ``reject`` or ``defer``.

        An id that is unknown or no longer pending raises :class:`~pydo.sandbox.NotFoundError`.
        """
        if not request_id or not str(request_id).strip():
            raise SandboxError("agent.%s: `request_id` is required" % outcome)
        await _call(
            self._box._client.sandboxes.post_agent_approvals,  # pylint: disable=protected-access
            self._box.sandbox_id,
            request_id,
            _agent.approval_body(outcome, reason),
        )

    async def send(self, text: str) -> Optional[str]:
        """Sends a prompt without waiting. Returns the run id."""
        if not isinstance(text, str) or not text.strip():
            raise SandboxError("agent.send: `text` must not be empty")
        sent = await _call(
            self._box._client.sandboxes.post_agent_runs,  # pylint: disable=protected-access
            self._box.sandbox_id,
            {"text": text},
        )
        return (getattr(sent, "get", lambda *_: None))("run_id") or None

    async def events(
        self,
        *,
        replay_from: Optional[str] = None,
        cursor: Optional[str] = None,
        last_event_id: Optional[str] = None,
        device_id: Optional[str] = None,
    ) -> AgentEvents:
        """The live event stream: ``async for`` over it, and ``await close()`` it to disconnect.

        It replays the newest events, then goes live. ``last_event_id`` (or ``cursor``)
        resumes after an event. There is no ``timeout`` option: the feed stays open, so
        close it yourself. Events seen twice are yielded once.
        """
        return await self._open_events(
            replay_from=replay_from,
            cursor=cursor,
            last_event_id=last_event_id,
            device_id=device_id,
        )

    async def history(
        self,
        *,
        after: Optional[str] = None,
        before: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> AgentHistory:
        """A slice of the transcript, oldest first: the events after the event id ``after``.

        Without ``after`` it is the newest transcript the server keeps. ``limit`` keeps the
        first ``limit`` events of the slice. Read on with the result's ``next_after``.
        ``before`` is refused: the agent API reads forward only.
        """
        if before is not None:
            raise UnsupportedError(
                "agent.history: `before` is not supported: the agent API reads the transcript "
                "forward. Pass `after=<event id>`, or nothing for the newest events."
            )
        async with await self._open_events(
            replay_only=True, replay_from=after
        ) as stream:
            events = [event async for event in stream]
            return _agent.history_slice(events, stream.has_more, limit)

    async def cancel(self, run_id: Optional[str] = None) -> Dict[str, Any]:
        """Stops the turn in flight, or the run ``run_id``. Returns ``{"outcome": ...}``:
        ``acked``, ``no_turn`` (nothing was running) or ``unsupported`` (this agent cannot be interrupted).
        """
        return await _call(
            self._box._client.sandboxes.post_agent_cancel,  # pylint: disable=protected-access
            self._box.sandbox_id,
            {"run_id": run_id} if run_id else {},
        )

    async def pause(self) -> Any:
        """Pauses the sandbox, as ``box.pause()``."""
        return await self._box.pause()

    async def resume(self) -> Any:
        """Resumes the sandbox, as ``box.resume()``."""
        return await self._box.resume()

    async def destroy(self) -> bool:
        """Deletes the sandbox, as ``box.kill()``."""
        return await self._box.kill()

    def detach(self) -> Any:
        """Not built: the agent is fixed when the sandbox is created, so it cannot be detached."""
        raise UnsupportedError(
            "agent.detach is not supported: the agent is fixed when the sandbox is created"
        )

    async def _open_events(self, **params: Any) -> AgentEvents:
        return AgentEvents(
            await open_agent_events(
                self._box._client,  # pylint: disable=protected-access
                self._box.sandbox_id,
                **_agent.event_params(**params),
            )
        )

    def _harness(self) -> AsyncAgentSession:
        if self._session is None:
            sessions = (
                self._box._client.agents.sessions
            )  # pylint: disable=protected-access
            self._session = AsyncAgentSession(sessions, self._box.sandbox_id)
        return self._session

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        member = getattr(self._harness(), _ALIASES.get(name, name))
        if not inspect.iscoroutinefunction(member):
            return member

        async def call(*args: Any, **kwargs: Any) -> Any:
            return await via_harness(member, *args, **kwargs)

        call.__name__ = name
        call.__doc__ = member.__doc__
        return call

    def __repr__(self) -> str:
        return "AgentHandle(sandbox_id=%r)" % self._box.sandbox_id


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


class AgentSandbox:
    """A sandbox with an agent in it, from ``Sandbox.create(agent=...)`` or ``Sandbox.get_session(id)`` (async).

    ``kind`` is ``"session"``. It wraps a bare :class:`~pydo.aio.sandbox.Sandbox`, so every
    sandbox call works on it. ``box.agent`` is the agent. ``kill()`` deletes the sandbox,
    which ends the agent. Use it as an async context manager to do that at the end of the block.
    """

    #: Tells this apart from a bare :class:`~pydo.aio.sandbox.Sandbox`, which has ``kind == "sandbox"``.
    kind = "session"

    def __init__(self, client: Any, sandbox: Any) -> None:
        self._client = client
        self._sandbox = sandbox
        #: The agent: :class:`AgentHandle`.
        self.agent = AgentHandle(self)

    def __repr__(self) -> str:
        return "AgentSandbox(sandbox_id=%r, status=%r)" % (self.sandbox_id, self.status)

    def __getattr__(self, name: str) -> Any:
        # Everything the sandbox API offers is the bare sandbox's.
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._sandbox, name)

    @property
    def sandbox_id(self) -> str:
        return self._sandbox.sandbox_id

    @property
    def session_id(self) -> str:
        """The agent's session id, which is the sandbox id."""
        return self._sandbox.sandbox_id

    @property
    def status(self) -> str:
        """The sandbox state, such as ``SANDBOX_STATE_RUNNING``. The record from the last read: await ``get_info()`` to update it."""
        return self._sandbox.state

    async def fork(self, *args: Any, **options: Any) -> List[Any]:
        """Starts new sandboxes from the current state of this one. See :meth:`pydo.aio.sandbox.Sandbox.fork`.

        Each started fork is an :class:`AgentSandbox`.
        """
        results = await self._sandbox.fork(*args, **options)
        for result in results:
            if result.sandbox is not None:
                result.sandbox = AgentSandbox(
                    result.sandbox._client, result.sandbox
                )  # pylint: disable=protected-access
        return results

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
        """Runs this sandbox's agent on a schedule or from a webhook.

        The trigger is bound to this sandbox's session: each run resumes it, so the agent
        keeps its files and history. Pass ``pause=True`` to pause the sandbox first.
        ``cron`` returns the trigger record; ``webhook`` returns a
        :class:`~pydo.sandbox.WebhookTrigger`, whose ``setup.secret`` is shown only
        once. The Hosted Agents triggers API.
        """
        _agent.check_trigger_request(name, prompt, cron, webhook, "box.trigger")
        body = _agent.trigger_body(
            name, prompt, cron, webhook, timezone, output, session_id=self.session_id
        )
        if pause:
            await self._sandbox.pause()
        return await create_trigger(self._client, body)

    async def kill(self) -> bool:
        """Deletes the sandbox, and with it the agent. Returns ``False`` when it is already gone."""
        return await self._sandbox.kill()

    async def delete(self, *, purge_history: bool = False) -> bool:
        """The same as :meth:`kill`. ``purge_history`` is refused: no API purges an agent's records yet."""
        if purge_history:
            raise UnsupportedError(
                "box.delete: `purge_history` is not supported: no API purges an agent's records yet"
            )
        return await self.kill()

    async def close(self) -> None:
        """Closes the HTTP connection. Does not delete the sandbox."""
        await self._sandbox.close()

    async def __aenter__(self) -> "AgentSandbox":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        """Deletes the sandbox and closes the connection."""
        await self._sandbox.__aexit__(exc_type, exc, tb)
