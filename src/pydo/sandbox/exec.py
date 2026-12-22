# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Exec in a sandbox: ``/v2/sandboxes/{id}/exec``.

Hand-written; preserved across ``make generate``. The start call streams: the
request goes through the client's pipeline with ``stream=True``, so it keeps the
SDK's auth, retries and User-Agent. stdin and resize use the generated
operations.

Output arrives on the same request as the start, so there is no attach race:
prefer :meth:`Exec.run` over ``commands.run`` for short commands.

.. code-block:: python

    result = sandbox.exec.run("echo hello; exit 3")
    print(result.stdout, result.exit_code)

    with sandbox.exec.start(["cat"]) as session:
        session.write_stdin("hi\\n")
        session.close_stdin()
        print(session.wait().stdout)

A background process keeps running after the call returns:

.. code-block:: python

    proc = sandbox.exec("npm run dev", background=True)
    for event in proc.events():  # replays what it wrote, then follows
        ...
    proc.kill()
    # later, or from another client:
    proc = sandbox.processes.get(proc.exec_id)
    result = proc.wait(check=True)
"""

import codecs
import threading
from collections import deque
from typing import (
    Any,
    Callable,
    Deque,
    Iterator,
    List,
    Literal,
    Mapping,
    Optional,
    Union,
    overload,
)

from azure.core.exceptions import ServiceResponseTimeoutError

from . import _exec as _e
from ._exec import Command, ExecEvent, ExecInfo, ExecResult, ProcessInfo
from ._transport import (
    call as _call,
    get_exec,
    kill_exec,
    list_execs,
    open_exec,
    open_exec_attach,
)
from .errors import (
    TRANSPORT_ERRORS,
    NotFoundError,
    SandboxError,
    build_error,
    transport_error,
)


class Exec:
    """Runs processes in one sandbox and streams their output."""

    def __init__(self, client: Any, sandbox_id: str) -> None:
        self._client = client
        self._sandbox_id = sandbox_id

    @overload
    def __call__(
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
    def __call__(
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

    def __call__(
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
            return self._background(command, cwd, env_vars, timeout_seconds, stdin)
        result = self.run(
            command,
            cwd=cwd,
            env_vars=env_vars,
            timeout_seconds=timeout_seconds,
            stdin=stdin,
            on_stdout=on_stdout,
            on_stderr=on_stderr,
        )
        return _e.check_result(result, check)

    def run(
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

        :keyword stdin: ``str`` or ``bytes`` sent as the process's stdin.
        """
        argv = _e.argv_for(command)
        body = _e.exec_body(argv, cwd, env_vars, timeout_seconds, False, None, stdin)
        session = ExecSession(self._client, self._sandbox_id, _open(self, body))
        try:
            return session.wait(on_stdout=on_stdout, on_stderr=on_stderr)
        finally:
            session.close()

    def start(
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

        :keyword keep_stdin_open: Keep stdin open for :meth:`ExecSession.write_stdin`
            (default ``True``).
        :keyword pty: ``True`` or a mapping of ``rows``, ``cols`` and ``term`` to
            run on a PTY. With a PTY, ``command`` may be omitted for the guest's
            default shell.
        :keyword keep_alive: With a PTY, close the stream without ending the
            process. Reattach with :meth:`attach`, list with :meth:`list`, and
            end with :meth:`kill`.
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
            keep_alive,
        )
        session = ExecSession(
            self._client,
            self._sandbox_id,
            _open(self, body),
            tolerate_stream_end=bool(body.get("keep_alive")),
        )
        if body.get("keep_stdin_open") or "pty" in body:
            try:
                session._read_started()  # pylint: disable=protected-access
            except BaseException:
                session.close()
                raise
        return session

    def _background(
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
            _open(self, body),
            tolerate_stream_end=True,
        )
        try:
            session._read_started()  # pylint: disable=protected-access
        finally:
            session.close()
        if not session.exec_id:
            raise SandboxError("the sandbox did not report an exec ID for the process")
        return Process(
            self._client,
            self._sandbox_id,
            _e.started_info(session.exec_id, argv, cwd),
        )

    def list(self) -> List[ExecInfo]:
        """Lists the background execs and keep_alive PTY execs of the sandbox.

        Exited background execs are listed while they stay readable (5 minutes).
        """
        # pylint: disable=protected-access
        raw = list_execs(self._client, self._sandbox_id) or {}
        return [_e.to_exec_info(item) for item in (raw.get("execs") or [])]

    def attach(self, exec_id: str) -> "ExecSession":
        """Reattaches to a keep_alive PTY and streams its output from now on.

        For a background exec use :meth:`Process.attach`, which replays its output.
        """
        exec_id = _e.require_exec_id(exec_id)
        session = ExecSession(
            self._client,
            self._sandbox_id,
            _open_attach(self._client, self._sandbox_id, exec_id, _PTY_NOT_FOUND),
            tolerate_stream_end=True,
        )
        session.exec_id = exec_id
        try:
            session._read_started()  # pylint: disable=protected-access
        except BaseException:
            session.close()
            raise
        return session

    def kill(self, exec_id: str) -> None:
        """Sends SIGKILL to a keep_alive PTY or a background exec."""
        exec_id = _e.require_exec_id(exec_id)
        # pylint: disable=protected-access
        kill_exec(self._client, self._sandbox_id, exec_id)


