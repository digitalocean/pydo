# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Persistent Python snippets over one keep-alive exec (MSANDBOX-775 MVP).

Hand-written; preserved across ``make generate``. State lasts only while this
client keeps the exec stream open: disconnect, :meth:`CodeInterpreter.close`,
sandbox pause/delete, or the data-plane stream timeout drops the interpreter.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, List, Optional

from .errors import SandboxError

if TYPE_CHECKING:
    from .exec import Exec, ExecSession
    from .sandbox import Sandbox

_DONE = "__DO_SBX_CODE_DONE__"

_BOOTSTRAP = """
import sys, traceback
G = {}
DONE = "%s"
while True:
    header = sys.stdin.readline()
    if not header:
        break
    header = header.strip()
    if not header:
        continue
    try:
        n = int(header)
    except ValueError:
        sys.stderr.write("invalid length header\\n")
        sys.stderr.flush()
        sys.stdout.write(DONE + "\\n")
        sys.stdout.flush()
        continue
    code = sys.stdin.read(n)
    try:
        exec(compile(code, "<sandbox>", "exec"), G, G)
    except SystemExit:
        raise
    except BaseException:
        traceback.print_exc(file=sys.stderr)
        sys.stderr.flush()
    sys.stdout.write(DONE + "\\n")
    sys.stdout.flush()
""" % (_DONE,)


@dataclass
class CodeResult:
    """The outcome of one :meth:`CodeInterpreter.run`."""

    stdout: str
    stderr: str


class CodeInterpreter:
    """Runs Python snippets in one long-lived guest process so variables persist."""

    def __init__(self, exec_: "Exec") -> None:
        self._exec = exec_
        self._session: Optional["ExecSession"] = None
        self._lock = threading.Lock()
        self._closed = False
        self._queue: List[Any] = []
        self._cv = threading.Condition()
        self._thread: Optional[threading.Thread] = None

    def close(self) -> None:
        """Closes the interpreter stream. State is dropped."""
        with self._lock:
            self._closed = True
            if self._session is not None:
                try:
                    self._session.close()
                except Exception:  # noqa: BLE001
                    pass
                self._session = None

    def __enter__(self) -> "CodeInterpreter":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def _ensure_started(self) -> None:
        if self._session is not None:
            return
        session = self._exec.start(
            ["python3", "-u", "-c", _BOOTSTRAP],
            keep_stdin_open=True,
        )
        self._session = session

        def pump() -> None:
            try:
                for event in session.events():
                    with self._cv:
                        self._queue.append(event)
                        self._cv.notify_all()
                    if event.type == "exit":
                        break
            except BaseException as exc:  # noqa: BLE001
                with self._cv:
                    self._queue.append(exc)
                    self._cv.notify_all()
            finally:
                with self._cv:
                    self._queue.append(None)
                    self._cv.notify_all()

        self._thread = threading.Thread(
            target=pump, name="sandbox-code-pump", daemon=True
        )
        self._thread.start()

        # start() already consumed the started event into the session buffer;
        # drain until we see it (or anything else that means ready).
        while True:
            item = self._next(timeout=60.0)
            if item is None:
                raise SandboxError("code interpreter exited before start")
            if isinstance(item, BaseException):
                raise item
            if item.type == "started":
                return
            if item.type == "exit":
                raise SandboxError("code interpreter exited before start")

    def _next(self, timeout: float) -> Any:
        deadline = time.time() + timeout
        with self._cv:
            while not self._queue:
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise SandboxError("timed out waiting for code interpreter event")
                self._cv.wait(timeout=remaining)
            return self._queue.pop(0)

    def run(self, code: str, *, timeout: float = 120.0) -> CodeResult:
        """Execute a Python snippet. Successive calls share globals."""
        if not str(code).strip():
            raise ValueError("code must not be empty")
        with self._lock:
            if self._closed:
                raise SandboxError("code interpreter is closed")
            self._ensure_started()
            assert self._session is not None
            payload = f"{len(code)}\n{code}".encode("utf-8")
            self._session.write_stdin(payload)

            stdout_parts: List[str] = []
            stderr_parts: List[str] = []
            deadline = time.time() + timeout
            while True:
                item = self._next(timeout=max(0.1, deadline - time.time()))
                if item is None:
                    raise SandboxError("code interpreter process exited")
                if isinstance(item, BaseException):
                    raise item
                if item.type == "stdout":
                    text = item.text or item.data.decode("utf-8", errors="replace")
                    stdout_parts.append(text)
                    joined = "".join(stdout_parts)
                    if _DONE in joined:
                        out = joined.split(_DONE, 1)[0]
                        return CodeResult(stdout=out, stderr="".join(stderr_parts))
                elif item.type == "stderr":
                    text = item.text or item.data.decode("utf-8", errors="replace")
                    stderr_parts.append(text)
                elif item.type == "exit":
                    raise SandboxError("code interpreter process exited")


def code_interpreter_for(sandbox: "Sandbox") -> CodeInterpreter:
    """Return a :class:`CodeInterpreter` bound to ``sandbox``."""
    return CodeInterpreter(sandbox.exec)
