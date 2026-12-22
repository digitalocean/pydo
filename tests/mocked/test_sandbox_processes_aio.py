# pylint: disable=missing-function-docstring,redefined-outer-name,protected-access
# pylint: disable=import-outside-toplevel,invalid-name,unused-argument,duplicate-code
# pylint: disable=unused-import
"""Mocked tests for async background exec and ``sandbox.processes``."""

import pytest

from pydo.aio.sandbox import (
    CommandError,
    ConflictError,
    NotFoundError,
    Sandbox,
    SandboxError,
)

from .test_sandbox_exec_aio import FakeStreamResponse, ID, b64, install, line

pytestmark = pytest.mark.asyncio

STARTED = line({"started": {"exec_id": "ex-1"}})
EXEC_PATH = "/v2/sandboxes/sb-1/exec"


def stream(*chunks, status=200, body=None):
    return FakeStreamResponse(status, list(chunks), body=body)


async def started(install, **handlers):
    client = install(stream=stream(STARTED), pipeline_handlers=handlers)
    sb = await Sandbox.get(ID)
    return client, sb, await sb.exec("npm run dev", background=True)


async def test_background_start_returns_a_process_after_started(install):
    client, _, proc = await started(install)
    assert (proc.exec_id, proc.running) == ("ex-1", True)
    assert client.bodies[-1] == {
        "argv": ["bash", "-lc", "npm run dev"],
        "background": True,
    }


@pytest.mark.parametrize(
    "kwargs,match",
    [
        ({"stdin": "x"}, "background.*stdin"),
        ({"check": True}, "Process.wait"),
        ({"on_stdout": print}, "Process.wait"),
    ],
)
async def test_background_refuses_options_that_do_not_apply(install, kwargs, match):
    install(stream=stream(STARTED))
    sb = await Sandbox.get(ID)
    with pytest.raises(SandboxError, match=match):
        await sb.exec("x", background=True, **kwargs)


async def test_wait_collects_output_truncation_and_check(install):
    attach = stream(
        line({"truncated": {"dropped_bytes": "5"}})
        + line({"stdout": b64("hello\n")})
        + line({"stderr": b64("warn\n")})
        + line({"exit": {"exit_code": 2, "timed_out": True}})
    )
    _, _, proc = await started(install, **{"/exec/ex-1/stream": attach})
    out = []
    result = await proc.wait(on_stdout=out.append)
    assert (result.exit_code, result.stdout, result.stderr) == (2, "hello\n", "warn\n")
    assert (result.dropped_bytes, result.timed_out, out) == (5, True, ["hello\n"])
    assert not proc.running and proc.info.exit_code == 2
    attach._chunks = [line({"exit": {"exit_code": 2}})]
    with pytest.raises(CommandError):
        await proc.wait(check=True)
    assert attach.closed


async def test_events_replay_and_attach_after_exit(install):
    attach = stream(line({"stdout": b64("one\n")}) + line({"exit": {}}))
    _, _, proc = await started(install, **{"/exec/ex-1/stream": attach})
    assert [e.type async for e in proc.events()] == ["stdout", "exit"]
    session = await proc.attach()
    assert session.exec_id == "ex-1"
    assert (await session.wait()).ok


@pytest.mark.parametrize("status,error", [(404, NotFoundError), (409, ConflictError)])
async def test_errors_map_to_typed_errors(install, status, error):
    failure = {"id": "err", "message": "nope"}
    handlers = {
        "/exec/ex-1/stream": stream(status=status, body=failure),
        "/exec/ex-1/kill": stream(status=status, body=failure),
        "/exec/ex-1": stream(status=status, body=failure),
    }
    _, sb, proc = await started(install, **handlers)
    with pytest.raises(error):
        await sb.processes.get("ex-1")
    with pytest.raises(error):
        await proc.wait()
    with pytest.raises(error):
        await proc.kill()


@pytest.mark.parametrize(
    "payload,running,exit_code",
    [
        ({"state": "running"}, True, None),
        ({"state": "exited", "exit_code": 0}, False, 0),
        ({"state": "exited", "exit_code": 9, "timed_out": True}, False, 9),
    ],
)
async def test_get_list_and_refresh_parse_state(install, payload, running, exit_code):
    item = {"exec_id": "ex-1", "background": True, **payload}
    handlers = {
        "/exec/ex-1": stream(body=item),
        EXEC_PATH: stream(body={"execs": [item]}),
    }
    install(stream=stream(), pipeline_handlers=handlers)
    sb = await Sandbox.get(ID)
    proc = await sb.processes.get("ex-1")
    assert (proc.running, proc.info.exit_code) == (running, exit_code)
    assert (await proc.refresh()).background
    listed = await sb.processes.list()
    assert [(i.exec_id, i.exit_code) for i in listed] == [("ex-1", exit_code)]


async def test_get_validates_the_id(install):
    install(stream=stream(STARTED))
    sb = await Sandbox.get(ID)
    with pytest.raises(SandboxError, match="exec_id"):
        await sb.processes.get("")


async def test_background_start_with_an_empty_stream_is_an_error(install):
    install(stream=stream())
    sb = await Sandbox.get(ID)
    with pytest.raises(SandboxError, match="ended before the process exited"):
        await sb.exec("x", background=True)
