# pylint: disable=missing-function-docstring,redefined-outer-name
# pylint: disable=invalid-name,duplicate-code,protected-access
"""Mocked tests for sandbox commands (``pydo.sandbox``), through the real pipeline."""

import base64
import json

import pytest
import responses

from pydo.sandbox import NotFoundError, Sandbox, SandboxError
from pydo.sandbox._commands import JsonObjectReader

API = "https://sandbox.test"
CONN = {"token": "test-token", "api_url": API}
ID = "sb-1"
RAW = {
    "sandbox_id": ID,
    "template": "coding-base",
    "state": "SANDBOX_STATE_RUNNING",
    "size_slug": "mars-2vcpu-4gb",
    "created_at": "2026-11-20T12:00:00Z",
}


def b64(text):
    return base64.b64encode(text if isinstance(text, bytes) else text.encode()).decode()


def line(result):
    return json.dumps({"result": result}) + "\n"


def stream_body(*events):
    return "".join(events)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("DIGITALOCEAN_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("DIGITALOCEAN_API_URL", raising=False)


@pytest.fixture
def sandbox():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
        rsps.add(responses.GET, API + "/v2/sandboxes/" + ID, json={"sandbox": RAW})
        sb = Sandbox.get(ID, **CONN)
        yield sb, rsps


def body_of(rsps, index=-1):
    return json.loads(rsps.calls[index].request.body)


def test_start_sends_the_executable_and_returns_a_handle(sandbox):
    sb, rsps = sandbox
    rsps.add(responses.POST, API + f"/v2/sandboxes/{ID}/commands", json={"pid": 42})
    cmd = sb.commands.start(
        "sleep",
        args=["60"],
        cwd="/workspace",
        env_vars={"A": "1"},
        stdin=True,
        timeout_seconds=30,
    )
    assert cmd.pid == 42
    assert body_of(rsps) == {
        "cmd": "sleep",
        "args": ["60"],
        "cwd": "/workspace",
        "env_vars": {"A": "1"},
        "stdin": True,
        "timeout_seconds": "30",
    }


def test_start_validates_before_sending(sandbox):
    sb, _ = sandbox
    with pytest.raises(SandboxError, match="cmd"):
        sb.commands.start(" ")


def test_start_sends_a_shell_command_as_command(sandbox):
    sb, rsps = sandbox
    rsps.add(responses.POST, API + "/v2/sandboxes/%s/commands" % ID, json={"pid": 7})
    cmd = sb.commands.start(command="echo hi && ls", cwd="/workspace")
    assert cmd.pid == 7
    assert body_of(rsps) == {"command": "echo hi && ls", "cwd": "/workspace"}


@pytest.mark.parametrize(
    "kwargs, match",
    [
        ({"cmd": "ls", "command": "ls"}, "not both"),
        ({"command": "ls", "args": ["-l"]}, "args"),
        ({}, "required"),
    ],
)
def test_start_rejects_mixed_or_missing_forms(sandbox, kwargs, match):
    sb, rsps = sandbox
    before = len(rsps.calls)
    with pytest.raises(SandboxError, match=match):
        sb.commands.start(**kwargs)
    assert len(rsps.calls) == before


def test_list_returns_the_running_commands(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.GET,
        API + f"/v2/sandboxes/{ID}/commands",
        json={
            "commands": [
                {"pid": 42, "cmd": "bash", "cwd": "/workspace"},
                {"pid": 43, "cmd": "sleep"},
            ]
        },
    )
    listed = sb.commands.list()
    assert [(c.pid, c.cmd, c.cwd) for c in listed] == [
        (42, "bash", "/workspace"),
        (43, "sleep", None),
    ]


def test_run_starts_bash_and_collects_output(sandbox):
    sb, rsps = sandbox
    rsps.add(responses.POST, API + f"/v2/sandboxes/{ID}/commands", json={"pid": 42})
    rsps.add(
        responses.GET,
        API + f"/v2/sandboxes/{ID}/commands/42/stream",
        body=stream_body(
            line({"started": {"pid": 42}}),
            line({"stdout": b64("Hel")}),
            line({"keepalive": {}}),
            line({"stdout": b64("lo\n")}),
            line({"stderr": b64("warn\n")}),
            line({"exit": {"exit_code": 3, "status": "exited"}}),
        ),
    )
    out, err = [], []
    result = sb.commands.run(
        'echo "Hello"', cwd="/w", on_stdout=out.append, on_stderr=err.append
    )
    assert (
        result.pid,
        result.exit_code,
        result.stdout,
        result.stderr,
        result.status,
    ) == (
        42,
        3,
        "Hello\n",
        "warn\n",
        "exited",
    )
    assert out == ["Hel", "lo\n"] and err == ["warn\n"]
    assert body_of(rsps, 1) == {
        "cmd": "bash",
        "args": ["-lc", 'echo "Hello"'],
        "cwd": "/w",
    }
    stream_call = rsps.calls[2].request
    assert stream_call.headers["Authorization"] == "Bearer test-token"


CMD_URL = API + f"/v2/sandboxes/{ID}/commands"
UNAVAILABLE = {
    "id": "bad_request",
    "message": "wait=true is unavailable for this sandbox; upgrade the guest image",
}


def add_stream(rsps, pid=42):
    rsps.add(
        responses.GET,
        API + f"/v2/sandboxes/{ID}/commands/{pid}/stream",
        body=line({"stdout": b64("hi\n")}) + line({"exit": {"exit_code": 0}}),
    )


def test_run_without_callbacks_waits_in_one_request(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.POST,
        CMD_URL,
        json={
            "pid": 7,
            "stdout": b64("h\u00e9llo\n"),
            "stderr": b64("warn\n"),
            "exit_code": 3,
            "timed_out": False,
            "stdout_truncated": False,
            "stderr_truncated": False,
        },
    )
    result = sb.commands.run("echo hi", timeout_seconds=30)
    assert (result.pid, result.exit_code, result.stdout, result.stderr) == (
        7,
        3,
        "h\u00e9llo\n",
        "warn\n",
    )
    assert not result.timed_out and not result.stdout_truncated
    assert len(rsps.calls) == 2  # get + one POST, no stream
    assert "wait=true" in rsps.calls[1].request.url
    assert body_of(rsps) == {
        "cmd": "bash",
        "args": ["-lc", "echo hi"],
        "timeout_seconds": "30",
    }


def test_run_wait_reports_timeout_and_truncation(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.POST,
        CMD_URL,
        json={
            "pid": 7,
            "stdout": b64("x"),
            "exit_code": 137,
            "timed_out": True,
            "stdout_truncated": True,
            "stderr_truncated": True,
        },
    )
    result = sb.commands.run("sleep 99", timeout_seconds=1)
    assert result.timed_out and result.stdout_truncated and result.stderr_truncated
    assert (result.exit_code, result.stderr) == (137, "")


def test_run_rejects_a_timeout_above_900_locally(sandbox):
    sb, rsps = sandbox
    with pytest.raises(SandboxError, match="900"):
        sb.commands.run("echo hi", timeout_seconds=901)
    assert len(rsps.calls) == 1  # only the get


def test_run_with_a_callback_uses_start_and_attach(sandbox):
    sb, rsps = sandbox
    rsps.add(responses.POST, CMD_URL, json={"pid": 42})
    add_stream(rsps)
    out = []
    result = sb.commands.run("echo hi", on_stdout=out.append)
    assert result.stdout == "hi\n" and out == ["hi\n"]
    assert "wait" not in rsps.calls[1].request.url


def test_run_falls_back_when_wait_is_unavailable_and_remembers(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.POST,
        CMD_URL,
        json=UNAVAILABLE,
        status=400,
        match=[responses.matchers.query_param_matcher({"wait": "true"})],
    )
    rsps.add(responses.POST, CMD_URL, json={"pid": 42})
    add_stream(rsps)
    assert sb.commands.run("echo hi").stdout == "hi\n"
    waits = [c for c in rsps.calls if "wait=true" in c.request.url]
    assert len(waits) == 1
    n = len(rsps.calls)
    add_stream(rsps)
    assert sb.commands.run("echo hi").stdout == "hi\n"
    assert not [c for c in rsps.calls[n:] if "wait=true" in c.request.url]


def test_run_wait_other_400_still_raises(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.POST,
        CMD_URL,
        json={"id": "bad_request", "message": "timeout_seconds too large"},
        status=400,
    )
    with pytest.raises(SandboxError, match="too large") as info:
        sb.commands.run("echo hi")
    assert info.value.status == 400
    assert not sb.commands._wait_unsupported


def test_multibyte_text_split_across_chunks_stays_whole(sandbox):
    sb, rsps = sandbox
    data = "héllo".encode("utf-8")
    rsps.add(
        responses.GET,
        API + f"/v2/sandboxes/{ID}/commands/42/stream",
        body=stream_body(
            line({"stdout": b64(data[:2])}),
            line({"stdout": b64(data[2:])}),
            line({"exit": {"exit_code": 0}}),
        ),
    )
    chunks = []
    result = sb.commands.connect(42).wait(on_stdout=chunks.append)
    assert result.stdout == "héllo"
    assert all("�" not in c for c in chunks)


def test_stream_yields_typed_events_and_drops_keepalives(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.GET,
        API + f"/v2/sandboxes/{ID}/commands/42/stream",
        body=stream_body(
            line({"started": {"pid": 42}}),
            line({"keepalive": {}}),
            line({"stdout": b64("a")}),
            line({"exit": {"exit_code": 0, "status": "exited"}}),
        ),
    )
    assert [e.type for e in sb.commands.connect(42).stream()] == [
        "started",
        "stdout",
        "exit",
    ]


def test_a_stream_that_ends_before_exit_is_an_error(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.GET,
        API + f"/v2/sandboxes/{ID}/commands/42/stream",
        body=line({"stdout": b64("partial")}),
    )
    with pytest.raises(SandboxError, match="ended before the command exited"):
        sb.commands.connect(42).wait()


def test_an_exit_with_an_error_is_returned_in_the_result(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.GET,
        API + f"/v2/sandboxes/{ID}/commands/42/stream",
        body=line(
            {"exit": {"exit_code": 137, "status": "killed", "error": "out of memory"}}
        ),
    )
    result = sb.commands.connect(42).wait()
    assert (result.exit_code, result.error) == (137, "out of memory")


def test_an_unknown_pid_is_not_found_and_says_why(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.GET,
        API + f"/v2/sandboxes/{ID}/commands/99/stream",
        json={"id": "not_found", "message": "not found", "request_id": "r"},
        status=404,
    )
    with pytest.raises(NotFoundError, match="already exited") as info:
        sb.commands.connect(99).wait()
    assert info.value.status == 404 and info.value.request_id == "r"


def test_a_stream_error_envelope_is_raised(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.GET,
        API + f"/v2/sandboxes/{ID}/commands/42/stream",
        body=line({"started": {"pid": 42}})
        + json.dumps({"error": {"http_code": 500, "message": "gateway failed"}})
        + "\n",
    )
    with pytest.raises(SandboxError, match="gateway failed") as info:
        sb.commands.connect(42).wait()
    assert info.value.status == 500


def test_write_stdin_sends_base64_and_eof(sandbox):
    sb, rsps = sandbox
    url = API + f"/v2/sandboxes/{ID}/commands/42/stdin"
    rsps.add(responses.POST, url, json={})
    cmd = sb.commands.connect(42)
    cmd.write_stdin("hello\n", eof=True)
    assert body_of(rsps) == {"data": b64("hello\n"), "eof": True}
    cmd.write_stdin(b"raw")
    assert body_of(rsps) == {"data": b64("raw")}
    cmd.close_stdin()
    assert body_of(rsps) == {"eof": True}


def test_kill_sends_sigterm_by_default_and_sigkill_on_request(sandbox):
    sb, rsps = sandbox
    rsps.add(responses.POST, API + f"/v2/sandboxes/{ID}/commands/42/signal", json={})
    cmd = sb.commands.connect(42)
    cmd.kill()
    assert body_of(rsps) == {"signal": "SANDBOX_COMMAND_SIGNAL_SIGTERM"}
    cmd.kill("SIGKILL")
    assert body_of(rsps) == {"signal": "SANDBOX_COMMAND_SIGNAL_SIGKILL"}
    with pytest.raises(SandboxError, match="unsupported signal"):
        cmd.kill("SIGHUP")


def test_an_html_reply_is_a_typed_error_with_the_status(sandbox):
    sb, rsps = sandbox
    url = API + f"/v2/sandboxes/{ID}/commands"
    rsps.add(
        responses.POST,
        url,
        body="<html><body><h1>404 page not found</h1></body></html>",
        status=404,
        content_type="text/html",
    )
    with pytest.raises(
        NotFoundError,
        match=r"unexpected text/html response \(HTTP 404\).*404 page not found",
    ) as info:
        sb.commands.run("echo hi")
    assert info.value.status == 404
    rsps.replace(
        responses.POST, url, body="bad gateway", status=502, content_type="text/plain"
    )
    with pytest.raises(SandboxError, match="HTTP 502") as info:
        sb.commands.start("ls")
    assert info.value.status == 502


def test_api_errors_on_start_and_list_are_typed(sandbox):
    sb, rsps = sandbox
    url = API + f"/v2/sandboxes/{ID}/commands"
    rsps.add(
        responses.POST,
        url,
        json={"id": "not_found", "message": "Sandbox not found."},
        status=404,
    )
    with pytest.raises(NotFoundError):
        sb.commands.start("ls")
    rsps.add(responses.GET, url, json={"id": "forbidden", "message": "no"}, status=403)
    with pytest.raises(SandboxError) as info:
        sb.commands.list()
    assert info.value.status == 403


def test_json_object_reader():
    reader = JsonObjectReader()
    assert reader.push('{"a":1}\n{"b":2}{"c":3}\n') == [{"a": 1}, {"b": 2}, {"c": 3}]
    assert not reader.push('{"a":{"x":')
    assert reader.push('1}}\n{"b"') == [{"a": {"x": 1}}]
    assert reader.push(":2}") == [{"b": 2}]
    assert reader.push('{"s":"} { \\" }"}{"t":"x"}') == [{"s": '} { " }'}, {"t": "x"}]


SNOWMAN = "\u2603".encode()  # 3 bytes in UTF-8


def test_stream_text_keeps_a_character_split_across_chunks(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.GET,
        API + f"/v2/sandboxes/{ID}/commands/42/stream",
        body=stream_body(
            line({"started": {"pid": 42}}),
            line({"stdout": b64(b"a" + SNOWMAN[:1])}),
            line({"stdout": b64(SNOWMAN[1:] + b"b")}),
            line({"exit": {}}),
        ),
    )
    events = list(sb.commands.connect(42).stream())
    text = "".join(e.text for e in events if e.type == "stdout")
    assert text == "a\u2603b"


def test_a_stream_error_envelope_is_typed(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.GET,
        API + f"/v2/sandboxes/{ID}/commands/42/stream",
        body=line({"stdout": b64("a")})
        + json.dumps({"error": {"http_code": 404, "message": "gone"}}),
    )
    with pytest.raises(NotFoundError, match="gone") as info:
        list(sb.commands.connect(42).stream())
    assert info.value.status == 404


def test_a_stream_error_that_is_not_an_object_is_a_sandbox_error(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.GET,
        API + f"/v2/sandboxes/{ID}/commands/42/stream",
        body=json.dumps({"error": "the stream broke"}),
    )
    with pytest.raises(SandboxError, match="the stream broke"):
        list(sb.commands.connect(42).stream())
