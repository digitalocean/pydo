# pylint: disable=missing-function-docstring,redefined-outer-name,protected-access
"""Mocked tests for async agent sandboxes (``pydo.aio.sandbox``).

The client is a fake: its ``agents`` answers the harness calls, its ``sandboxes``
the generated sandbox operations (honouring ``cls``), so the async facade's own
logic is covered without a network. ``test_sandbox_sessions.py`` runs the real
pipeline for the sync twin.
"""

import base64
import json
from types import SimpleNamespace

import pytest
import pytest_asyncio
from azure.core.exceptions import HttpResponseError

from pydo.aio.agents import AsyncAgentSession
from pydo.aio.sandbox import (
    Agent,
    AgentSandbox,
    Bash,
    BuildError,
    CommandError,
    ConflictError,
    Email,
    Image,
    NotFoundError,
    Permissions,
    Sandbox,
    SandboxClient,
    SandboxError,
    SandboxTimeoutError,
    StateError,
    Trigger,
    UnsupportedError,
)
from pydo.aio.sandbox import sandbox as sandbox_module
from pydo.sandbox._exec import ExecResult

pytestmark = pytest.mark.asyncio

SESSION = {
    "session_id": "ses-1",
    "status": "SESSION_STATUS_READY",
    "sandbox_id": "sb-1",
    "config_id": "cfg-1",
}
SANDBOX = {
    "sandbox_id": "sb-1",
    "template": "coding-base",
    "state": "SANDBOX_STATE_RUNNING",
}
AGENT = Agent("opencode", model="anthropic-claude-sonnet-5.5")


def http_error(status, message="failed"):
    response = SimpleNamespace(
        status_code=status,
        reason=message,
        headers={},
        json=lambda: {"message": message},
    )
    return HttpResponseError(message, response=response)


class FakeStream:
    def __init__(self, events):
        self._events = list(events)
        self.closed = False

    def __aiter__(self):
        return self._iter()

    async def _iter(self):
        for event in self._events:
            yield event

    async def close(self):
        self.closed = True


class FakeSessions:
    def __init__(self, events=(), failures=None):
        self.events = list(events)
        self.failures = failures or {}
        self.calls = []
        self.resolved = []
        self.exec_result = {"exit_code": 0, "stdout": "hi\n", "stderr": ""}

    def _maybe_fail(self, name):
        failure = self.failures.get(name)
        if failure:
            raise failure

    async def get(self, session_id):
        self.calls.append(("get", session_id))
        self._maybe_fail("get")
        return {"session": SESSION}

    async def list(self, **kwargs):
        self.calls.append(("list", kwargs))
        if kwargs.get("page_token"):
            return {"sessions": [{**SESSION, "session_id": "ses-2"}]}
        return {"sessions": [SESSION], "next_page_token": "p2"}

    async def destroy(self, session_id):
        self.calls.append(("destroy", session_id))
        self._maybe_fail("destroy")

    async def pause(self, session_id):
        self.calls.append(("pause", session_id))

    async def resume(self, session_id):
        self.calls.append(("resume", session_id))

    async def exec_in_sandbox(self, session_id, **kwargs):
        self.calls.append(("exec", session_id, kwargs))
        self._maybe_fail("exec")
        return self.exec_result

    async def create_checkpoint(self, session_id, **kwargs):
        self.calls.append(("checkpoint", session_id, kwargs))
        return {"checkpoint": {"checkpoint_id": "cp-1"}}

    def port_forward_url(self, session_id, remote_port):
        return "wss://x/%s/%s" % (session_id, remote_port)

    async def stream(self, session_id, **kwargs):
        self.calls.append(("stream", session_id, kwargs))
        return FakeStream(self.events)

    async def send_input(self, session_id, *, text):
        self.calls.append(("send_input", session_id, text))
        return {"run_id": "r1"}

    async def resolve_hitl(
        self, session_id, request_id, *, outcome, reason=None, source=None
    ):
        self.resolved.append((request_id, outcome, reason))


