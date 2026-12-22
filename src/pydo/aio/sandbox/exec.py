# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Async exec in a sandbox: ``/v2/sandboxes/{id}/exec``.

Hand-written; preserved across ``make generate``. The async twin of
:mod:`pydo.sandbox.exec`: same names, with ``await`` and ``async for``. The
start call streams through the client's pipeline with ``stream=True``.

Output arrives on the same request as the start, so there is no attach race:
prefer :meth:`Exec.run` over ``commands.run`` for short commands.

.. code-block:: python

    result = await sandbox.exec.run("echo hello; exit 3")
    print(result.stdout, result.exit_code)

    async with await sandbox.exec.start(["cat"]) as session:
        await session.write_stdin("hi\\n")
        await session.close_stdin()
        print((await session.wait()).stdout)

A background process keeps running after the call returns:

.. code-block:: python

    proc = await sandbox.exec("npm run dev", background=True)
    async for event in proc.events():  # replays what it wrote, then follows
        ...
    await proc.kill()
    # later, or from another client:
    proc = await sandbox.processes.get(proc.exec_id)
    result = await proc.wait(check=True)
"""

import asyncio
import codecs
from collections import deque
from typing import (
    Any,
    AsyncIterator,
    Callable,
    Deque,
    List,
    Literal,
    Mapping,
    Optional,
    Union,
    overload,
)

from azure.core.exceptions import ServiceResponseTimeoutError

from pydo.sandbox import _exec as _e
from pydo.sandbox._exec import Command, ExecEvent, ExecInfo, ExecResult, ProcessInfo
from pydo.sandbox.errors import (
    TRANSPORT_ERRORS,
    NotFoundError,
    SandboxError,
    build_error,
    transport_error,
)

from ._transport import (
    call as _call,
    get_exec,
    kill_exec,
    list_execs,
    open_exec,
    open_exec_attach,
)


class Exec:
    """Runs processes in one sandbox and streams their output."""

    def __init__(self, client: Any, sandbox_id: str) -> None:
        self._client = client
        self._sandbox_id = sandbox_id

    @overload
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
        on_stdout: Optional[Callable[[str], None]] = None,
        on_stderr: Optional[Callable[[str], None]] = None,
        background: Literal[False] = False,
    ) -> ExecResult: ...

    @overload
    async def __call__(
        self,
        command: Command,
        *,
        cwd: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
        env_vars: Optional[Mapping[str, str]] = None,
        timeout: Union[int, str, None] = None,
        timeout_seconds: Optional[int] = None,
        background: Literal[True],
    ) -> "Process": ...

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
        on_stdout: Optional[Callable[[str], None]] = None,
        on_stderr: Optional[Callable[[str], None]] = None,
        background: bool = False,
    ) -> Union[ExecResult, "Process"]:
        """Runs a command and waits for it to exit: ``sandbox.exec("pytest -x")``.

        Like :meth:`run`, with ``env`` (alias of ``env_vars``) and ``timeout``
        (alias of ``timeout_seconds``: seconds, or ``"90s"``, ``"10m"``, ``"2h"``).
        A non-zero exit is returned; with ``check=True`` it raises
        :class:`~pydo.sandbox.CommandError`.

        With ``background=True`` the call returns a :class:`Process` as soon as
        the command has started, and the command keeps running. ``timeout`` is
        then the command's lifetime (at most 4 hours; the default is 4 hours).
        ``check``, ``on_stdout``, ``on_stderr`` and ``stdin`` do not apply: pass
        the callbacks and ``check`` to :meth:`Process.wait`.
        """
        env_vars, timeout_seconds = _e.call_options(
            env, env_vars, timeout, timeout_seconds
        )
        if background:
            if check or on_stdout or on_stderr:
                raise SandboxError(
                    "exec: `check`, `on_stdout` and `on_stderr` do not apply "
                    "to `background`: pass them to Process.wait()"
                )
            return await self._background(
                command, cwd, env_vars, timeout_seconds, stdin
            )
        result = await self.run(
            command,
            cwd=cwd,
            env_vars=env_vars,
            timeout_seconds=timeout_seconds,
            stdin=stdin,
            on_stdout=on_stdout,
            on_stderr=on_stderr,
        )
        return _e.check_result(result, check)

    async def run(
        self,
        command: Command,
        *,
        cwd: Optional[str] = None,
        env_vars: Optional[Mapping[str, str]] = None,
        timeout_seconds: Optional[int] = None,
        stdin: Any = None,
        on_stdout: Optional[Callable[[str], None]] = None,
        on_stderr: Optional[Callable[[str], None]] = None,
    ) -> ExecResult:
        """Runs a command and waits for it to exit.

        A string runs as ``bash -lc <command>``; a list is the argv. A non-zero
        exit code is returned in the result, not raised.
        """
        argv = _e.argv_for(command)
        body = _e.exec_body(argv, cwd, env_vars, timeout_seconds, False, None, stdin)
        session = ExecSession(self._client, self._sandbox_id, await _open(self, body))
        try:
            return await session.wait(on_stdout=on_stdout, on_stderr=on_stderr)
        finally:
            await session.close()

    async def start(
        self,
        command: Optional[Command] = None,
        *,
        cwd: Optional[str] = None,
        env_vars: Optional[Mapping[str, str]] = None,
        timeout_seconds: Optional[int] = None,
        stdin: Any = None,
        keep_stdin_open: bool = True,
        pty: Any = None,
        keep_alive: bool = False,
    ) -> "ExecSession":
        """Starts a process for interactive use and returns its session.

        See :meth:`pydo.sandbox.exec.Exec.start`.
        """
        argv = _e.argv_for(command, pty=bool(pty) or pty == {})
        body = _e.exec_body(
            argv,
            cwd,
            env_vars,
            timeout_seconds,
            keep_stdin_open,
            pty,
            stdin,
            keep_alive=keep_alive,
        )
        session = ExecSession(
            self._client,
            self._sandbox_id,
            await _open(self, body),
            tolerate_stream_end=bool(body.get("keep_alive")),
        )
        if body.get("keep_stdin_open") or "pty" in body:
            try:
                await session._read_started()  # pylint: disable=protected-access
            except BaseException:
                await session.close()
                raise
        return session

    async def _background(
        self,
        command: Command,
        cwd: Optional[str],
        env_vars: Optional[Mapping[str, str]],
        timeout_seconds: Optional[int],
        stdin: Any,
    ) -> "Process":
        argv = _e.argv_for(command)
        body = _e.exec_body(
            argv, cwd, env_vars, timeout_seconds, stdin=stdin, background=True
        )
        session = ExecSession(
            self._client,
            self._sandbox_id,
            await _open(self, body),
            tolerate_stream_end=True,
        )
        try:
            await session._read_started()  # pylint: disable=protected-access
        finally:
            await session.close()
        if not session.exec_id:
            raise SandboxError("the sandbox did not report an exec ID for the process")
        return Process(
            self._client,
            self._sandbox_id,
            _e.started_info(session.exec_id, argv, cwd),
        )

    async def list(self) -> List[ExecInfo]:
        """Lists the background execs and keep_alive PTY execs of the sandbox.

        Exited background execs are listed while they stay readable (5 minutes).
        """
        # pylint: disable=protected-access
        res = await list_execs(self._client, self._sandbox_id) or {}
        return [_e.to_exec_info(item) for item in res.get("execs") or []]

    async def attach(self, exec_id: str) -> "ExecSession":
        """Reattaches to a keep_alive PTY and streams its output from now on.

        For a background exec use :meth:`Process.attach`, which replays its output.
        """
        exec_id = _e.require_exec_id(exec_id)
        session = ExecSession(
            self._client,
            self._sandbox_id,
            await _open_attach(self._client, self._sandbox_id, exec_id, _PTY_NOT_FOUND),
            tolerate_stream_end=True,
        )
        session.exec_id = exec_id
        try:
            await session._read_started()  # pylint: disable=protected-access
        except BaseException:
            await session.close()
            raise
        return session

    async def kill(self, exec_id: str) -> None:
        """Sends SIGKILL to a keep_alive PTY or a background exec."""
        exec_id = _e.require_exec_id(exec_id)
        # pylint: disable=protected-access
        await kill_exec(self._client, self._sandbox_id, exec_id)


async def _open(exec_: Exec, body: Any) -> Any:
    # pylint: disable=protected-access
    response = await open_exec(exec_._client, exec_._sandbox_id, body)
    if response.status_code >= 400:
        try:
            await response.read()
            try:
                parsed = response.json()
            except Exception:  # pylint: disable=broad-except
                parsed = None
            raise build_error(response.status_code, parsed, None, response.headers)
        finally:
            await response.close()
    return response


_PTY_NOT_FOUND = (
    "exec %s not found or already exited: output can only be "
    "read while a keep_alive PTY runs"
)
_PROCESS_NOT_FOUND = (
    "exec %s not found: an exec stays readable for 5 minutes after it exits"
)


async def _open_attach(
    client: Any, sandbox_id: str, exec_id: str, not_found: str
) -> Any:
    response = await open_exec_attach(client, sandbox_id, exec_id)
    if response.status_code >= 400:
        try:
            await response.read()
            try:
                parsed = response.json()
            except Exception:  # pylint: disable=broad-except
                parsed = None
            err = build_error(response.status_code, parsed, None, response.headers)
            if isinstance(err, NotFoundError):
                raise NotFoundError(
                    not_found % exec_id,
                    status=err.status,
                    code=err.code,
                    request_id=err.request_id,
                )
            raise err
        finally:
            await response.close()
    return response


class ExecSession:
    """A process started with :meth:`Exec.start`: read its output, write its stdin.

    Use ``async for`` (or :meth:`events`) for the output. There is one consumer.
    Use it as an ``async with`` block, or await :meth:`close`, to disconnect:
    the process may keep running.
    """

    def __init__(
        self,
        client: Any,
        sandbox_id: str,
        response: Any,
        *,
        tolerate_stream_end: bool = False,
    ) -> None:
        self._client = client
        self._sandbox_id = sandbox_id
        self._response = response
        self._closed = False
        # keep_alive detach ends the stream without an exit event.
        self._tolerate_stream_end = tolerate_stream_end
        self._buffer: Deque[ExecEvent] = deque()
        self._source = self._read()
        self._offset = 0
        self._lock = asyncio.Lock()
        #: The exec ID, or ``None`` for a plain exec without stdin or PTY.
        self.exec_id: Optional[str] = None

    async def __aenter__(self) -> "ExecSession":
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        await self.close()

    def __aiter__(self) -> AsyncIterator[ExecEvent]:
        return self.events()

    async def close(self) -> None:
        """Disconnects the stream. The process may keep running."""
        if not self._closed:
            self._closed = True
            await self._response.close()

    async def events(self) -> AsyncIterator[ExecEvent]:
        """Yields the events as they happen (``async for``).

        ``started`` (with stdin or PTY), ``stdout``, ``stderr``, a leading
        ``truncated`` when a background exec's output was cut, and a final
        ``exit``. A stream that ends before an ``exit`` event raises, because
        the outcome is unknown.
        """
        while self._buffer:
            yield self._buffer.popleft()
        async for event in self._source:
            yield event

    async def wait(
        self,
        *,
        on_stdout: Optional[Callable[[str], None]] = None,
        on_stderr: Optional[Callable[[str], None]] = None,
    ) -> ExecResult:
        """Consumes the stream until the process exits and returns its output."""
        text = _e.TextAssembler()
        dropped = 0
        events = self.events()
        try:
            async for event in events:
                if event.type in ("stdout", "stderr"):
                    chunk = text.feed(event)  # type: ignore[arg-type]
                    callback = on_stdout if event.type == "stdout" else on_stderr
                    if chunk and callback:
                        callback(chunk)
                elif event.type == "truncated":
                    dropped += event.dropped_bytes or 0
                elif event.type == "exit":
                    return _e.result_from(event, text, dropped)
        finally:
            await events.aclose()
            await self.close()
        raise SandboxError("stopped waiting for the exec before it exited")

    async def write_stdin(self, data: Any, *, eof: bool = False) -> None:
        """Writes ``str`` or ``bytes`` to stdin. ``eof=True`` closes it after.

        The byte offset is tracked for you and concurrent writes are serialized.
        """
        exec_id = self._require_id()
        raw = _e.to_bytes(data) if data else b""
        async with self._lock:
            res = await _call(
                self._client.sandboxes.post_exec_stdin,
                self._sandbox_id,
                exec_id,
                _e.stdin_body(raw, self._offset, eof),
            )
            self._offset = _e.next_offset(res, self._offset, len(raw))

    async def close_stdin(self) -> None:
        """Closes stdin."""
        await self.write_stdin(None, eof=True)

    async def resize(self, rows: int, cols: int) -> None:
        """Resizes the PTY. ``rows`` and ``cols`` are 1 to 1000."""
        body = _e.resize_body(rows, cols)
        exec_id = self._require_id()
        await _call(
            self._client.sandboxes.post_exec_resize,
            self._sandbox_id,
            exec_id,
            body,
        )

    def _require_id(self) -> str:
        if not self.exec_id:
            raise SandboxError(
                "this exec has no ID: start it with keep_stdin_open or a pty"
            )
        return self.exec_id

    async def _read_started(self) -> None:
        """Reads the first event, which carries the exec ID."""
        try:
            event = await self._source.__anext__()
        except StopAsyncIteration:
            raise SandboxError(_e.STREAM_ENDED) from None
        if event.type == "started":
            self.exec_id = event.exec_id
        # Every early event is kept for the consumer, ``started`` included.
        self._buffer.append(event)

    async def _read(self) -> AsyncIterator[ExecEvent]:
        reader = _e.JsonObjectReader()
        stream_text = _e.StreamText()
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        exited = False
        try:
            async for chunk in self._response.iter_bytes():
                for raw in reader.push(decoder.decode(chunk)):
                    event = _e.to_exec_event(raw)
                    if event is None:
                        continue
                    for out in stream_text.apply(event):
                        yield out
                    if event.type == "exit":
                        exited = True
                        return
            if not exited and not self._closed and not self._tolerate_stream_end:
                raise SandboxError(_e.STREAM_ENDED)
        except ServiceResponseTimeoutError as err:
            raise _e.stalled_error() from err
        except TRANSPORT_ERRORS as err:
            raise transport_error(err) from err
        finally:
            await self.close()


class Process:
    """A background exec: ``await sandbox.exec("npm run dev", background=True)``.

    The process keeps running when your program disconnects. It holds no
    connection: every :meth:`wait`, :meth:`events` and :meth:`attach` opens a
    stream that replays the retained output (the last 1 MiB) from the start and
    then follows it live. An exited process stays readable for 5 minutes.
    """

    def __init__(self, client: Any, sandbox_id: str, info: ProcessInfo) -> None:
        self._client = client
        self._sandbox_id = sandbox_id
        self._info = info

    def __repr__(self) -> str:
        return "Process(exec_id=%r, state=%r)" % (self.exec_id, self._info.state)

    @property
    def exec_id(self) -> str:
        """The ID of the process."""
        return self._info.exec_id

    @property
    def info(self) -> ProcessInfo:
        """The state as last read. Await :meth:`refresh` to update it."""
        return self._info

    @property
    def running(self) -> bool:
        """``True`` while the process ran as of the last read (:meth:`refresh`)."""
        return self._info.running

    async def refresh(self) -> ProcessInfo:
        """Reads the state from the API: ``state``, ``exit_code``, ``ended_at``."""
        raw = await get_exec(self._client, self._sandbox_id, self.exec_id)
        self._info = _e.to_exec_info(raw)
        return self._info

    async def attach(self) -> "ExecSession":
        """Opens a stream of the output: replayed from the start, then live.

        Close it, or use it as an ``async with`` block, to disconnect: the
        process keeps running. The stream ends with ``exit``.
        """
        session = ExecSession(
            self._client,
            self._sandbox_id,
            await _open_attach(
                self._client, self._sandbox_id, self.exec_id, _PROCESS_NOT_FOUND
            ),
        )
        session.exec_id = self.exec_id
        return session

    async def events(self) -> AsyncIterator[ExecEvent]:
        """Yields the output events: replayed from the start, then live."""
        session = await self.attach()
        events = session.events()
        try:
            async for event in events:
                if event.type == "exit":
                    self._info = _e.exited_info(self._info, event)
                yield event
        finally:
            await events.aclose()
            await session.close()

    async def wait(
        self,
        *,
        on_stdout: Optional[Callable[[str], None]] = None,
        on_stderr: Optional[Callable[[str], None]] = None,
        check: bool = False,
    ) -> ExecResult:
        """Waits for the process to exit and returns its output.

        The output is what the sandbox retained: ``result.dropped_bytes`` says
        how much of the start was cut. A non-zero exit is returned; with
        ``check=True`` it raises :class:`~pydo.sandbox.CommandError`.
        """
        text = _e.TextAssembler()
        dropped = 0
        events = self.events()
        try:
            async for event in events:
                if event.type in ("stdout", "stderr"):
                    chunk = text.feed(event)  # type: ignore[arg-type]
                    callback = on_stdout if event.type == "stdout" else on_stderr
                    if chunk and callback:
                        callback(chunk)
                elif event.type == "truncated":
                    dropped += event.dropped_bytes or 0
                elif event.type == "exit":
                    result = _e.result_from(event, text, dropped)
                    return _e.check_result(result, check)
        finally:
            await events.aclose()
        raise SandboxError("stopped waiting for the process before it exited")

    async def kill(self) -> None:
        """Sends SIGKILL. Await :meth:`wait` or :meth:`refresh` to see it exit."""
        await kill_exec(self._client, self._sandbox_id, self.exec_id)


class Processes:
    """The background execs of one sandbox: ``sandbox.processes``."""

    def __init__(self, client: Any, sandbox_id: str) -> None:
        self._client = client
        self._sandbox_id = sandbox_id

    async def list(self) -> List[ProcessInfo]:
        """Lists the background execs and keep_alive PTY execs, running or not.

        An exited background exec is listed for 5 minutes.
        """
        raw = await list_execs(self._client, self._sandbox_id) or {}
        return [_e.to_exec_info(item) for item in (raw.get("execs") or [])]

    async def get(self, exec_id: str) -> Process:
        """Returns the :class:`Process` for ``exec_id``.

        Raises :class:`~pydo.sandbox.NotFoundError` for an unknown exec, or one
        that exited more than 5 minutes ago.
        """
        process = Process(
            self._client,
            self._sandbox_id,
            ProcessInfo(exec_id=_e.require_exec_id(exec_id)),
        )
        await process.refresh()
        return process