def _open(exec_: Exec, body: Any) -> Any:
    # pylint: disable=protected-access
    response = open_exec(exec_._client, exec_._sandbox_id, body)
    if response.status_code >= 400:
        try:
            response.read()
            try:
                parsed = response.json()
            except Exception:  # pylint: disable=broad-except
                parsed = None
            raise build_error(response.status_code, parsed, None, response.headers)
        finally:
            response.close()
    return response


_PTY_NOT_FOUND = (
    "exec %s not found or already exited: output can only be "
    "read while a keep_alive PTY runs"
)
_PROCESS_NOT_FOUND = (
    "exec %s not found: an exec stays readable for 5 minutes after it exits"
)


def _open_attach(client: Any, sandbox_id: str, exec_id: str, not_found: str) -> Any:
    response = open_exec_attach(client, sandbox_id, exec_id)
    if response.status_code >= 400:
        try:
            response.read()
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
            response.close()
    return response


class ExecSession:
    """A process started with :meth:`Exec.start`: read its output, write its stdin.

    Iterate it, or call :meth:`events`, for the output. There is one consumer.
    Use it as a context manager, or call :meth:`close`, to disconnect: the
    process may keep running.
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
        self._lock = threading.Lock()
        #: The exec ID, or ``None`` for a plain exec without stdin or PTY.
        self.exec_id: Optional[str] = None

    def __enter__(self) -> "ExecSession":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def __iter__(self) -> Iterator[ExecEvent]:
        return self.events()

    def close(self) -> None:
        """Disconnects the stream. The process may keep running."""
        if not self._closed:
            self._closed = True
            self._response.close()

    def events(self) -> Iterator[ExecEvent]:
        """Yields the events as they happen.

        ``started`` (with stdin or PTY), ``stdout``, ``stderr``, a leading
        ``truncated`` when a background exec's output was cut, and a final
        ``exit``. Keepalives are dropped. A stream that ends before an ``exit``
        event raises, unless this session was started with ``keep_alive`` or
        via :meth:`Exec.attach` (detach / newer attach).
        """
        while self._buffer:
            yield self._buffer.popleft()
        yield from self._source

    def wait(
        self,
        *,
        on_stdout: Optional[Callable[[str], None]] = None,
        on_stderr: Optional[Callable[[str], None]] = None,
    ) -> ExecResult:
        """Consumes the stream until the process exits and returns its output."""
        text = _e.TextAssembler()
        dropped = 0
        try:
            for event in self.events():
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
            self.close()
        raise SandboxError("stopped waiting for the exec before it exited")

    def write_stdin(self, data: Any, *, eof: bool = False) -> None:
        """Writes ``str`` or ``bytes`` to stdin. ``eof=True`` closes it after.

        The byte offset is tracked for you and concurrent writes are serialized.
        """
        exec_id = self._require_id()
        raw = _e.to_bytes(data) if data else b""
        with self._lock:
            res = _call(
                self._client.sandboxes.post_exec_stdin,
                self._sandbox_id,
                exec_id,
                _e.stdin_body(raw, self._offset, eof),
            )
            self._offset = _e.next_offset(res, self._offset, len(raw))

    def close_stdin(self) -> None:
        """Closes stdin."""
        self.write_stdin(None, eof=True)

    def resize(self, rows: int, cols: int) -> None:
        """Resizes the PTY. ``rows`` and ``cols`` are 1 to 1000."""
        body = _e.resize_body(rows, cols)
        exec_id = self._require_id()
        _call(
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

    def _read_started(self) -> None:
        """Reads the first event, which carries the exec ID."""
        event = next(self._source, None)
        if event is None:  # pragma: no cover - _read raises first
            raise SandboxError(_e.STREAM_ENDED)
        if event.type == "started":
            self.exec_id = event.exec_id
        # Every early event is kept for the consumer, ``started`` included.
        self._buffer.append(event)

    def _read(self) -> Iterator[ExecEvent]:
        reader = _e.JsonObjectReader()
        stream_text = _e.StreamText()
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        exited = False
        try:
            for chunk in self._response.iter_bytes():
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
            self.close()


class Process:
    """A background exec: ``sandbox.exec("npm run dev", background=True)``.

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
        """The state as last read. Call :meth:`refresh` to update it."""
        return self._info

    @property
    def running(self) -> bool:
        """``True`` while the process ran as of the last read (:meth:`refresh`)."""
        return self._info.running

    def refresh(self) -> ProcessInfo:
        """Reads the state from the API: ``state``, ``exit_code``, ``ended_at``."""
        raw = get_exec(self._client, self._sandbox_id, self.exec_id)
        self._info = _e.to_exec_info(raw)
        return self._info

    def attach(self) -> "ExecSession":
        """Opens a stream of the output: replayed from the start, then live.

        Close it, or use it as a context manager, to disconnect: the process
        keeps running. The stream ends with ``exit``.
        """
        session = ExecSession(
            self._client,
            self._sandbox_id,
            _open_attach(
                self._client, self._sandbox_id, self.exec_id, _PROCESS_NOT_FOUND
            ),
        )
        session.exec_id = self.exec_id
        return session

    def events(self) -> Iterator[ExecEvent]:
        """Yields the output events: replayed from the start, then live."""
        session = self.attach()
        try:
            for event in session:
                if event.type == "exit":
                    self._info = _e.exited_info(self._info, event)
                yield event
        finally:
            session.close()

    def wait(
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
            for event in events:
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
            events.close()
        raise SandboxError("stopped waiting for the process before it exited")

    def kill(self) -> None:
        """Sends SIGKILL. Call :meth:`wait` or :meth:`refresh` to see it exit."""
        kill_exec(self._client, self._sandbox_id, self.exec_id)


class Processes:
    """The background execs of one sandbox: ``sandbox.processes``."""

    def __init__(self, client: Any, sandbox_id: str) -> None:
        self._client = client
        self._sandbox_id = sandbox_id

    def list(self) -> List[ProcessInfo]:
        """Lists the background execs and keep_alive PTY execs, running or not.

        An exited background exec is listed for 5 minutes.
        """
        raw = list_execs(self._client, self._sandbox_id) or {}
        return [_e.to_exec_info(item) for item in (raw.get("execs") or [])]

    def get(self, exec_id: str) -> Process:
        """Returns the :class:`Process` for ``exec_id``.

        Raises :class:`~pydo.sandbox.NotFoundError` for an unknown exec, or one
        that exited more than 5 minutes ago.
        """
        process = Process(
            self._client,
            self._sandbox_id,
            ProcessInfo(exec_id=_e.require_exec_id(exec_id)),
        )
        process.refresh()
        return process
