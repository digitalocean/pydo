# pylint: disable=missing-function-docstring,redefined-outer-name,protected-access
"""Mocked tests for async agent sandboxes (``pydo.aio.sandbox``).

The client is a fake: its ``agents`` answers the Hosted Agents calls, its ``sandboxes``
the generated sandbox operations (honouring ``cls``), and its pipeline the exec and
``agent/events`` streams, so the async facade's own logic is covered without a
network. ``test_sandbox_sessions.py`` runs the real pipeline for the sync twin.
"""

import asyncio
import base64
import json
from types import SimpleNamespace

import pytest
import pytest_asyncio
from azure.core.exceptions import HttpResponseError

from pydo.aio.sandbox import (
    Agent,
    AgentSandbox,
    Bash,
    BuildError,
    ConflictError,
    Email,
    Image,
    NotFoundError,
    Permissions,
    Sandbox,
    SandboxClient,
    SandboxError,
    Secret,
    StateError,
    Trigger,
    UnsupportedError,
)
from pydo.aio.sandbox import sandbox as sandbox_module
from pydo.sandbox._exec import ExecResult

pytestmark = pytest.mark.asyncio

SESSION = {
    "session_id": "sb-1",
    "status": "SESSION_STATUS_READY",
    "sandbox_id": "sb-1",
    "config_id": "cfg-1",
}
SANDBOX = {
    "sandbox_id": "sb-1",
    "template": "coding-opencode",
    "state": "SANDBOX_STATE_RUNNING",
}
AGENT = Agent("opencode", model="anthropic-claude-sonnet-5.5")
SANDBOX_AGENT = {**SANDBOX, "agent": {"harness": "opencode", "model": "m"}}


def http_error(status, message="failed"):
    response = SimpleNamespace(
        status_code=status,
        reason=message,
        headers={},
        json=lambda: {"message": message},
    )
    return HttpResponseError(message, response=response)


def ev(kind, data=None, run_id="r1", event_id=None):
    return {
        "event_id": event_id or "01-%s-%s" % (kind, json.dumps(data, sort_keys=True)),
        "run_id": run_id,
        "type": kind,
        "data": data or {},
    }


def sse(*events):
    return "".join("event: x\ndata: %s\n\n" % json.dumps(e) for e in events)


def b64(text):
    return base64.b64encode(text.encode()).decode()


class FakeSessions:
    """The Hosted Agents session calls the handle falls back to, and the session list."""

    def __init__(self, failures=None):
        self.failures = failures or {}
        self.calls = []

    async def get(self, session_id):
        self.calls.append(("get", session_id))
        if "get" in self.failures:
            raise self.failures["get"]
        return {"session": SESSION}

    async def list(self, **kwargs):
        self.calls.append(("list", kwargs))
        if kwargs.get("page_token"):
            return {
                "sessions": [{**SESSION, "session_id": "sb-2", "sandbox_id": "sb-2"}]
            }
        return {"sessions": [SESSION], "next_page_token": "p2"}

    async def create_checkpoint(self, session_id, **kwargs):
        self.calls.append(("checkpoint", session_id, kwargs))
        return {"checkpoint": {"checkpoint_id": "cp-1"}}

    def port_forward_url(self, session_id, remote_port):
        return "wss://x/%s/%s" % (session_id, remote_port)


class FakeAgents:
    def __init__(self, sessions):
        self.sessions = sessions
        self.trigger_calls = []
        self.triggers = SimpleNamespace(
            create=self._create,
            list_webhook_providers=self._providers,
            get=self._trigger_op("get"),
            update=self._trigger_op("update"),
            delete=self._trigger_op("delete"),
            rotate_secret=self._trigger_op("rotate_secret"),
            list_executions=self._trigger_op("list_executions"),
            get_execution=self._trigger_op("get_execution"),
            cancel_execution=self._trigger_op("cancel_execution"),
            get_by_session=self._trigger_op("get_by_session"),
        )
        self.trigger_answers = {}
        self.created = []
        self.created_trigger = {"trigger": {"trigger_id": "t-1"}}

    async def _create(self, body):
        self.created.append(body)
        return self.created_trigger

    async def _providers(self):
        return {"providers": []}

    def _trigger_op(self, name):
        async def run(*args, **kwargs):
            self.trigger_calls.append((name, args, kwargs))
            answer = self.trigger_answers.get(name)
            if isinstance(answer, list):
                answer = answer.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        return run


