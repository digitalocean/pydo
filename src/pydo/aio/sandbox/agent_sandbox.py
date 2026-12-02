# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""A sandbox created from an agent manifest (async). See :mod:`pydo.sandbox.agent_sandbox`.

``box.exec``, ``pause`` and ``resume`` run through the harness session. The other
sandbox API calls raise :class:`~pydo.sandbox.UnsupportedError`, and ``kill`` and
``delete`` destroy the session. ``box.agent.<call>`` is the harness API.

.. code-block:: python

    async with await Sandbox.create(agent=Agent("opencode", model="anthropic-claude-sonnet-5.5")) as box:
        await box.exec("pytest -x", check=True)           # the harness exec
        await box.agent.run("Fix the failing test")       # harness API
        await box.agent.checkpoint()                      # harness API
"""

import inspect
import time
from typing import Any, Awaitable, Callable, Mapping, Optional, Union

from azure.core.exceptions import ServiceResponseError

from pydo.agents.custom_models import HITLOutcome, ResolutionSource
from pydo.agents.session import AgentEventType, RunResult
from pydo.aio.agents.session import AsyncAgentSession
from pydo.sandbox import _agent, _exec
from pydo.sandbox._agent import ApprovalRequest
from pydo.sandbox._exec import Command, ExecResult
from pydo.sandbox.errors import (
    ConflictError,
    NotFoundError,
    SandboxError,
    UnsupportedError,
    from_harness_error,
)

from ._transport import via_harness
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


class AgentExec:
    """``box.exec`` on an agent sandbox: runs through the harness session's exec (async).

    ``await box.exec("pytest -x")`` and ``await box.exec.run(...)`` return the same
    result a sandbox exec does. The harness exec takes ``cwd`` and ``timeout`` only:
    ``env``, ``stdin``, the output callbacks, ``pty``, streaming and ``start`` raise
    :class:`~pydo.sandbox.UnsupportedError`.

    The command runs as the ``agent`` user by default, so files it creates under
    ``/workspace`` are writable by the agent (the harness exec itself runs as root).
    Pass ``user="root"`` to run as root. This assumes the harness template's agent
    user is named ``agent``: it is the constant ``AGENT_USER`` in ``_agent.py``.
    """

    def __init__(self, session: AsyncAgentSession) -> None:
        self._session = session

    async def __call__(
        self,
        command: Command,
        *,
        cwd: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
        env_vars: Optional[Mapping[str, str]] = None,
        timeout: Union[int, str, None] = None,
        timeout_seconds: Optional[int] = None,
        check: bool = False,
        stdin: Any = None,
        on_stdout: Optional[Callable[[str], Any]] = None,
        on_stderr: Optional[Callable[[str], Any]] = None,
        pty: Any = None,
        user: str = _agent.AGENT_USER,
    ) -> ExecResult:
        """Runs a command and waits for it to exit: ``await box.exec("pytest -x")``.

        A string runs as ``bash -lc <command>``; a list is the argv. A non-zero
        exit is returned; with ``check=True`` it raises :class:`~pydo.sandbox.CommandError`.
        """
        result = await self.run(
            command,
            cwd=cwd,
            env=env,
            env_vars=env_vars,
            timeout=timeout,
            timeout_seconds=timeout_seconds,
            stdin=stdin,
            on_stdout=on_stdout,
            on_stderr=on_stderr,
            pty=pty,
            user=user,
        )
        return _exec.check_result(result, check)

    async def run(
        self,
        command: Command,
        *,
        cwd: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
        env_vars: Optional[Mapping[str, str]] = None,
        timeout: Union[int, str, None] = None,
        timeout_seconds: Optional[int] = None,
        stdin: Any = None,
        on_stdout: Optional[Callable[[str], Any]] = None,
        on_stderr: Optional[Callable[[str], Any]] = None,
        pty: Any = None,
        user: str = _agent.AGENT_USER,
    ) -> ExecResult:
        """Runs a command and waits for it to exit. A non-zero exit code is returned, not raised."""
        argv, cwd, seconds = _agent.exec_call(
            command,
            cwd,
            timeout,
            timeout_seconds,
            {
                "env": env,
                "env_vars": env_vars,
                "stdin": stdin,
                "on_stdout": on_stdout,
                "on_stderr": on_stderr,
                "pty": pty,
            },
            user,
        )
        started = time.monotonic()
        try:
            raw = await via_harness(
                self._session.exec,
                *argv,
                workdir=cwd,
                timeout_seconds=seconds,
                timeout=_agent.http_timeout(seconds),
            )
        except SandboxError as err:
            if seconds and isinstance(err.__cause__, ServiceResponseError):
                # the harness never answered within the command timeout
                raise _exec.stalled_error() from err.__cause__
            raise
        return _agent.exec_result(raw, started)

    def stream(self, *args: Any, **options: Any) -> Any:
        """Not built: the harness exec returns when the command exits."""
        raise _agent.exec_refused_stream("stream")

    def start(self, *args: Any, **options: Any) -> Any:
        """Not built: the harness exec has no stdin, PTY or session to attach to."""
        raise _agent.exec_refused_stream("start")


class AgentSandbox:
    """A sandbox with an agent in it, from ``Sandbox.create(agent=...)`` or ``Sandbox.get_session(id)`` (async).

    ``kind`` is ``"session"``. ``box.agent`` is the harness API. ``box.exec``,
    ``pause()`` and ``resume()`` run through it too; the other sandbox API calls
    raise :class:`~pydo.sandbox.UnsupportedError`. ``kill()`` destroys the session, which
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
        """The session's sandbox. A rollback replaces it, so this reads the session each time."""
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
    def exec(self) -> AgentExec:
        """Run a command through the harness session: ``await box.exec("ls", check=True)``. The harness API."""
        return AgentExec(self._session)

    @property
    def commands(self) -> Any:
        """Not supported on an agent sandbox."""
        raise _agent.not_on_agent_sandbox("commands")

    @property
    def processes(self) -> Any:
        """Not supported on an agent sandbox."""
        raise _agent.not_on_agent_sandbox("processes")

    @property
    def files(self) -> Any:
        """Not supported on an agent sandbox: use ``box.agent.upload_file`` and ``box.agent.download_file``."""
        raise _agent.not_on_agent_sandbox("files")

    def exec_stream(self, *args: Any, **options: Any) -> Any:
        """Not supported on an agent sandbox."""
        raise _agent.not_on_agent_sandbox("exec_stream")

    def spawn(self, *args: Any, **options: Any) -> Any:
        """Not supported on an agent sandbox."""
        raise _agent.not_on_agent_sandbox("spawn")

    def get_info(self) -> Any:
        """Not supported on an agent sandbox: use ``await box.agent.refresh()`` or ``box.status``."""
        raise _agent.not_on_agent_sandbox("get_info")

    def is_running(self) -> Any:
        """Not supported on an agent sandbox: use ``await box.agent.refresh()`` or ``box.status``."""
        raise _agent.not_on_agent_sandbox("is_running")

    async def pause(self) -> Any:
        """Pauses the session, as ``box.agent.pause()`` does. Returns the harness response."""
        return await via_harness(self._session.pause)

    async def resume(self) -> Any:
        """Resumes the session, as ``box.agent.resume()`` does. Returns the harness response."""
        return await via_harness(self._session.resume)

    def create_snapshot(self, *args: Any, **options: Any) -> Any:
        """Not supported on an agent sandbox."""
        raise _agent.not_on_agent_sandbox("create_snapshot")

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

        This deletes the sandbox and the config saved for the session, and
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
