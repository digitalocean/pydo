# pylint: disable=missing-function-docstring,redefined-outer-name
# pylint: disable=import-outside-toplevel,invalid-name,duplicate-code,protected-access
# pylint: disable=too-many-arguments,too-many-positional-arguments
"""Mocked tests for background exec and ``sandbox.processes`` (``pydo.sandbox``)."""

import base64
import json

import pytest
import responses

from pydo.sandbox import (
    CommandError,
    ConflictError,
    NotFoundError,
    Sandbox,
    SandboxError,
)

API = "https://sandbox.test"
CONN = {"token": "test-token", "api_url": API}
ID = "sb-1"
EXEC = API + f"/v2/sandboxes/{ID}/exec"
RAW = {
    "sandbox_id": ID,
    "template": "coding-base",
    "state": "SANDBOX_STATE_RUNNING",
    "size_slug": "mars-2vcpu-4gb",
    "created_at": "2026-11-20T12:00:00Z",
}


def b64(text):
    return base64.b64encode(text.encode()).decode()


def line(result):
    return json.dumps({"result": result}) + "\n"


STARTED = line({"started": {"exec_id": "ex-1"}})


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


def start_process(sb, rsps, **kwargs):
    rsps.add(responses.POST, EXEC, body=STARTED)
    return sb.exec("npm run dev", background=True, **kwargs)


def test_background_start_returns_a_process_after_started(sandbox):
    sb, rsps = sandbox
    rsps.add(responses.POST, EXEC, body=STARTED + line({"stdout": b64("late\n")}))
    proc = sb.exec(
        "npm run dev", background=True, cwd="/w", env={"A": "1"}, timeout="10m"
    )
    assert proc.exec_id == "ex-1"
    assert proc.running
    assert (proc.info.argv, proc.info.workdir, proc.info.background) == (
        ["bash", "-lc", "npm run dev"],
        "/w",
        True,
    )
    assert json.loads(rsps.calls[-1].request.body) == {
        "argv": ["bash", "-lc", "npm run dev"],
        "workdir": "/w",
        "env_vars": {"A": "1"},
        "timeout_seconds": "600",
        "background": True,
    }


@pytest.mark.parametrize(
    "kwargs,match",
    [
        ({"stdin": "x"}, "background.*stdin"),
        ({"check": True}, "Process.wait"),
        ({"on_stdout": print}, "Process.wait"),
        ({"on_stderr": print}, "Process.wait"),
    ],
)
def test_background_refuses_options_that_do_not_apply(sandbox, kwargs, match):
    sb, rsps = sandbox
    before = len(rsps.calls)
    with pytest.raises(SandboxError, match=match):
        sb.exec("x", background=True, **kwargs)
    assert len(rsps.calls) == before


def test_background_start_without_an_exec_id_is_an_error(sandbox):
    sb, rsps = sandbox
    rsps.add(responses.POST, EXEC, body=line({"started": {}}))
    with pytest.raises(SandboxError, match="exec ID"):
        sb.exec("x", background=True)


def test_background_start_error_is_typed(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.POST, EXEC, status=409, json={"id": "conflict", "message": "busy"}
    )
    with pytest.raises(ConflictError, match="busy"):
        sb.exec("x", background=True)


def test_wait_replays_output_and_returns_the_result(sandbox):
    sb, rsps = sandbox
    proc = start_process(sb, rsps)
    rsps.add(
        responses.GET,
        EXEC + "/ex-1/stream",
        body=line({"started": {"exec_id": "ex-1"}})
        + line({"stderr": b64("warn\n")})
        + line({"stdout": b64("hello\n")})
        + line({"exit": {"exit_code": 3, "duration_ms": "9"}}),
    )
    out, err = [], []
    result = proc.wait(on_stdout=out.append, on_stderr=err.append)
    assert (result.exit_code, result.stdout, result.stderr) == (3, "hello\n", "warn\n")
    assert (result.duration_ms, result.timed_out, result.dropped_bytes) == (9, False, 0)
    assert out == ["hello\n"] and err == ["warn\n"]
    assert not proc.running
    assert proc.info.exit_code == 3