class FakeAgents:
    def __init__(self, sessions, started=None):
        self.sessions = sessions
        self.started = started if started is not None else []
        self.config_failures = []
        self.deleted_configs = []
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
        self.configs = SimpleNamespace(delete=self._delete_config)
        self.created = []
        self.created_trigger = {"trigger": {"trigger_id": "t-1"}}

    async def start(self, manifest):
        self.started.append(manifest)
        return AsyncAgentSession(self.sessions, "ses-1", raw={"session": SESSION})

    async def _delete_config(self, config_id):
        self.deleted_configs.append(config_id)
        if self.config_failures:
            raise self.config_failures.pop(0)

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
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __getattr__(self, name):
        async def run(*args, cls=None, **kwargs):
            self.calls.append((name, args))
            status, body = self.routes[name]
            response = SimpleNamespace(status_code=status, headers={})
            return cls(SimpleNamespace(http_response=response), body, {})

        return run


class FakeResponse:
    status_code = 200
    headers = {}

    def __init__(self, text):
        self._text = text

    async def iter_bytes(self):
        yield self._text.encode()

    async def close(self):
        pass


class FakeClient:
    def __init__(self, sessions=None, routes=None, exec_body=""):
        self.agents = FakeAgents(sessions or FakeSessions())
        self.sandboxes = FakeOperations(routes or {})
        self.closed = False
        self.requested = []

        async def run(request, stream=False):
            self.requested.append(request.url)
            return SimpleNamespace(http_response=FakeResponse(exec_body))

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
    client = install()
    return await Sandbox.create(agent=AGENT)


# -- create ---------------------------------------------------------------


async def test_create_with_an_agent_starts_a_session(install):
    client = install()
    created = await Sandbox.create(
        agent=Agent(
            "opencode",
            model="m",
            permissions=Permissions(default="ask", deny=[Bash("rm *")]),
        ),
        image="acme/tools",
        egress={"allow_hosts": ["a.com"]},
        secrets={"K": "v"},
    )
    assert isinstance(created, AgentSandbox)
    assert (created.kind, created.session_id, created.sandbox_id) == (
        "session",
        "ses-1",
        "sb-1",
    )
    assert json.loads(client.agents.started[0]) == {
        "harness": "opencode",
        "env": {"HARNESS_INFERENCE_MODEL": "m"},
        "secrets": {"K": "v"},
        "permissions": {
            "default": "ask",
            "rules": [{"tool": "bash", "match": {"command": "rm *"}, "action": "deny"}],
        },
        "template": "acme/tools",
        "egress": {"allow_hosts": ["a.com"]},
    }


async def test_create_with_a_manifest_sends_it_verbatim(install):
    client = install()
    await Sandbox.create(manifest="harness: opencode\n")
    assert client.agents.started == ["harness: opencode\n"]


async def test_bad_input_fails_before_the_client_is_built(monkeypatch):
    def boom(*_):
        raise AssertionError("a request would be made")

    monkeypatch.setattr(sandbox_module, "_make_client", boom)
    for options, error in (
        ({"manifest": "env: {}\n"}, SandboxError),
        ({"agent": AGENT, "manifest": "harness: x\n"}, SandboxError),
        ({"agent": AGENT, "size": "s"}, SandboxError),
        ({"agent": AGENT, "name": "x"}, UnsupportedError),
        ({"agent": AGENT, "cpu": 2}, UnsupportedError),
        ({"gpu": True}, UnsupportedError),
        ({"name": "x"}, UnsupportedError),
        ({"egress": ["a.com"]}, UnsupportedError),
        ({"image": Image.ubuntu("24.04")}, UnsupportedError),
        ({"shape": 1}, TypeError),
    ):
        with pytest.raises(error):
            await Sandbox.create(**options)


async def test_a_session_that_never_gets_ready_is_destroyed_and_the_client_closed(
    install,
):
    client = install()

    async def booting(manifest):
        client.agents.started.append(manifest)
        raw = {"session": {**SESSION, "status": "SESSION_STATUS_FAILED"}}
        return AsyncAgentSession(client.agents.sessions, "ses-1", raw=raw)

    async def failed_session(_session_id):
        return {"session": {**SESSION, "status": "SESSION_STATUS_FAILED"}}

    client.agents.start = booting
    client.agents.sessions.get = failed_session
    with pytest.raises(RuntimeError, match="FAILED"):
        await Sandbox.create(agent=AGENT)
    assert ("destroy", "ses-1") in client.agents.sessions.calls
    assert client.agents.deleted_configs == ["cfg-1"]
    assert client.closed


