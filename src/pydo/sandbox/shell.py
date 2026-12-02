# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Interactive shell helper: wire a local TTY to a guest PTY (MSANDBOX-777).

Hand-written; preserved across ``make generate``.
"""

from __future__ import annotations

import os
import select
import sys
import threading
from typing import TYPE_CHECKING, Any, Mapping, Optional, Sequence

from .errors import SandboxError

if TYPE_CHECKING:
    from .exec import Exec


def attach_shell(
    exec_: "Exec",
    *,
    argv: Optional[Sequence[str]] = None,
    cwd: Optional[str] = None,
    env_vars: Optional[Mapping[str, str]] = None,
    timeout_seconds: Optional[int] = None,
    rows: Optional[int] = None,
    cols: Optional[int] = None,
    term: Optional[str] = None,
) -> None:
    """Attach the local terminal to a PTY in the sandbox until the process exits.

    Requires a real TTY on stdin. An empty ``argv`` starts the guest's default shell.
    """
    if not sys.stdin.isatty():
        raise SandboxError(
            "shell requires a local TTY (run from a terminal, not a pipe)"
        )

    try:
        import fcntl
        import signal
        import struct
        import termios
        import tty
    except ImportError as err:  # pragma: no cover - Windows
        raise SandboxError("shell requires a POSIX terminal") from err

    def _size() -> tuple[int, int]:
        try:
            packed = fcntl.ioctl(sys.stdin.fileno(), termios.TIOCGWINSZ, b"\x00" * 8)
            r, c, _, _ = struct.unpack("HHHH", packed)
            if r > 0 and c > 0:
                return int(r), int(c)
        except OSError:
            pass
        return 24, 80

    r0, c0 = _size()
    pty: dict[str, Any] = {
        "rows": rows or r0,
        "cols": cols or c0,
        "term": term or os.environ.get("TERM") or "xterm-256color",
    }

    session = exec_.start(
        list(argv) if argv else None,
        cwd=cwd,
        env_vars=env_vars,
        timeout_seconds=timeout_seconds,
        pty=pty,
    )

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    stop = threading.Event()
    err_box: list[BaseException] = []

    def on_output() -> None:
        try:
            for event in session.events():
                if stop.is_set():
                    break
                if event.type in ("stdout", "stderr"):
                    data = event.data or event.text.encode("utf-8", errors="replace")
                    sys.stdout.buffer.write(data)
                    sys.stdout.buffer.flush()
                elif event.type == "exit":
                    break
        except BaseException as exc:  # noqa: BLE001
            err_box.append(exc)
        finally:
            stop.set()

    reader = threading.Thread(target=on_output, name="sandbox-shell-out", daemon=True)
    reader.start()

    def on_winch(_signum: int, _frame: Any) -> None:
        r, c = _size()
        try:
            session.resize(r, c)
        except Exception:  # noqa: BLE001
            pass

    prev_winch = signal.signal(signal.SIGWINCH, on_winch)
    try:
        tty.setraw(fd)
        while not stop.is_set():
            ready, _, _ = select.select([fd], [], [], 0.2)
            if not ready:
                continue
            chunk = os.read(fd, 32 * 1024)
            if not chunk:
                session.close_stdin()
                break
            session.write_stdin(chunk)
    finally:
        signal.signal(signal.SIGWINCH, prev_winch)
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        stop.set()
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass
        reader.join(timeout=2)
    if err_box:
        raise err_box[0]
