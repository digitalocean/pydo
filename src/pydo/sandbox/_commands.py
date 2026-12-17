# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Types and helpers shared by the sync and async sandbox commands.

Hand-written; preserved across ``make generate``.
"""

import base64
import codecs
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional

from .errors import SandboxError, build_error

#: The signals ``kill`` can send, mapped to the API's enum values.
SIGNALS = {
    "SIGTERM": "SANDBOX_COMMAND_SIGNAL_SIGTERM",
    "SIGKILL": "SANDBOX_COMMAND_SIGNAL_SIGKILL",
}


@dataclass
class CommandInfo:
    """A command that is running in a sandbox."""

    pid: int
    cmd: str
    cwd: Optional[str] = None


@dataclass
class CommandResult:
    """The outcome of a command that exited. A non-zero ``exit_code`` is not an error."""

    pid: int
    exit_code: int
    stdout: str
    stderr: str
    #: A short status for the exit, such as ``exited``.
    status: Optional[str] = None
    #: Set when the process failed abnormally.
    error: Optional[str] = None
    #: Set by ``run`` when the call waited in one request: the timeout killed the command.
    timed_out: bool = False
    #: Set by ``run`` when the call waited in one request: output was cut at 1 MiB.
    stdout_truncated: bool = False
    stderr_truncated: bool = False


@dataclass
class CommandEvent:
    """One event of a command's output.

    ``type`` is ``started``, ``stdout``, ``stderr`` or ``exit``. ``pid`` is set
    on ``started``; ``data`` and ``text`` on ``stdout`` and ``stderr``;
    ``exit_code``, ``status`` and ``error`` on ``exit``.
    """

    type: str
    pid: Optional[int] = None
    data: bytes = b""
    text: str = ""
    exit_code: Optional[int] = None
    status: Optional[str] = None
    error: Optional[str] = None


def start_body(
    cmd: Optional[str],
    args: Optional[List[str]],
    cwd: Optional[str],
    env_vars: Optional[Mapping[str, str]],
    stdin: Optional[bool],
    timeout_seconds: Optional[int],
    command: Optional[str] = None,
) -> Dict[str, Any]:
    """Validates start arguments and builds the request body.

    Set ``cmd`` (with ``args``) to run an executable, or ``command`` to run a
    shell string as ``bash -lc``; not both.
    """
    has_cmd = bool(cmd and str(cmd).strip())
    has_command = bool(command and str(command).strip())
    if has_cmd and (has_command or command is not None):
        raise SandboxError("commands.start: set either `cmd` or `command`, not both")
    if has_command and args:
        raise SandboxError("commands.start: `args` goes with `cmd`, not `command`")
    if not has_cmd and not has_command:
        raise SandboxError("commands.start: `cmd` or `command` is required")
    body: Dict[str, Any] = {"command": command} if has_command else {"cmd": cmd}
    if args:
        body["args"] = list(args)
    if cwd:
        body["cwd"] = cwd
    if env_vars:
        body["env_vars"] = dict(env_vars)
    if stdin:
        body["stdin"] = True
    if timeout_seconds:
        # The API encodes this int64 as a string (protobuf JSON).
        body["timeout_seconds"] = str(int(timeout_seconds))
    return body


def stdin_body(data: Any, eof: bool) -> Dict[str, Any]:
    """Builds the stdin request body. ``data`` is str or bytes, or None for eof only."""
    body: Dict[str, Any] = {}
    if data:
        raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        body["data"] = base64.b64encode(raw).decode("ascii")
    if eof:
        body["eof"] = True
    return body


def signal_value(signal: str) -> str:
    if signal not in SIGNALS:
        raise SandboxError(
            "commands: unsupported signal %s: expected SIGTERM or SIGKILL" % signal
        )
    return SIGNALS[signal]


def to_event(raw: Any) -> Optional[CommandEvent]:
    """Decodes one ``{"result": ...}`` or ``{"error": ...}`` envelope.

    Keepalives and unknown events return None. A stream error raises.
    """
    if not isinstance(raw, dict):
        return None
    if raw.get("error"):
        raise stream_error(raw["error"], "the command stream failed")
    result = raw.get("result")
    if not isinstance(result, dict):
        return None
    if result.get("started"):
        return CommandEvent("started", pid=int(result["started"].get("pid", 0)))
    for kind in ("stdout", "stderr"):
        if result.get(kind):
            data = base64.b64decode(result[kind])
            return CommandEvent(kind, data=data, text=data.decode("utf-8", "replace"))
    if result.get("exit") is not None:
        exit_ = result["exit"]
        return CommandEvent(
            "exit",
            exit_code=int(exit_.get("exit_code") or 0),
            status=exit_.get("status") or None,
            error=exit_.get("error") or None,
        )
    return None


class JsonObjectReader:
    """Splits a stream of concatenated JSON objects (newline-delimited or not).

    ``push`` takes text and returns the parsed objects it completes, keeping a
    partial object for the next chunk. Braces inside strings do not count.
    """

    def __init__(self) -> None:
        self._buf = ""

    def push(self, text: str) -> List[Any]:
        self._buf += text
        out: List[Any] = []
        depth = 0
        in_string = False
        escaped = False
        start = -1
        consumed = 0
        for i, ch in enumerate(self._buf):
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == "{":
                if depth == 0:
                    start = i
                depth += 1
            elif ch == "}" and depth > 0:
                depth -= 1
                if depth == 0:
                    out.append(json.loads(self._buf[start : i + 1]))
                    consumed = i + 1
        self._buf = "" if depth == 0 else self._buf[start if start >= 0 else consumed :]
        return out


def stream_error(err: Any, default: str) -> SandboxError:
    """The typed error for a stream's ``{"error": ...}`` envelope.

    The class comes from ``http_code`` as for any API error, so a 404 in the
    stream is a :class:`NotFoundError`. An envelope that is not an object
    becomes a :class:`SandboxError` with its text.
    """
    if not isinstance(err, dict):
        return SandboxError(str(err) or default)
    try:
        status = int(err.get("http_code") or 0)
    except (TypeError, ValueError):
        status = 0
    return build_error(status, err, default, None)


class StreamText:
    """Decodes one stream's stdout and stderr events without splitting a character.

    Each event's ``text`` holds the characters its bytes complete. Bytes left
    at the end come out as one more event before ``exit``.
    """

    def __init__(self) -> None:
        self._decoders = {
            kind: codecs.getincrementaldecoder("utf-8")("replace")
            for kind in ("stdout", "stderr")
        }

    def apply(self, event: Any) -> List[Any]:
        """Returns the events to yield in place of ``event``."""
        if event.type in self._decoders:
            event.text = self._decoders[event.type].decode(event.data)
            return [event]
        if event.type != "exit":
            return [event]
        out = []
        for kind, decoder in self._decoders.items():
            tail = decoder.decode(b"", final=True)
            if tail:
                out.append(type(event)(kind, data=b"", text=tail))
        out.append(event)
        return out


class TextAssembler:
    """Collects stdout and stderr as text without splitting a multi-byte character."""

    def __init__(self) -> None:
        self._out = codecs.getincrementaldecoder("utf-8")("replace")
        self._err = codecs.getincrementaldecoder("utf-8")("replace")
        self.stdout = ""
        self.stderr = ""

    def feed(self, event: CommandEvent) -> str:
        """Adds a stdout or stderr event and returns the text it completes."""
        dec = self._out if event.type == "stdout" else self._err
        text = dec.decode(event.data)
        if event.type == "stdout":
            self.stdout += text
        else:
            self.stderr += text
        return text

    def finish(self) -> None:
        self.stdout += self._out.decode(b"", final=True)
        self.stderr += self._err.decode(b"", final=True)


#: The most ``timeout_seconds`` the API accepts with ``wait=true``.
MAX_WAIT_TIMEOUT = 900

#: Text of the 400 the API sends when ``wait=true`` is not available for a sandbox.
WAIT_UNAVAILABLE = "wait=true is unavailable"


def check_wait_timeout(timeout_seconds: Optional[int]) -> None:
    """Rejects a ``timeout_seconds`` the API refuses with ``wait=true``."""
    if timeout_seconds and int(timeout_seconds) > MAX_WAIT_TIMEOUT:
        raise SandboxError(
            "commands.run: `timeout_seconds` is at most %d; got %d"
            % (MAX_WAIT_TIMEOUT, int(timeout_seconds))
        )


def wait_read_timeout(timeout_seconds: Optional[int]) -> int:
    """Per-read timeout for a wait request: the command timeout (default 60) plus grace."""
    return (int(timeout_seconds) if timeout_seconds else 60) + 15


def is_wait_unavailable(err: BaseException) -> bool:
    """True for the 400 that says ``wait=true`` is unavailable for this sandbox."""
    return (
        isinstance(err, SandboxError)
        and err.status == 400
        and WAIT_UNAVAILABLE in str(err)
    )


def _b64_text(value: Any) -> str:
    if not value:
        return ""
    return base64.b64decode(value).decode("utf-8", "replace")


def wait_result(res: Any) -> "CommandResult":
    """Builds a result from a ``wait=true`` response (base64 output)."""
    res = res or {}
    if res.get("pid") is None:
        raise SandboxError("the API response did not include the command's pid")
    return CommandResult(
        pid=int(res["pid"]),
        exit_code=int(res.get("exit_code") or 0),
        stdout=_b64_text(res.get("stdout")),
        stderr=_b64_text(res.get("stderr")),
        timed_out=bool(res.get("timed_out")),
        stdout_truncated=bool(res.get("stdout_truncated")),
        stderr_truncated=bool(res.get("stderr_truncated")),
    )