async def test_a_bare_create_is_the_sandbox_api(install):
    client = install(routes={"create": (201, {"sandbox": SANDBOX})})
    sbx = await Sandbox.create(egress="none", secrets={"A": "1"})
    assert (sbx.kind, sbx.sandbox_id) == ("sandbox", "sb-1")
    assert client.sandboxes.calls[0][1][0]["allow_internet_access"] is False
    assert client.sandboxes.calls[0][1][0]["env_vars"] == {"A": "1"}
    assert not client.agents.started


# -- the two APIs ---------------------------------------------------------


async def test_exec_runs_through_the_harness_exec(box):
    sessions = box._client.agents.sessions
    result = await box.exec("echo hi", cwd="/workspace", timeout="1m", check=True)
    assert (result.stdout, result.exit_code, result.ok) == ("hi\n", 0, True)
    assert isinstance(result, ExecResult) and result.duration_ms >= 0
    assert (await box.exec.run(["ls", "-la"])).ok
    assert [c[:2] for c in sessions.calls if c[0] == "exec"] == [
        ("exec", "ses-1"),
        ("exec", "ses-1"),
    ]
    first, second = [c[2] for c in sessions.calls if c[0] == "exec"]
    assert first["argv"] == ("runuser", "-u", "agent", "--", "bash", "-lc", "echo hi")
    assert (first["workdir"], first["timeout_seconds"]) == ("/workspace", 60)
    assert second["argv"] == ("runuser", "-u", "agent", "--", "ls", "-la")
    assert box._client.requested == []


async def test_exec_user_root_has_no_wrapper_and_other_users_are_passed_through(box):
    sessions = box._client.agents.sessions
    await box.exec("id", user="root")
    await box.exec(["id"], user="0", cwd="/tmp")
    await box.exec("id", user="builder")
    calls = [c[2] for c in sessions.calls if c[0] == "exec"]
    assert calls[0]["argv"] == ("bash", "-lc", "id")
    assert calls[1]["argv"] == ("id",) and calls[1]["workdir"] == "/tmp"
    assert calls[2]["argv"] == ("runuser", "-u", "builder", "--", "bash", "-lc", "id")


async def test_exec_user_must_be_a_name_without_spaces(box):
    sessions = box._client.agents.sessions
    for bad in ("", "a b", " ", None, 5):
        with pytest.raises(SandboxError, match="user"):
            await box.exec("id", user=bad)
    assert not [c for c in sessions.calls if c[0] == "exec"]


async def test_exec_returns_a_failed_exit_and_check_raises(box):
    box._client.agents.sessions.exec_result = {
        "exit_code": 3,
        "stdout": "",
        "stderr": "boom\n",
    }
    result = await box.exec("exit 3")
    assert (result.exit_code, result.ok, result.stderr) == (3, False, "boom\n")
    with pytest.raises(CommandError) as err:
        await box.exec("exit 3", check=True)
    assert err.value.result.exit_code == 3


async def test_exec_options_the_harness_cannot_honor_are_refused(box):
    sessions = box._client.agents.sessions
    for options in (
        {"env": {"A": "1"}},
        {"stdin": "x"},
        {"on_stdout": print},
        {"pty": True},
    ):
        with pytest.raises(UnsupportedError, match="box.agent.exec"):
            await box.exec("true", **options)
    with pytest.raises(UnsupportedError, match="box.agent.exec"):
        box.exec.stream("true")
    with pytest.raises(UnsupportedError, match="box.agent.exec"):
        box.exec.start("cat")
    with pytest.raises(SandboxError, match="not both"):
        await box.exec("true", timeout=1, timeout_seconds=1)
    assert not [c for c in sessions.calls if c[0] == "exec"]


async def test_pause_and_resume_go_to_the_harness_session(box):
    await box.pause()
    await box.resume()
    assert [c for c in box._client.agents.sessions.calls if c[0] != "get"] == [
        ("pause", "ses-1"),
        ("resume", "ses-1"),
    ]


async def test_the_sandbox_api_members_are_refused_without_a_request(box):
    for name in ("commands", "processes", "files"):
        with pytest.raises(UnsupportedError, match="has no box.%s" % name):
            getattr(box, name)
    calls = {
        "exec_stream": lambda: box.exec_stream("ls"),
        "spawn": lambda: box.spawn("sleep 1"),
        "get_info": box.get_info,
        "is_running": box.is_running,
        "create_snapshot": lambda: box.create_snapshot(name="s"),
    }
    for name, call in calls.items():
        with pytest.raises(UnsupportedError, match='kind "session"') as err:
            call()
        assert "has no box.%s:" % name in str(err.value)
    with pytest.raises(UnsupportedError, match="use box.agent.refresh"):
        box.get_info()
    assert box._client.requested == []
    assert box._client.sandboxes.calls == []