class FakeOperations:
    """The generated sandbox operations: ``routes`` maps a name to ``(status, body)``."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []
        self.kwargs = []

    def __getattr__(self, name):
        async def run(*args, cls=None, **kwargs):
            self.calls.append((name, args))
            self.kwargs.append(kwargs)
            status, body = self.routes[name]
            response = SimpleNamespace(status_code=status, headers={})
            return cls(SimpleNamespace(http_response=response), body, {})

        return run


class FakeResponse:
    headers = {}

    def __init__(self, text, status_code=200, hang=False):
        self._text = text
        self.status_code = status_code
        self._hang = hang
        self.closed = False

    async def iter_bytes(self):
        yield self._text.encode()
        if self._hang:
            await asyncio.sleep(60)

    async def read(self):
        return self._text.encode()

    async def close(self):
        self.closed = True


DEFAULT_ROUTES = {
    "create": (201, {"sandbox": SANDBOX}),
    "get": (200, {"sandbox": SANDBOX}),
    "delete": (204, None),
    "post_pause": (200, {"sandbox": {**SANDBOX, "state": "SANDBOX_STATE_PAUSED"}}),
    "post_resume": (200, {"sandbox": SANDBOX}),
    "post_agent_runs": (200, {"run_id": "r1"}),
    "post_agent_approvals": (204, None),
    "post_agent_cancel": (200, {"outcome": "no_turn"}),
}


class FakeClient:
    def __init__(self, sessions=None, routes=None, exec_body="", feed=(), hang=False):
        self.agents = FakeAgents(sessions or FakeSessions())
        self.sandboxes = FakeOperations({**DEFAULT_ROUTES, **(routes or {})})
        self.closed = False
        self.requested = []
        self.feed = list(feed)
        self.feed_status = 200
        self.hang = hang

        async def run(request, stream=False, **_options):
            self.requested.append(request)
            if "/agent/events" in request.url:
                text = sse(*self.feed)
                if self.feed_status != 200:
                    text = json.dumps(
                        {"id": "not_found", "message": "session not found"}
                    )
                response = FakeResponse(text, self.feed_status, self.hang)
                self.response = response
            else:
                response = FakeResponse(exec_body)
            return SimpleNamespace(http_response=response)

        self._client = SimpleNamespace(
            format_url=lambda url: "https://sandbox.test" + url,
            _pipeline=SimpleNamespace(run=run),
        )

    async def close(self):
        self.closed = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()


@pytest.fixture
def install(monkeypatch):
    def make(**kwargs):
        client = FakeClient(**kwargs)
        monkeypatch.setattr(
            sandbox_module, "_make_client", lambda token, api_url: client
        )
        return client

    return make


@pytest_asyncio.fixture
async def box(install):
    install()
    return await Sandbox.create(agent=AGENT)


def created_body(client, index=0):
    return client.sandboxes.calls[index][1][0]


# -- create ---------------------------------------------------------------


async def test_create_with_an_agent_posts_it_to_the_sandbox_api(install):
    client = install()
    created = await Sandbox.create(
        agent=Agent(
            "opencode",
            model="m",
            env={"A": "1"},
            permissions=Permissions(default="ask", deny=[Bash("rm *")]),
        ),
        image="acme/tools",
        egress={"allow_hosts": ["a.com"]},
        secrets={"K": "v", "T": Secret("t", url="https://api.example.com/")},
    )
    assert isinstance(created, AgentSandbox)
    assert (created.kind, created.session_id, created.sandbox_id) == (
        "session",
        "sb-1",
        "sb-1",
    )
    assert client.sandboxes.calls[0][0] == "create"
    assert created_body(client) == {
        "template": "acme/tools",
        "size_slug": "mars-2vcpu-4gb",
        "env_vars": {"A": "1"},
        "network": {"allow_hosts": ["a.com"]},
        "agent": {
            "harness": "opencode",
            "model": "m",
            "secrets": {
                "K": {"value": "v"},
                "T": {"value": "t", "url": "https://api.example.com/"},
            },
            "permissions": {
                "default": "ask",
                "rules": [
                    {"tool": "bash", "match": {"command": "rm *"}, "action": "deny"}
                ],
            },
        },
    }
    assert client.sandboxes.kwargs[0]["idempotency_key"]


async def test_create_takes_an_idempotency_key_and_defaults_the_template(install):
    client = install()
    await Sandbox.create(
        agent=Agent("claude-code"), idempotency_key="k", workspace_id="ws-1"
    )
    assert client.sandboxes.kwargs[0]["idempotency_key"] == "k"
    body = created_body(client)
    assert body["template"] == "coding-claude-code" and body["workspace_id"] == "ws-1"


async def test_a_manifest_is_split_into_the_agent_and_the_create_fields(install):
    client = install()
    await Sandbox.create(
        manifest={
            "harness": "opencode",
            "env": {"A": "1", "HARNESS_INFERENCE_MODEL": "m1"},
            "egress": ["a.com"],
            "system_prompt": "p",
        }
    )
    assert created_body(client) == {
        "template": "coding-opencode",
        "size_slug": "mars-2vcpu-4gb",
        "env_vars": {"A": "1"},
        "network": {"allow_hosts": ["a.com"]},
        "agent": {"harness": "opencode", "model": "m1", "system_prompt": "p"},
    }
    with pytest.raises(UnsupportedError, match="`metadata`"):
        await Sandbox.create(manifest={"harness": "opencode", "metadata": {}})


async def test_bad_input_fails_before_the_client_is_built(monkeypatch):
    def boom(*_):
        raise AssertionError("a request would be made")

    monkeypatch.setattr(sandbox_module, "_make_client", boom)
    for options, error in (
        ({"manifest": "env: {}\n"}, SandboxError),
        ({"agent": AGENT, "manifest": "harness: x\n"}, SandboxError),
        ({"manifest": "harness: x\n", "size": "s"}, SandboxError),
        ({"agent": AGENT, "template": "t", "image": "i"}, SandboxError),
        ({"agent": AGENT, "name": "x"}, UnsupportedError),
        ({"agent": AGENT, "restore_from_snapshot_id": "s"}, UnsupportedError),
        ({"agent": AGENT, "mounts": [{}]}, UnsupportedError),
        ({"agent": AGENT, "cpu": 2}, UnsupportedError),
        ({"gpu": True}, UnsupportedError),
        ({"name": "x"}, UnsupportedError),
        ({"egress": ["a.com"]}, UnsupportedError),
        ({"image": Image.ubuntu("24.04")}, UnsupportedError),
        ({"shape": 1}, TypeError),
    ):
        with pytest.raises(error):
            await Sandbox.create(**options)


async def test_a_sandbox_that_will_not_run_is_deleted_and_the_client_closed(install):
    booting = {**SANDBOX, "state": "SANDBOX_STATE_CREATING"}
    paused = {**SANDBOX, "state": "SANDBOX_STATE_PAUSED"}
    client = install(
        routes={
            "create": (201, {"sandbox": booting}),
            "get": (200, {"sandbox": paused}),
        }
    )
    with pytest.raises(SandboxError, match="will not become running"):
        await Sandbox.create(agent=AGENT)
    assert ("delete", ("sb-1",)) in client.sandboxes.calls
    assert client.closed


async def test_a_bare_create_is_still_the_sandbox_api(install):
    client = install()
    sbx = await Sandbox.create(egress="none", secrets={"A": "1"})
    assert (sbx.kind, sbx.sandbox_id) == ("sandbox", "sb-1")
    assert created_body(client)["allow_internet_access"] is False
    assert created_body(client)["env_vars"] == {"A": "1"}
    assert "agent" not in created_body(client)


# -- the sandbox API on an agent sandbox -----------------------------------


async def test_exec_is_the_sandbox_exec(install):
    body = (
        json.dumps({"result": {"stdout": b64("hi\n")}})
        + "\n"
        + json.dumps({"result": {"exit": {"exit_code": 0, "status": "exited"}}})
        + "\n"
    )
    client = install(exec_body=body)
    box = await Sandbox.create(agent=AGENT)
    result = await box.exec("echo hi", cwd="/workspace", env={"A": "1"}, check=True)
    assert (result.stdout, result.exit_code, result.ok) == ("hi\n", 0, True)
    assert isinstance(result, ExecResult)
    request = client.requested[-1]
    assert request.url.endswith("/v2/sandboxes/sb-1/exec")
    sent = json.loads(request.content)
    assert sent["argv"] == ["bash", "-lc", "echo hi"] and sent["env_vars"] == {"A": "1"}


async def test_the_sandbox_members_are_the_bare_sandboxes(box):
    assert box.files._sandbox_id == "sb-1"
    assert box.commands is box._sandbox.commands
    assert box.processes is box._sandbox.commands
    assert box.template == "coding-opencode"
    assert box.session_id == box.sandbox_id == "sb-1"


async def test_pause_resume_get_info_and_snapshots_use_the_sandbox_routes(box):
    client = box._client
    await box.pause()
    assert box.status == "SANDBOX_STATE_PAUSED"
    await box.resume()
    assert await box.is_running()
    names = [c[0] for c in client.sandboxes.calls]
    assert names[1:3] == ["post_pause", "post_resume"]


async def test_fork_gives_agent_sandboxes(install):
    install(
        routes={
            "post_fork": (
                201,
                {"forks": [{"sandbox": {"sandbox_id": "sb-2", "snapshot_id": "s"}}]},
            )
        }
    )
    box = await Sandbox.create(agent=AGENT)
    results = await box.fork(1)
    assert isinstance(results[0].sandbox, AgentSandbox)
    assert results[0].sandbox.session_id == "sb-2"


# -- the agent calls --------------------------------------------------------


async def test_send_posts_a_run_and_cancel_posts_the_run_id(box):
    client = box._client
    assert await box.agent.send("go") == "r1"
    assert client.sandboxes.calls[-1] == (
        "post_agent_runs",
        ("sb-1", {"text": "go"}),
    )
    assert "idempotency_key" not in client.sandboxes.kwargs[-1]
    with pytest.raises(SandboxError, match="text"):
        await box.agent.send("")
    assert await box.agent.cancel() == {"outcome": "no_turn"}
    assert client.sandboxes.calls[-1] == ("post_agent_cancel", ("sb-1", {}))
    await box.agent.cancel("r1")
    assert client.sandboxes.calls[-1][1][1] == {"run_id": "r1"}


async def test_approve_reject_and_defer_by_id(box):
    client = box._client
    await box.agent.approve("a")
    await box.agent.reject("b", "no")
    await box.agent.defer("c")
    source = "RESOLUTION_SOURCE_OUT_OF_BAND"
    sent = [c[1] for c in client.sandboxes.calls if c[0] == "post_agent_approvals"]
    assert sent == [
        ("sb-1", "a", {"outcome": "HITL_OUTCOME_APPROVE", "source": source}),
        (
            "sb-1",
            "b",
            {"outcome": "HITL_OUTCOME_REJECT", "source": source, "reason": "no"},
        ),
        ("sb-1", "c", {"outcome": "HITL_OUTCOME_DEFER", "source": source}),
    ]
    with pytest.raises(SandboxError, match="outcome"):
        await box.agent.resolve_approval("d", "maybe")
    with pytest.raises(SandboxError, match="request_id"):
        await box.agent.approve(" ")


TURN = [
    ev("run.log", {"message": "old"}, run_id="sb-1"),
    ev("run.token_delta", {"text": "Hel"}, event_id="e1"),
    ev(
        "run.human_input_requested",
        {"hitl_id": "h1", "tool_name": "bash"},
        event_id="e2",
    ),
    ev("run.token_delta", {"text": "lo"}, event_id="e3"),
    ev("run.token_delta", {"text": "lo"}, event_id="e3"),  # redelivered
    ev("run.token_delta", {"text": "XX"}, run_id="r0", event_id="e0"),  # an older run
    ev("run.completed", {}, event_id="e4"),
]


def resolved(client):
    return [
        (c[1][1], c[1][2]["outcome"], c[1][2].get("reason"))
        for c in client.sandboxes.calls
        if c[0] == "post_agent_approvals"
    ]


async def test_run_streams_text_and_answers_approvals_with_sync_or_async_handlers(
    install,
):
    client = install(feed=TURN)
    box = await Sandbox.create(agent=AGENT)
    text = []

    async def on_text(chunk):
        text.append(chunk)

    result = await box.agent.run(
        "hi", on_text=on_text, on_approval=lambda request: request.approve()
    )
    assert (result.final_output, result.ok, result.run_id) == ("Hello", True, "r1")
    assert text == ["Hel", "lo"]
    assert client.response.closed
    assert "agent/events" in client.requested[0].url  # opened before the prompt is sent

    async def reject(request):
        request.reject("not now")

    await box.agent.run("hi", on_approval=reject)
    await box.agent.run("hi")
    assert resolved(client) == [
        ("h1", "HITL_OUTCOME_APPROVE", None),
        ("h1", "HITL_OUTCOME_REJECT", "not now"),
    ]
    assert box.agent.on_approval(lambda request: request.defer()) is box.agent
    await box.agent.run("hi")
    assert resolved(client)[-1] == ("h1", "HITL_OUTCOME_DEFER", None)


async def test_a_run_that_outlasts_its_timeout_reports_it(install):
    client = install(
        feed=[ev("run.token_delta", {"text": "a"}, event_id="t1")], hang=True
    )
    box = await Sandbox.create(agent=AGENT)
    result = await box.agent.run("hi", timeout=0.05)
    assert (result.status, result.ok, result.final_output) == ("timeout", False, "a")
    assert client.response.closed


async def test_events_history_and_the_feed_of_a_box_without_an_agent(install):
    client = install(feed=TURN)
    box = await Sandbox.create(agent=AGENT)
    stream = await box.agent.events(replay_from="e0", last_event_id="e1")
    ids = [e["event_id"] async for e in stream]
    assert ids.count("e3") == 1 and stream.last_event_id == "e4"
    request = client.requested[-1]
    assert request.headers["Last-Event-ID"] == "e1"
    assert "replay_from=e0" in request.url
    await stream.close()

    page = await box.agent.history(after="e1", limit=2)
    assert "replay_only=true" in client.requested[-1].url
    assert (len(page.events), page.has_more, page.next_after) == (2, True, "e1")
    with pytest.raises(UnsupportedError, match="forward"):
        await box.agent.history(before="e1")

    client.feed_status = 404
    with pytest.raises(NotFoundError, match="session not found"):
        await box.agent.events()


async def test_agent_pause_resume_and_destroy_are_the_sandboxes(box):
    await box.agent.pause()
    await box.agent.resume()
    assert await box.agent.destroy() is True
    names = [c[0] for c in box._client.sandboxes.calls]
    assert names[-3:] == ["post_pause", "post_resume", "delete"]


async def test_the_handle_has_only_agent_routes_and_sandbox_calls(box):
    assert box.agent() is box.agent
    for name in ("refresh", "checkpoint", "update_config", "upload_file", "exec"):
        with pytest.raises(AttributeError):
            getattr(box.agent, name)


async def test_errors_are_sandbox_errors_by_status(install):
    install(
        routes={
            "post_agent_runs": (409, {"id": "conflict", "message": "busy"}),
            "post_agent_cancel": (404, {"id": "not_found", "message": "gone"}),
        }
    )
    box = await Sandbox.create(agent=AGENT)
    with pytest.raises(NotFoundError) as gone:
        await box.agent.cancel()
    assert gone.value.status == 404
    with pytest.raises(StateError):
        await box.agent.send("x")
    with pytest.raises(ConflictError):
        await box.agent.send("x")


async def test_what_an_agent_cannot_do_is_unsupported(box):
    with pytest.raises(UnsupportedError, match="detach"):
        box.agent.detach()
    with pytest.raises(UnsupportedError, match="after create"):
        box.agent("codex")
    with pytest.raises(UnsupportedError, match="purge_history"):
        await box.delete(purge_history=True)


# -- kill -----------------------------------------------------------------


async def test_kill_deletes_the_sandbox_and_nothing_else(box):
    assert await box.kill() is True
    assert box._client.sandboxes.calls[-1] == ("delete", ("sb-1",))
    assert box._client.sandboxes.calls[-1][0] != "configs"


async def test_kill_is_false_when_the_sandbox_is_gone(install):
    install(routes={"delete": (404, {"id": "not_found", "message": "gone"})})
    box = await Sandbox.create(agent=AGENT)
    assert await box.delete() is False


async def test_async_with_kills_the_sandbox_and_closes_the_client(install):
    client = install()
    async with await Sandbox.create(agent=AGENT):
        assert not [c for c in client.sandboxes.calls if c[0] == "delete"]
    assert client.sandboxes.calls[-1][0] == "delete"
    assert client.closed


# -- get, list, kind ------------------------------------------------------


def requests_made(client):
    return client.requested, client.agents.sessions.calls


async def test_get_with_an_agent_returns_an_agent_sandbox_without_extra_requests(
    install,
):
    client = install(routes={"get": (200, {"sandbox": SANDBOX_AGENT})})
    found = await Sandbox.get("sb-1")
    assert isinstance(found, AgentSandbox)
    assert (found.kind, found.sandbox_id, found.status) == (
        "session",
        "sb-1",
        "SANDBOX_STATE_RUNNING",
    )
    assert found.info.agent == {"harness": "opencode", "model": "m"}
    assert found.agent is not None and type(found.agent).__name__ == "AgentHandle"
    assert [c[0] for c in client.sandboxes.calls] == ["get"]
    assert requests_made(client) == ([], [])


async def test_get_without_an_agent_returns_a_bare_sandbox(install):
    client = install()
    found = await Sandbox.get("sb-1")
    assert not isinstance(found, AgentSandbox)
    assert (found.kind, found.info.agent) == ("sandbox", None)
    assert requests_made(client) == ([], [])


async def test_secrets_never_land_on_the_info(install):
    agent = {"harness": "x", "secrets": {"K": "v"}, "runtime_config": {"a": 1}}
    install(routes={"get": (200, {"sandbox": {**SANDBOX, "agent": agent}})})
    found = await Sandbox.get("sb-1")
    assert found.info.agent == {"harness": "x"}


async def test_list_mixes_agent_and_bare_sandboxes(install):
    other = {**SANDBOX, "sandbox_id": "sb-2"}
    client = install(
        routes={"list": (200, {"sandboxes": [SANDBOX_AGENT, other]})},
    )
    items = [s async for s in Sandbox.list()]
    assert [(type(s).__name__, s.sandbox_id) for s in items] == [
        ("AgentSandbox", "sb-1"),
        ("Sandbox", "sb-2"),
    ]
    assert items[0].info.agent["harness"] == "opencode"
    assert requests_made(client) == ([], [])


async def test_connect_returns_an_agent_sandbox_only_with_an_agent(install):
    client = install(routes={"get": (200, {"sandbox": SANDBOX_AGENT})})
    found = await Sandbox.connect("sb-1")
    assert isinstance(found, AgentSandbox)
    client = install()
    found = await Sandbox.connect("sb-1")
    assert not isinstance(found, AgentSandbox)
    assert requests_made(client) == ([], [])


async def test_a_bare_sandbox_has_an_agent_that_raises_on_any_use(install):
    install()
    sbx = await Sandbox.create()
    for use in (
        lambda: sbx.agent.run("hi"),
        lambda: sbx.agent.a.b.c,
        lambda: sbx.agent(),
        lambda: sbx.agent.exec("ls"),
    ):
        with pytest.raises(UnsupportedError, match='kind "sandbox"') as err:
            use()
        assert "Sandbox.create(manifest=...)" in str(err.value)
    with pytest.raises(UnsupportedError, match="purge_history"):
        await sbx.delete(purge_history=True)


# -- triggers -------------------------------------------------------------


async def test_sandbox_trigger_starts_a_fresh_session_per_run(install):
    client = install()
    created = await Sandbox.trigger(
        "standup",
        "Write a note",
        agent=Agent("opencode", secrets={"K": "v"}),
        cron="0 9 * * 1-5",
        timezone="Asia/Kolkata",
        output=Email("me@example.com"),
    )
    assert created["trigger_id"] == "t-1"
    body = client.agents.created[0]
    assert json.loads(body["session_template"]) == {
        "harness": "opencode",
        "secrets": {"K": "v"},
    }
    assert (body["kind"], body["session_mode"], body["cron"]) == (
        "cron",
        "fresh",
        {"cron_expr": "0 9 * * 1-5", "timezone": "Asia/Kolkata"},
    )
    assert client.closed


async def test_a_webhook_trigger_returns_the_setup(install):
    client = install()
    client.agents.created_trigger = {
        "trigger": {"trigger_id": "t-2", "webhook": {"webhook_url": "https://u"}},
        "webhook_secret": "once",
    }
    result = await Sandbox.trigger(
        "p", "go", manifest="harness: opencode\n", webhook="custom"
    )
    assert (result.trigger["trigger_id"], result.setup.secret) == ("t-2", "once")


async def test_trigger_requests_are_checked_before_any_request(monkeypatch):
    monkeypatch.setattr(
        sandbox_module, "_make_client", lambda *_: pytest.fail("client")
    )
    for args, options in (
        (("", "p"), {"cron": "* * * * *", "agent": AGENT}),
        (("n", "p"), {"agent": AGENT}),
        (("n", "p"), {"cron": "* * * * *"}),
        (("n", "p"), {"cron": "* * * * *", "agent": AGENT, "manifest": "harness: x\n"}),
    ):
        with pytest.raises(SandboxError):
            await Sandbox.trigger(*args, **options)


async def test_box_trigger_binds_the_session_and_can_pause_it_first(box):
    box._client.sandboxes.routes["post_pause"] = (200, {"sandbox": SANDBOX})
    await box.trigger("docs-sync", "Sync", cron="0 * * * *", pause=True)
    assert ("post_pause", ("sb-1",)) in box._client.sandboxes.calls
    body = box._client.agents.created[0]
    assert (body["session_mode"], body["bound_session_id"]) == ("reuse", "sb-1")
    assert body["output"] == {"mode": "none"}
    with pytest.raises(SandboxError, match="box.trigger"):
        await box.trigger("x", "y")


async def test_trigger_create_and_cron(box, install):
    client = install()
    await Trigger.create(name="a", prompt="p", cron="* * * * *", agent=AGENT)
    assert client.agents.created[0]["session_mode"] == "fresh"
    await Trigger.cron("0 9 * * *", tz="UTC", prompt="p", manifest="harness: x\n")
    assert client.agents.created[1]["name"].startswith("cron-")
    await Trigger.create(name="b", prompt="p", cron="* * * * *", sandbox=box)
    assert box._client.agents.created[-1]["bound_session_id"] == "sb-1"
    with pytest.raises(UnsupportedError, match="profile"):
        await Trigger.create(
            name="a", prompt="p", cron="* * * * *", agent=AGENT, profile="x"
        )
    with pytest.raises(UnsupportedError, match="agent session"):
        await Trigger.create(
            name="a",
            prompt="p",
            cron="* * * * *",
            sandbox=SimpleNamespace(kind="sandbox"),
        )


# -- images and the client -----------------------------------------------


async def test_a_failed_image_build_raises_with_its_log(monkeypatch):
    class FailedTemplate:
        async def wait_until_ready(self, **_):
            raise BuildError(
                "template t failed to build: no such image", log="no such image"
            )

        async def close(self):
            self.closed = True

    template = FailedTemplate()

    async def create(**_):
        return template

    from pydo.aio.sandbox import spec  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(spec.Template, "create", create)
    with pytest.raises(BuildError) as err:
        await Image.from_registry("r.io/a:1").build("acme/tools")
    assert err.value.log == "no such image" and template.closed
    with pytest.raises(UnsupportedError, match="from_registry"):
        await Image.coding().build("x")


async def test_the_client_binds_the_connection_for_every_form(monkeypatch, install):
    client = install()
    seen = []
    monkeypatch.setattr(
        sandbox_module,
        "_make_client",
        lambda token, api_url: seen.append((token, api_url)) or client,
    )
    bound = SandboxClient(token="t", api_url="https://x")
    assert (await bound.Sandbox.create(agent=AGENT)).kind == "session"
    assert (await bound.Sandbox.get("sb-1")).kind == "sandbox"
    await bound.Sandbox.trigger("t", "p", agent=AGENT, cron="* * * * *")
    assert set(seen) == {("t", "https://x")}


# -- the trigger handle ---------------------------------------------------


async def test_trigger_handle_manages_the_trigger(install):
    client = install()
    client.agents.created_trigger = {
        "trigger": {
            "trigger_id": "t-2",
            "name": "pr",
            "kind": "webhook",
            "webhook": {"webhook_url": "https://x.test/hook"},
        },
        "webhook_secret": "whsec_once",
    }
    t = await Trigger.create(name="pr", prompt="p", webhook="github", agent=AGENT)
    assert (t.id, t.url, t.secret) == ("t-2", "https://x.test/hook", "whsec_once")
    answers = client.agents.trigger_answers
    answers["update"] = [
        {"trigger": {"trigger_id": "t-2", "status": "paused"}},
        {"trigger": {"trigger_id": "t-2", "status": "active"}},
        {"trigger": {"trigger_id": "t-2", "name": "b"}},
    ]
    assert (await t.pause()).status == "paused"
    assert (await t.resume()).status == "active"
    assert (await t.update(name="b")).name == "b"
    assert [c[1][1] for c in client.agents.trigger_calls if c[0] == "update"] == [
        {"status": "paused"},
        {"status": "active"},
        {"name": "b"},
    ]
    with pytest.raises(SandboxError, match="name"):
        await t.update()
    answers["rotate_secret"] = {"webhook_secret": "whsec_new"}
    assert await t.rotate_secret(grace_period_seconds=0) == "whsec_new"
    assert t.secret == "whsec_new"
    await t.delete()
    assert ("delete", ("t-2",), {}) in client.agents.trigger_calls
    await t.close()
    assert client.closed


async def test_trigger_executions_and_lookups(install, box):
    client = install()
    t = await Trigger.create(name="a", prompt="p", cron="* * * * *", agent=AGENT)
    answers = client.agents.trigger_answers
    answers["list_executions"] = [
        {"executions": [{"execution_id": "e1"}], "next_page_token": "n"},
        {"executions": [{"execution_id": "e2"}]},
    ]
    assert [e["execution_id"] async for e in t.executions.list()] == ["e1", "e2"]
    answers["get_execution"] = {"execution_id": "e1", "status": "succeeded"}
    assert (await t.executions.get("e1"))["status"] == "succeeded"
    answers["cancel_execution"] = {"execution_id": "e1"}
    await t.executions.cancel("e1", force=True)
    assert (
        "cancel_execution",
        ("t-1", "e1"),
        {"force": True},
    ) in client.agents.trigger_calls
    bound = box._client.agents
    bound.trigger_answers["get_by_session"] = {"trigger": {"trigger_id": "t-9"}}
    assert (await Trigger.for_sandbox(box)).id == "t-9"
    bound.trigger_answers["get_by_session"] = NotFoundError("gone")
    assert await Trigger.for_sandbox(box) is None
    with pytest.raises(UnsupportedError, match="agent session"):
        await Trigger.for_sandbox(SimpleNamespace(kind="sandbox"))
    client.agents.trigger_answers["get"] = {
        "trigger": {"trigger_id": "t-5", "name": "n"}
    }
    async with await Trigger.get_by_id("t-5") as got:
        assert got.name == "n"
