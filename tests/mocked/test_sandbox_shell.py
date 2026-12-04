# pylint: disable=missing-function-docstring,redefined-outer-name
# pylint: disable=import-outside-toplevel,invalid-name,missing-class-docstring,too-few-public-methods,unused-argument
"""Tests for ``Sandbox.shell``: the terminal bridge, with a pty and a fake session."""

import io
import os
import queue
import signal
import struct
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from pydo.sandbox import Sandbox, SandboxError
from pydo.sandbox._exec import ExecEvent

termios = pytest.importorskip("termios")
fcntl = pytest.importorskip("fcntl")
pty = pytest.importorskip("pty")
# The shell module needs termios, so it is imported after the skips above.
# pylint: disable-next=wrong-import-position
from pydo.sandbox.shell import NOT_A_TTY, attach_shell  # noqa: E402


class FakeSession:
    def __init__(self, fail_write=False):
        self.q = queue.Queue()
        self.writes = []
        self.resizes = []
        self.closed = False
        self.eof = False
        self.fail_write = fail_write

    def events(self):
        while True:
            event = self.q.get()
            yield event
            if event.type == "exit":
                return

    def write_stdin(self, data, eof=False):
        if self.fail_write:
            raise RuntimeError("boom")
        self.writes.append(bytes(data))

    def close_stdin(self):
        self.eof = True

    def resize(self, rows, cols):
        self.resizes.append((rows, cols))

    def close(self):
        self.closed = True


class FakeExec:
    def __init__(self, session):
        self.session = session
        self.calls = []

    def start(self, command=None, **kwargs):
        self.calls.append((command, kwargs))
        return self.session


class FakeStdin:
    def __init__(self, fd):
        self.fd = fd

    def isatty(self):
        return True

    def fileno(self):
        return self.fd


@pytest.fixture
def term(monkeypatch):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
    out = io.BytesIO()
    monkeypatch.setattr(sys, "stdin", FakeStdin(slave))
    # pytest swaps sys.stdout again when the test body starts, so patch it there.
    yield SimpleNamespace(
        master=master,
        slave=slave,
        out=out,
        patch=lambda: monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=out)),
    )
    os.close(master)
    os.close(slave)


def later(fn, delay=0.3):
    """Runs ``fn`` on a helper thread (attach_shell must own the main thread)."""

    def target():
        time.sleep(delay)
        fn()

    th = threading.Thread(target=target, daemon=True)
    th.start()
    return th


def wait_for(cond, timeout=3):
    deadline = time.time() + timeout
    while not cond() and time.time() < deadline:
        time.sleep(0.02)


def test_not_a_tty_raises(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    with pytest.raises(SandboxError, match="shell requires a local TTY"):
        attach_shell(FakeExec(FakeSession()))
    assert NOT_A_TTY.startswith("shell requires a local TTY")


def test_starts_pty_without_command_and_returns_exit_code(term, monkeypatch):
    monkeypatch.setenv("TERM", "vt100")
    session = FakeSession()
    execer = FakeExec(session)
    session.q.put(ExecEvent(type="stdout", data=b"\xff\x1b[0mhi"))
    session.q.put(ExecEvent(type="exit", exit_code=7))
    before = termios.tcgetattr(term.slave)
    term.patch()
    t0 = time.time()
    code = attach_shell(execer, cwd="/w", env={"A": "1"}, timeout=30)
    assert code == 7
    assert time.time() - t0 < 2  # no keypress needed to return
    command, kwargs = execer.calls[0]
    assert not command
    assert kwargs["pty"] == {"rows": 30, "cols": 100, "term": "vt100"}
    assert kwargs["cwd"] == "/w"
    assert kwargs["env_vars"] == {"A": "1"}
    assert kwargs["timeout_seconds"] == 30
    assert term.out.getvalue() == b"\xff\x1b[0mhi"  # raw bytes, not decoded
    assert session.closed
    assert termios.tcgetattr(term.slave) == before


def test_overrides_and_default_term(term, monkeypatch):
    monkeypatch.delenv("TERM", raising=False)
    session = FakeSession()
    session.q.put(ExecEvent(type="exit", exit_code=0))
    execer = FakeExec(session)
    attach_shell(execer, rows=5, cols=6)
    assert execer.calls[0][1]["pty"] == {
        "rows": 5,
        "cols": 6,
        "term": "xterm-256color",
    }


def test_input_is_forwarded_raw(term):
    session = FakeSession()

    def drive():
        os.write(term.master, b"ls\x03")  # Ctrl-C is a plain byte in raw mode
        wait_for(lambda: session.writes)
        session.q.put(ExecEvent(type="exit", exit_code=0))

    later(drive)
    assert attach_shell(FakeExec(session)) == 0
    assert b"".join(session.writes).endswith(b"\x03")


def test_resize_is_forwarded(term):
    session = FakeSession()

    def drive():
        fcntl.ioctl(term.slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        os.kill(os.getpid(), signal.SIGWINCH)
        wait_for(lambda: session.resizes)
        session.q.put(ExecEvent(type="exit", exit_code=0))

    later(drive)
    attach_shell(FakeExec(session))
    assert session.resizes[0] == (40, 120)


def test_terminal_restored_on_error(term):
    session = FakeSession(fail_write=True)
    before = termios.tcgetattr(term.slave)
    old = signal.getsignal(signal.SIGWINCH)
    later(lambda: os.write(term.master, b"x"))
    with pytest.raises(RuntimeError, match="boom"):
        attach_shell(FakeExec(session))
    assert termios.tcgetattr(term.slave) == before
    assert session.closed
    assert signal.getsignal(signal.SIGWINCH) == old


def test_stream_error_is_raised_and_terminal_restored(term):
    session = FakeSession()
    before = termios.tcgetattr(term.slave)

    def bad():
        raise SandboxError("stream broke")
        yield  # pragma: no cover  # pylint: disable=unreachable

    session.events = bad
    with pytest.raises(SandboxError, match="stream broke"):
        attach_shell(FakeExec(session))
    assert termios.tcgetattr(term.slave) == before


def test_sandbox_shell_wires_exec(monkeypatch):
    seen = {}

    def fake(exec_, **kwargs):
        seen["exec"], seen["kwargs"] = exec_, kwargs
        return 3

    monkeypatch.setattr("pydo.sandbox.shell.attach_shell", fake)
    sb = Sandbox.__new__(Sandbox)
    sb.exec = object()
    assert sb.shell(["sh"], cwd="/w", rows=9) == 3
    assert seen["exec"] is sb.exec
    assert seen["kwargs"]["argv"] == ["sh"]
    assert seen["kwargs"]["rows"] == 9


def test_aio_sandbox_has_no_shell():
    from pydo.aio.sandbox import Sandbox as AioSandbox

    assert not hasattr(AioSandbox, "shell")