async def test_agent_calls_pass_through_to_the_harness_session(box):
    sessions = box._client.agents.sessions
    result = await box.agent.checkpoint(label="x")
    assert result["checkpoint"]["checkpoint_id"] == "cp-1"
    await box.agent.pause()
    assert ("pause", "ses-1") in sessions.calls
    assert box.agent() is box.agent
    assert "ses-1" in box.agent.port_forward(8080)
    assert box.agent.session_id == "ses-1"


async def test_harness_errors_are_sandbox_errors_by_status(install):
    sessions = FakeSessions(
        failures={"get": http_error(404, "gone"), "destroy": http_error(409, "busy")}
    )
    install(sessions=sessions)
    with pytest.raises(NotFoundError) as gone:
        await Sandbox.get_session("ses-1")
    assert gone.value.status == 404
    box = AgentSandbox(
        FakeClient(sessions),
        AsyncAgentSession(sessions, "ses-1", raw={"session": SESSION}),
    )
    with pytest.raises(StateError):
        await box.agent.destroy()
    with pytest.raises(ConflictError):
        await box.kill()


async def test_what_a_session_cannot_do_is_unsupported(box):
    with pytest.raises(UnsupportedError, match="detach"):
        box.agent.detach()
    with pytest.raises(UnsupportedError, match="cancel"):
        box.agent.cancel()
    with pytest.raises(UnsupportedError, match="after create"):
        box.agent("codex")
    with pytest.raises(UnsupportedError, match="purge_history"):
        await box.delete(purge_history=True)


# -- kill -----------------------------------------------------------------


async def test_kill_destroys_the_session_and_its_config(box):
    assert await box.kill() is True
    assert ("destroy", "ses-1") in box._client.agents.sessions.calls
    assert box._client.agents.deleted_configs == ["cfg-1"]


async def test_kill_is_false_when_the_session_is_gone_and_still_deletes_the_config(
    install,
):
    sessions = FakeSessions(failures={"destroy": http_error(404, "gone")})
    client = install(sessions=sessions)
    client.agents.config_failures = [http_error(404)]
    box = await Sandbox.create(agent=AGENT)
    assert await box.delete() is False
    assert client.agents.deleted_configs == ["cfg-1"]
    client.agents.config_failures = [http_error(409, "a fork uses it")]
    assert await box.kill() is False


async def test_async_with_kills_the_session_and_closes_the_client(install):
    client = install()
    async with await Sandbox.create(agent=AGENT):
        assert not client.agents.deleted_configs
    assert client.agents.deleted_configs == ["cfg-1"]
    assert client.closed


# -- get, list, kind ------------------------------------------------------


async def test_get_and_list_by_kind(install):
    client = install(routes={"get": (200, {"sandbox": SANDBOX})})
    assert (await Sandbox.get("sb-1")).kind == "sandbox"
    for found in (
        await Sandbox.get("ses-1", kind="session"),
        await Sandbox.get_session("ses-1"),
    ):
        assert (found.kind, found.sandbox_id) == ("session", "sb-1")
    listed = [
        b.session_id
        async for b in Sandbox.list(kind="session", status="SESSION_STATUS_READY")
    ]
    assert listed == ["ses-1", "ses-2"]
    assert client.agents.sessions.calls[-2][1]["status"] == "SESSION_STATUS_READY"
    assert client.agents.sessions.calls[-1][1]["page_token"] == "p2"


async def test_an_unknown_kind_fails_before_any_request(monkeypatch):
    monkeypatch.setattr(
        sandbox_module, "_make_client", lambda *_: pytest.fail("client")
    )
    with pytest.raises(SandboxError, match="kind"):
        await Sandbox.get("x", kind="vm")
    with pytest.raises(SandboxError, match="kind"):
        Sandbox.list(kind="vm")
    with pytest.raises(SandboxError, match="not sessions"):
        Sandbox.list(kind="session", limit=1)
    with pytest.raises(SandboxError, match="need kind"):
        Sandbox.list(search="x")