def test_wait_check_raises_only_on_a_non_zero_exit(sandbox):
    sb, rsps = sandbox
    proc = start_process(sb, rsps)
    rsps.add(
        responses.GET,
        EXEC + "/ex-1/stream",
        body=line({"exit": {"exit_code": 2}}),
    )
    assert proc.wait().exit_code == 2
    with pytest.raises(CommandError) as info:
        proc.wait(check=True)
    assert info.value.result.exit_code == 2


def test_wait_check_passes_on_exit_zero(sandbox):
    sb, rsps = sandbox
    proc = start_process(sb, rsps)
    rsps.add(responses.GET, EXEC + "/ex-1/stream", body=line({"exit": {}}))
    result = proc.wait(check=True)
    assert result.ok and proc.info.exit_code == 0


def test_truncated_event_is_reported_and_timeout_is_kept(sandbox):
    sb, rsps = sandbox
    proc = start_process(sb, rsps)
    rsps.add(
        responses.GET,
        EXEC + "/ex-1/stream",
        body=line({"truncated": {"dropped_bytes": "32768"}})
        + line({"stdout": b64("tail\n")})
        + line({"exit": {"exit_code": -1, "timed_out": True}}),
    )
    types = [e.type for e in proc.events()]
    assert types == ["truncated", "stdout", "exit"]
    rsps.add(
        responses.GET,
        EXEC + "/ex-1/stream",
        body=line({"truncated": {"dropped_bytes": "7"}})
        + line({"stdout": b64("tail\n")})
        + line({"exit": {"exit_code": -1, "timed_out": True}}),
    )
    result = proc.wait()
    assert (result.stdout, result.dropped_bytes, result.timed_out) == (
        "tail\n",
        7,
        True,
    )
    assert proc.info.timed_out


def test_events_replay_then_follow_and_stop_at_exit(sandbox):
    sb, rsps = sandbox
    proc = start_process(sb, rsps)
    rsps.add(
        responses.GET,
        EXEC + "/ex-1/stream",
        body=line({"stdout": b64("one\n")})
        + line({"keepalive": {}})
        + line({"stdout": b64("two\n")})
        + line({"exit": {}}),
    )
    got = [(e.type, e.text) for e in proc.events()]
    assert got == [("stdout", "one\n"), ("stdout", "two\n"), ("exit", "")]


def test_attach_after_exit_replays_and_a_closed_stream_without_exit_raises(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.GET,
        EXEC + "/ex-1",
        json={"exec_id": "ex-1", "state": "exited", "exit_code": 0},
    )
    proc = sb.processes.get("ex-1")
    assert not proc.running
    rsps.add(
        responses.GET,
        EXEC + "/ex-1/stream",
        body=line({"stdout": b64("done\n")}) + line({"exit": {}}),
    )
    with proc.attach() as session:
        assert session.exec_id == "ex-1"
        assert session.wait().stdout == "done\n"
    rsps.replace(
        responses.GET, EXEC + "/ex-1/stream", body=line({"stdout": b64("cut")})
    )
    with pytest.raises(SandboxError, match="ended before the process exited"):
        proc.wait()


@pytest.mark.parametrize(
    "status,error",
    [(404, NotFoundError), (409, ConflictError)],
)
def test_errors_map_to_typed_errors(sandbox, status, error):
    sb, rsps = sandbox
    body = {"id": "err", "message": "nope"}
    rsps.add(responses.GET, EXEC + "/ex-1", status=status, json=body)
    rsps.add(responses.GET, EXEC + "/ex-1/stream", status=status, json=body)
    rsps.add(responses.POST, EXEC + "/ex-1/kill", status=status, json=body)
    with pytest.raises(error):
        sb.processes.get("ex-1")
    from pydo.sandbox import Process
    from pydo.sandbox._exec import ProcessInfo

    proc = Process(sb._client, ID, ProcessInfo(exec_id="ex-1"))
    with pytest.raises(error):
        proc.wait()
    with pytest.raises(error):
        proc.kill()
    with pytest.raises(error):
        proc.refresh()


