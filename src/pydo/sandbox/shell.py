# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Interactive shell: bridge the local terminal to a PTY in the sandbox.

Hand-written; preserved across ``make generate``. Sync only: it needs the
local terminal, so there is no ``pydo.aio`` twin.
"""

import os
import select
import sys
import threading
from typing import TYPE_CHECKING, Any, Mapping, Optional

from . import _exec as _e
from .errors import SandboxError

if TYPE_CHECKING:
    from .exec import Exec

NOT_A_TTY = "shell requires a local TTY (run from a terminal, not a pipe)"
NO_POSIX = "shell requires a POSIX terminal"
DEFAULT_TERM = "xterm-256color"
_POLL = 0.1


def _stdin_is_tty() -> bool:
    try:
        return bool(sys.stdin) and sys.stdin.isatty()
    except (ValueError, OSError):
        return False


def attach_shell(
    exec_: "Exec",
    *,
    argv: Optional[_e.Command] = None,
    cwd: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    timeout: Any = None,
    rows: Optional[int] = None,
    cols: Optional[int] = None,
    term: Optional[str] = None,
) -> int:
    """Attaches the local terminal to a PTY in the sandbox and returns the exit code.

    An empty ``argv`` starts the guest's default shell. Raises
    :class:`~pydo.sandbox.SandboxError` when stdin is not a terminal.
    """
    if not _stdin_is_tty():
        raise SandboxError(NOT_A_TTY)
    try:
        import fcntl  # pylint: disable=import-outside-toplevel
        import signal  # pylint: disable=import-outside-toplevel
        import struct  # pylint: disable=import-outside-toplevel
        import termios  # pylint: disable=import-outside-toplevel
        import tty  # pylint: disable=import-outside-toplevel
    except ImportError as err:  # pragma: no cover - Windows
        raise SandboxError(NO_POSIX) from err

    fd = sys.stdin.fileno()

    def size() -> "tuple[int, int]":
        try:
            packed = fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\x00" * 8)
            r, c = struct.unpack("HHHH", packed)[:2]
            if r > 0 and c > 0:
                return int(r), int(c)
        except OSError:
            pass
        return 24, 80

    env_vars, timeout_seconds = _e.call_options(env, None, timeout, None)
    rows0, cols0 = size()
    pty = {
        "rows": rows or rows0,
        "cols": cols or cols0,
        "term": term or os.environ.get("TERM") or DEFAULT_TERM,
    }
    session = exec_.start(
        argv or None,
        cwd=cwd,
        env_vars=env_vars,
        timeout_seconds=timeout_seconds,
        pty=pty,
    )

    out = sys.stdout.buffer
    done = threading.Event()
    winch = threading.Event()
    result: dict = {}

    def pump() -> None:
        try:
            for event in session.events():
                if event.type in ("stdout", "stderr"):
                    out.write(event.data or event.text.encode("utf-8"))
                    out.flush()
                elif event.type == "exit":
                    result["code"] = event.exit_code
                    break
        except BaseException as exc:  # pylint: disable=broad-except
            result["error"] = exc
        finally:
            done.set()

    reader = threading.Thread(target=pump, name="sandbox-shell-out", daemon=True)
    old_attrs = termios.tcgetattr(fd)
    old_handler = signal.signal(signal.SIGWINCH, lambda *_: winch.set())
    try:
        reader.start()
        tty.setraw(fd)
        eof = False
        while not done.is_set():
            if winch.is_set():
                winch.clear()
                try:
                    session.resize(*size())
                except Exception:  # pylint: disable=broad-except
                    pass
            if eof:
                done.wait(_POLL)
                continue
            ready, _, _ = select.select([fd], [], [], _POLL)
            if not ready:
                continue
            chunk = os.read(fd, 32 * 1024)
            try:
                if chunk:
                    session.write_stdin(chunk)
                else:
                    eof = True
                    session.close_stdin()
            except Exception:  # pylint: disable=broad-except
                if not done.is_set():
                    raise
    finally:
        signal.signal(signal.SIGWINCH, old_handler)
        termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
        session.close()
        reader.join(timeout=2)
    if "error" in result:
        raise result["error"]
    code = result.get("code")
    return -1 if code is None else int(code)