async def test_a_bare_sandbox_has_an_agent_that_raises_on_any_use(install):
    install(routes={"create": (201, {"sandbox": SANDBOX})})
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


# -- the agent ------------------------------------------------------------

TURN = [
    {"type": "run.token_delta", "data": {"text": "Hel"}, "run_id": "r1"},
    {
        "type": "run.human_input_requested",
        "data": {"hitl_id": "h1", "tool_name": "bash"},
        "run_id": "r1",
    },
    {"type": "run.token_delta", "data": {"text": "lo"}, "run_id": "r1"},
    {"type": "run.completed", "data": {}, "run_id": "r1"},
]


async def test_run_streams_text_and_answers_approvals_with_sync_or_async_handlers(
    install,
):
    sessions = FakeSessions(TURN)
    install(sessions=sessions)
    box = await Sandbox.create(agent=AGENT)
    text = []

    async def on_text(chunk):
        text.append(chunk)

    result = await box.agent.run(
        "hi", on_text=on_text, on_approval=lambda request: request.approve()
    )
    assert (result.final_output, result.ok) == ("Hello", True)
    assert text == ["Hel", "lo"]

    async def reject(request):
        request.reject("not now")

    await box.agent.run("hi", on_approval=reject)
    await box.agent.run("hi")
    assert sessions.resolved == [
        ("h1", "HITL_OUTCOME_APPROVE", None),
        ("h1", "HITL_OUTCOME_REJECT", "not now"),
    ]
    assert box.agent.on_approval(lambda request: request.defer()) is box.agent
    await box.agent.run("hi")
    assert sessions.resolved[-1] == ("h1", "HITL_OUTCOME_DEFER", None)


async def test_approve_send_events_history(install):
    sessions = FakeSessions(TURN)
    install(sessions=sessions)
    box = await Sandbox.create(agent=AGENT)
    await box.agent.approve("a")
    await box.agent.reject("b", "no")
    assert [r[:2] for r in sessions.resolved] == [
        ("a", "HITL_OUTCOME_APPROVE"),
        ("b", "HITL_OUTCOME_REJECT"),
    ]
    with pytest.raises(SandboxError, match="outcome"):
        await box.agent.resolve_approval("c", "maybe")
    assert await box.agent.send("go") == "r1"
    stream = await box.agent.events(replay_from="e0")
    assert len([e async for e in stream]) == 4
    assert ("stream", "ses-1", {"replay_from": "e0"}) in sessions.calls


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
    await box.trigger("docs-sync", "Sync", cron="0 * * * *", pause=True)
    assert ("pause", "ses-1") in box._client.agents.sessions.calls
    body = box._client.agents.created[0]
    assert (body["session_mode"], body["bound_session_id"]) == ("reuse", "ses-1")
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
    assert box._client.agents.created[-1]["bound_session_id"] == "ses-1"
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
    assert (await bound.Sandbox.get("ses-1", kind="session")).kind == "session"
    assert (await bound.Sandbox.get_session("ses-1")).kind == "session"
    assert [b.kind async for b in bound.Sandbox.list(kind="session")] == [
        "session",
        "session",
    ]
    await bound.Sandbox.trigger("t", "p", agent=AGENT, cron="* * * * *")
    assert set(seen) == {("t", "https://x")}


# -- no HTTP response from the harness ---------------------------------------


async def test_mapped_exec_gives_up_when_the_harness_never_answers(install):
    from azure.core.exceptions import ServiceResponseTimeoutError

    client = install()
    created = await Sandbox.create(agent=AGENT)
    client.agents.sessions.failures["exec"] = ServiceResponseTimeoutError(
        "Read timed out"
    )
    with pytest.raises(SandboxTimeoutError, match="may still be running"):
        await created.exec("sleep 30", timeout=5)
    call = [c for c in client.agents.sessions.calls if c[0] == "exec"][-1]
    assert (call[2]["timeout_seconds"], call[2]["timeout"]) == (5, 20.0)


async def test_harness_refused_host_is_a_sandbox_error(install):
    from azure.core.exceptions import ServiceRequestError

    client = install()
    created = await Sandbox.create(agent=AGENT)
    client.agents.sessions.failures["exec"] = ServiceRequestError("connection refused")
    with pytest.raises(SandboxError, match="connection refused") as err:
        await created.exec("true", timeout=5)
    assert "may still be running" not in str(err.value)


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