def test_attach_not_found_explains_the_retention(sandbox):
    sb, rsps = sandbox
    proc = start_process(sb, rsps)
    rsps.add(
        responses.GET,
        EXEC + "/ex-1/stream",
        status=404,
        json={"id": "not_found", "message": "gone"},
    )
    with pytest.raises(NotFoundError, match="5 minutes") as info:
        proc.attach()
    assert info.value.status == 404


def test_kill_posts_to_the_kill_route(sandbox):
    sb, rsps = sandbox
    proc = start_process(sb, rsps)
    rsps.add(responses.POST, EXEC + "/ex-1/kill", json={})
    proc.kill()
    assert rsps.calls[-1].request.method == "POST"
    assert rsps.calls[-1].request.url == EXEC + "/ex-1/kill"


@pytest.mark.parametrize(
    "payload,state,running,exit_code,timed_out",
    [
        ({"exec_id": "ex-1", "state": "running"}, "running", True, None, False),
        (
            {"exec_id": "ex-1", "state": "exited", "exit_code": 0},
            "exited",
            False,
            0,
            False,
        ),
        (
            {"exec_id": "ex-1", "state": "exited", "exit_code": 137, "timed_out": True},
            "exited",
            False,
            137,
            True,
        ),
    ],
)
def test_refresh_parses_state_and_distinguishes_exit_zero_from_running(
    sandbox, payload, state, running, exit_code, timed_out
):
    sb, rsps = sandbox
    proc = start_process(sb, rsps)
    rsps.add(
        responses.GET,
        EXEC + "/ex-1",
        json={
            **payload,
            "started_at": "2026-03-04T05:06:07Z",
            "ended_at": "2026-03-04T05:06:09Z",
            "argv": ["bash"],
            "workdir": "/w",
            "background": True,
        },
    )
    info = proc.refresh()
    assert info is proc.info
    assert (info.state, info.running, info.exit_code, info.timed_out) == (
        state,
        running,
        exit_code,
        timed_out,
    )
    assert proc.running is running
    assert (info.argv, info.workdir, info.background) == (["bash"], "/w", True)
    assert info.ended_at.year == 2026 and info.started_at.year == 2026


def test_processes_list_parses_background_and_pty_entries(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.GET,
        EXEC,
        json={
            "execs": [
                {
                    "exec_id": "ex-pty",
                    "state": "running",
                    "pty": True,
                    "argv": ["bash"],
                },
                {
                    "exec_id": "ex-bg",
                    "state": "exited",
                    "exit_code": 0,
                    "background": True,
                    "ended_at": "2026-03-04T05:06:09Z",
                },
            ]
        },
    )
    pty, bg = sb.processes.list()
    assert (pty.pty, pty.running, pty.exit_code, pty.ended_at) == (
        True,
        True,
        None,
        None,
    )
    assert (bg.background, bg.running, bg.exit_code) == (True, False, 0)
    assert [i.exec_id for i in sb.exec.list()] == ["ex-pty", "ex-bg"]


def test_processes_get_returns_a_process_and_validates_the_id(sandbox):
    sb, rsps = sandbox
    rsps.add(
        responses.GET,
        EXEC + "/ex-1",
        json={"exec_id": "ex-1", "state": "running", "background": True},
    )
    proc = sb.processes.get("ex-1")
    assert proc.exec_id == "ex-1" and proc.running
    before = len(rsps.calls)
    with pytest.raises(SandboxError, match="exec_id"):
        sb.processes.get(" ")
    assert len(rsps.calls) == before


def test_pty_start_still_works_and_resizes(sandbox):
    sb, rsps = sandbox
    rsps.add(responses.POST, EXEC, body=STARTED)
    rsps.add(responses.POST, EXEC + "/ex-1/resize", json={})
    with sb.exec.start(pty=True) as session:
        session.resize(30, 100)
    assert json.loads(rsps.calls[-1].request.body) == {"rows": 30, "cols": 100}


def test_the_namespace_is_exported():
    import pydo.sandbox as mod

    for name in ("Process", "Processes", "ProcessInfo"):
        assert name in mod.__all__ and hasattr(mod, name)
