# pylint: disable=missing-function-docstring,redefined-outer-name,protected-access
"""Mocked tests for agent sandboxes (``pydo.sandbox``): sessions, triggers and the kind split."""

import json
from types import SimpleNamespace

import pytest
import responses
from azure.core.exceptions import HttpResponseError

from pydo.agents import AgentSession
from pydo.sandbox._exec import ExecResult
from pydo.sandbox.errors import from_harness_error
from pydo.sandbox import (
    Agent,
    AgentSandbox,
    AuthenticationError,
    CommandError,
    ConflictError,
    Email,
    Image,
    NotFoundError,
    Permissions,
    RateLimitError,
    Bash,
    Sandbox,
    SandboxClient,
    SandboxError,
    SandboxTimeoutError,
    Secret,
    Slack,
    StateError,
    Trigger,
    UnsupportedError,
)

API = "https://sandbox.test"
CONN = {"token": "test-token", "api_url": API}
SESSIONS = API + "/v2/agents/sessions"
CONFIGS = API + "/v2/agents/configs"
TRIGGERS = API + "/v2/agents/triggers"

SESSION = {
    "session_id": "ses-1",
    "name": "session-opencode",
    "status": "SESSION_STATUS_READY",
    "sandbox_id": "sb-1",
    "config_id": "cfg-1",
}
SANDBOX = {
    "sandbox_id": "sb-1",
    "template": "coding-base",
    "state": "SANDBOX_STATE_RUNNING",
    "size_slug": "mars-2vcpu-4gb",
}
AGENT = Agent("opencode", model="anthropic-claude-sonnet-5.5")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("DIGITALOCEAN_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("DIGITALOCEAN_TOKEN", raising=False)
    monkeypatch.delenv("DIGITALOCEAN_API_URL", raising=False)


@pytest.fixture
def rsps():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


@pytest.fixture
def box(rsps):
    rsps.add(responses.POST, SESSIONS, json={"session": SESSION}, status=201)
    created = Sandbox.create(agent=AGENT, **CONN)
    rsps.calls.reset()
    return created


def manifest_sent(rsps, index=0):
    return json.loads(rsps.calls[index].request.body)


# -- create ---------------------------------------------------------------


def test_create_with_an_agent_starts_a_session(rsps):
    rsps.add(responses.POST, SESSIONS, json={"session": SESSION}, status=201)
    created = Sandbox.create(
        agent=Agent(
            "opencode",
            model="anthropic-claude-sonnet-5.5",
            env={"A": "1"},
            secrets={"K": "v"},
            permissions=Permissions(default="ask", allow=[Bash("git *"), "file.read"]),
        ),
        image="acme/tools",
        egress=["api.github.com"],
        secrets={"TOKEN": Secret("t")},
        **CONN,
    )
    assert isinstance(created, AgentSandbox)
    assert (created.kind, created.session_id, created.sandbox_id) == (
        "session",
        "ses-1",
        "sb-1",
    )
    request = rsps.calls[0].request
    assert request.headers["Content-Type"] == "application/x-yaml"
    assert request.headers["Authorization"] == "Bearer test-token"
    assert json.loads(request.body) == {
        "harness": "opencode",
        "env": {
            "A": "1",
            "HARNESS_INFERENCE_MODEL": "anthropic-claude-sonnet-5.5",
        },
        "secrets": {"K": "v", "TOKEN": "t"},
        "permissions": {
            "default": "ask",
            "rules": [
                {
                    "tool": "bash",
                    "match": {"command": "git *"},
                    "action": "allow",
                },
                {"tool": "file.read", "action": "allow"},
            ],
        },
        "template": "acme/tools",
        "egress": ["api.github.com"],
    }
    assert len(rsps.calls) == 1


def test_create_with_a_manifest_sends_it_verbatim(rsps):
    rsps.add(responses.POST, SESSIONS, json={"session": SESSION}, status=201)
    Sandbox.create(manifest="harness: opencode\nenv:\n  A: '1'\n", **CONN)
    assert rsps.calls[0].request.body == b"harness: opencode\nenv:\n  A: '1'\n"


def test_create_waits_for_a_session_that_is_not_ready(rsps):
    booting = {**SESSION, "status": "SESSION_STATUS_PROVISIONING"}
    rsps.add(responses.POST, SESSIONS, json={"session": booting}, status=201)
    rsps.add(responses.GET, SESSIONS + "/ses-1", json={"session": SESSION})
    created = Sandbox.create(agent=AGENT, **CONN)
    assert created.status == "SESSION_STATUS_READY"


@pytest.mark.parametrize(
    "options, match",
    [
        ({"manifest": "env: {}\n"}, "name an agent"),
        ({"manifest": "harness: sandbox\n"}, "name an agent"),
        ({"manifest": {"harness": "none"}}, "name an agent"),
        ({"agent": Agent("")}, "harness"),
        ({"agent": AGENT, "manifest": "harness: x\n"}, "not both"),
        ({"agent": AGENT, "template": "t"}, "cannot be combined with template"),
        ({"manifest": "harness: x\n", "egress": "none"}, "put egress in it"),
        (
            {
                "agent": Agent(
                    "opencode", env={"HARNESS_INFERENCE_MODEL": "x"}, model="y"
                )
            },
            "not both",
        ),
        (
            {"agent": Agent("opencode", secrets={"A": "1"}), "secrets": {"A": "2"}},
            "both",
        ),
        ({"agent": AGENT, "image": "t", "environment": "coding"}, "not both"),
        ({"agent": AGENT, "egress": "sometimes"}, "egress must be"),
    ],
)
def test_a_bad_agent_create_fails_before_any_request(rsps, options, match):
    with pytest.raises(SandboxError, match=match):
        Sandbox.create(**options, **CONN)
    assert not rsps.calls


def test_an_agent_create_refuses_what_the_sessions_api_cannot_do(rsps):
    with pytest.raises(UnsupportedError, match="name"):
        Sandbox.create(agent=AGENT, name="x", **CONN)
    with pytest.raises(UnsupportedError, match="bound to hosts"):
        Sandbox.create(agent=AGENT, secrets={"K": Secret("v", hosts=["a.com"])}, **CONN)
    with pytest.raises(UnsupportedError, match="registry image"):
        Sandbox.create(agent=AGENT, image=Image.from_registry("r/i:1"), **CONN)
    assert not rsps.calls


def test_a_failed_session_is_destroyed(rsps):
    booting = {**SESSION, "status": "SESSION_STATUS_PROVISIONING"}
    failed = {**SESSION, "status": "SESSION_STATUS_FAILED"}
    rsps.add(responses.POST, SESSIONS, json={"session": booting}, status=201)
    rsps.add(responses.GET, SESSIONS + "/ses-1", json={"session": failed})
    rsps.add(responses.DELETE, SESSIONS + "/ses-1", status=204)
    rsps.add(responses.DELETE, CONFIGS + "/cfg-1", status=204)
    with pytest.raises(RuntimeError, match="FAILED"):
        Sandbox.create(agent=AGENT, **CONN)
    assert [c.request.method for c in rsps.calls[-2:]] == ["DELETE", "DELETE"]


def test_create_without_an_agent_is_the_sandbox_api(rsps):
    rsps.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": SANDBOX}, status=201
    )
    sbx = Sandbox.create(egress="none", **CONN)
    assert (sbx.kind, sbx.sandbox_id) == ("sandbox", "sb-1")
    assert manifest_sent(rsps)["allow_internet_access"] is False
    assert len(rsps.calls) == 1


@pytest.mark.parametrize(
    "option",
    [
        "cpu",
        "memory_gb",
        "timeout",
        "idle_timeout",
        "on_idle",
        "metadata",
        "labels",
        "workspace",
        "profile",
        "signals",
        "gpu",
        "managed",
    ],
)
def test_options_no_api_honors_raise_before_any_request(rsps, option):
    for extra in ({}, {"agent": AGENT}):
        with pytest.raises(UnsupportedError, match=option):
            Sandbox.create(**{option: 1}, **extra, **CONN)
    assert not rsps.calls


def test_mounts_are_for_a_bare_sandbox_only(rsps):
    with pytest.raises(UnsupportedError, match="mounts"):
        Sandbox.create(mounts=[{"path": "/workspace/d"}], agent=AGENT, **CONN)
    assert not rsps.calls


def test_a_name_on_a_bare_sandbox_is_unsupported_and_other_keywords_stay_a_type_error(
    rsps,
):
    with pytest.raises(UnsupportedError, match="name"):
        Sandbox.create(name="x", **CONN)
    with pytest.raises(TypeError):
        Sandbox.create(shape="round", **CONN)
    assert not rsps.calls


def test_bare_sandbox_egress_takes_none_unrestricted_or_empty_only(rsps):
    with pytest.raises(UnsupportedError, match="host allowlist"):
        Sandbox.create(egress=["a.com"], **CONN)
    with pytest.raises(UnsupportedError, match="host allowlist"):
        Sandbox.create(egress={"allow_hosts": ["a.com"]}, **CONN)
    with pytest.raises(SandboxError, match="not both"):
        Sandbox.create(egress="none", allow_internet_access=True, **CONN)
    assert not rsps.calls


def test_the_token_can_come_from_digitalocean_token(monkeypatch, rsps):
    monkeypatch.setenv("DIGITALOCEAN_TOKEN", "from-env")
    rsps.add(responses.POST, SESSIONS, json={"session": SESSION}, status=201)
    Sandbox.create(agent=AGENT, api_url=API)
    assert rsps.calls[0].request.headers["Authorization"] == "Bearer from-env"
    monkeypatch.delenv("DIGITALOCEAN_TOKEN")
    with pytest.raises(AuthenticationError, match="DIGITALOCEAN_ACCESS_TOKEN"):
        Sandbox.create(agent=AGENT)


# -- the two APIs on one box ----------------------------------------------


def test_exec_runs_through_the_harness_exec(box, rsps):
    rsps.add(
        responses.POST,
        SESSIONS + "/ses-1/sandbox/exec",
        json={"exit_code": 0, "stdout": "hi\n", "stderr": ""},
    )
    result = box.exec("echo hi", cwd="/workspace", timeout="1m", check=True)
    assert (result.stdout, result.stderr, result.exit_code, result.ok) == (
        "hi\n",
        "",
        0,
        True,
    )
    assert isinstance(result, ExecResult) and result.duration_ms >= 0
    assert box.exec.run(["ls", "-la"]).ok
    assert [c.request.url for c in rsps.calls] == [SESSIONS + "/ses-1/sandbox/exec"] * 2
    assert json.loads(rsps.calls[0].request.body) == {
        "argv": ["runuser", "-u", "agent", "--", "bash", "-lc", "echo hi"],
        "workdir": "/workspace",
        "timeout_seconds": 60,
    }
    assert json.loads(rsps.calls[1].request.body) == {
        "argv": ["runuser", "-u", "agent", "--", "ls", "-la"]
    }


def test_exec_user_root_has_no_wrapper_and_other_users_are_passed_through(box, rsps):
    rsps.add(
        responses.POST,
        SESSIONS + "/ses-1/sandbox/exec",
        json={"exit_code": 0, "stdout": "", "stderr": ""},
    )
    box.exec("id", user="root")
    box.exec(["id"], user="0", cwd="/tmp")
    box.exec("id", user="builder")
    bodies = [json.loads(c.request.body) for c in rsps.calls]
    assert bodies == [
        {"argv": ["bash", "-lc", "id"]},
        {"argv": ["id"], "workdir": "/tmp"},
        {"argv": ["runuser", "-u", "builder", "--", "bash", "-lc", "id"]},
    ]


def test_exec_user_must_be_a_name_without_spaces(box, rsps):
    for bad in ("", "a b", " ", None, 5):
        with pytest.raises(SandboxError, match="user"):
            box.exec("id", user=bad)
    assert not rsps.calls


def test_exec_returns_a_failed_exit_and_check_raises(box, rsps):
    rsps.add(
        responses.POST,
        SESSIONS + "/ses-1/sandbox/exec",
        json={"exit_code": 3, "stdout": "", "stderr": "boom\n"},
    )
    result = box.exec("exit 3")
    assert (result.exit_code, result.ok, result.stderr) == (3, False, "boom\n")
    with pytest.raises(CommandError) as err:
        box.exec("exit 3", check=True)
    assert err.value.result.exit_code == 3
    rsps.replace(responses.POST, SESSIONS + "/ses-1/sandbox/exec", json={})
    assert box.exec("true").ok


def test_exec_options_the_harness_cannot_honor_are_refused(box, rsps):
    for options in (
        {"env": {"A": "1"}},
        {"env_vars": {"A": "1"}},
        {"stdin": "x"},
        {"on_stdout": print},
        {"on_stderr": print},
        {"pty": True},
    ):
        with pytest.raises(UnsupportedError, match="box.agent.exec"):
            box.exec("true", **options)
    with pytest.raises(UnsupportedError, match="box.agent.exec"):
        box.exec.stream("true")
    with pytest.raises(UnsupportedError, match="box.agent.exec"):
        box.exec.start("cat")
    with pytest.raises(SandboxError, match="not both"):
        box.exec("true", timeout=1, timeout_seconds=1)
    assert not rsps.calls


def test_pause_and_resume_go_to_the_harness_session(box, rsps):
    rsps.add(responses.POST, SESSIONS + "/ses-1/pause", json={"session": SESSION})
    rsps.add(responses.POST, SESSIONS + "/ses-1/resume", json={"session": SESSION})
    box.pause()
    box.resume()
    assert [c.request.url for c in rsps.calls] == [
        SESSIONS + "/ses-1/pause",
        SESSIONS + "/ses-1/resume",
    ]


def test_the_sandbox_api_members_are_refused_without_a_request(box, rsps):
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
    with pytest.raises(UnsupportedError, match="use box.agent.upload_file"):
        box.files  # pylint: disable=pointless-statement
    with pytest.raises(UnsupportedError, match="not supported on an agent sandbox"):
        box.spawn("sleep 1")
    assert not rsps.calls


def test_a_sandbox_id_follows_the_session_record(box):
    box._session._raw = {"session": {**SESSION, "sandbox_id": "sb-2"}}
    assert box.sandbox_id == "sb-2"
    box._session._raw = {"session": {"session_id": "ses-1"}}
    with pytest.raises(SandboxError, match="no sandbox yet"):
        box.sandbox_id  # pylint: disable=pointless-statement


def test_agent_calls_go_to_the_harness_api(box, rsps):
    rsps.add(responses.GET, SESSIONS + "/ses-1", json={"session": SESSION})
    rsps.add(
        responses.POST,
        SESSIONS + "/ses-1/sandbox/exec",
        json={"exit_code": 0, "stdout": "hi\n"},
    )
    assert box.agent.refresh().status == "SESSION_STATUS_READY"
    assert box.agent.exec("echo", "hi").stdout == "hi\n"
    assert box.agent().refresh.__name__ == "refresh"
    assert [c.request.url for c in rsps.calls] == [
        SESSIONS + "/ses-1",
        SESSIONS + "/ses-1/sandbox/exec",
    ]


def test_harness_errors_are_sandbox_errors_by_status(box, rsps):
    rsps.add(responses.GET, SESSIONS + "/ses-1", json={"message": "gone"}, status=404)
    rsps.add(
        responses.POST, SESSIONS + "/ses-1/pause", json={"message": "busy"}, status=409
    )
    with pytest.raises(NotFoundError) as gone:
        box.agent.refresh()
    assert gone.value.status == 404
    with pytest.raises(StateError):
        box.agent.pause()
    with pytest.raises(ConflictError):
        box.agent.pause()


def test_a_harness_error_keeps_its_retry_after_and_request_id():
    response = SimpleNamespace(
        status_code=429,
        reason="Too Many Requests",
        headers={"Retry-After": "7", "x-request-id": "req-1"},
        json=lambda: {"message": "slow down"},
    )
    err = from_harness_error(HttpResponseError(response=response))
    assert isinstance(err, RateLimitError)
    assert (err.status, err.retry_after, err.request_id) == (429, 7, "req-1")
    assert isinstance(from_harness_error(TimeoutError("late")), SandboxTimeoutError)
    other = ValueError("x")
    assert from_harness_error(other) is other


def test_checkpoint_and_port_forward_use_the_harness_names(box, rsps):
    rsps.add(
        responses.POST,
        SESSIONS + "/ses-1/checkpoints",
        json={"checkpoint": {"checkpoint_id": "cp-1"}},
    )
    assert box.agent.checkpoint(label="x").checkpoint.checkpoint_id == "cp-1"
    assert "ses-1" in box.agent.port_forward(8080)


def test_what_a_session_cannot_do_is_unsupported(box, rsps):
    with pytest.raises(UnsupportedError, match="detach"):
        box.agent.detach()
    with pytest.raises(UnsupportedError, match="cancel"):
        box.agent.cancel()
    with pytest.raises(UnsupportedError, match="after create"):
        box.agent("codex", model="x")
    with pytest.raises(UnsupportedError, match="purge_history"):
        box.delete(purge_history=True)
    assert not rsps.calls


# -- kill and delete ------------------------------------------------------


def test_kill_destroys_the_session_and_its_config(box, rsps):
    rsps.add(responses.DELETE, SESSIONS + "/ses-1", status=204)
    rsps.add(responses.DELETE, CONFIGS + "/cfg-1", status=204)
    assert box.kill() is True
    assert [(c.request.method, c.request.url) for c in rsps.calls] == [
        ("DELETE", SESSIONS + "/ses-1"),
        ("DELETE", CONFIGS + "/cfg-1"),
    ]


def test_kill_is_false_when_the_session_is_gone_and_still_deletes_the_config(box, rsps):
    rsps.add(
        responses.DELETE, SESSIONS + "/ses-1", json={"message": "gone"}, status=404
    )
    rsps.add(responses.DELETE, CONFIGS + "/cfg-1", json={"message": "gone"}, status=404)
    assert box.delete() is False
    assert [c.request.url for c in rsps.calls] == [
        SESSIONS + "/ses-1",
        CONFIGS + "/cfg-1",
    ]


def test_a_config_a_fork_still_uses_is_left_for_it(box, rsps):
    rsps.add(responses.DELETE, SESSIONS + "/ses-1", status=204)
    rsps.add(
        responses.DELETE, CONFIGS + "/cfg-1", json={"message": "in use"}, status=409
    )
    assert box.kill() is True


def test_kill_raises_other_failures(box, rsps):
    rsps.add(responses.DELETE, SESSIONS + "/ses-1", json={"message": "no"}, status=403)
    with pytest.raises(SandboxError) as err:
        box.kill()
    assert err.value.status == 403


def test_leaving_the_with_block_kills_the_session(rsps):
    rsps.add(responses.POST, SESSIONS, json={"session": SESSION}, status=201)
    rsps.add(responses.DELETE, SESSIONS + "/ses-1", status=204)
    rsps.add(responses.DELETE, CONFIGS + "/cfg-1", status=204)
    with Sandbox.create(agent=AGENT, **CONN):
        pass
    assert [c.request.method for c in rsps.calls] == ["POST", "DELETE", "DELETE"]
    assert rsps.calls[1].request.url == SESSIONS + "/ses-1"


# -- get, list and kind ---------------------------------------------------


def test_get_by_kind(rsps):
    rsps.add(responses.GET, API + "/v2/sandboxes/sb-1", json={"sandbox": SANDBOX})
    rsps.add(responses.GET, SESSIONS + "/ses-1", json={"session": SESSION})
    assert Sandbox.get("sb-1", **CONN).kind == "sandbox"
    for found in (
        Sandbox.get("ses-1", kind="session", **CONN),
        Sandbox.get_session("ses-1", **CONN),
    ):
        assert (found.kind, found.session_id, found.sandbox_id) == (
            "session",
            "ses-1",
            "sb-1",
        )
    assert [c.request.url for c in rsps.calls] == [
        API + "/v2/sandboxes/sb-1",
        SESSIONS + "/ses-1",
        SESSIONS + "/ses-1",
    ]


def test_an_unknown_kind_fails_before_any_request(rsps):
    with pytest.raises(SandboxError, match="kind"):
        Sandbox.get("x", kind="vm", **CONN)
    with pytest.raises(SandboxError, match="kind"):
        Sandbox.list(kind="vm", **CONN)
    with pytest.raises(SandboxError, match="session"):
        Sandbox.get_session(" ", **CONN)
    assert not rsps.calls


def test_list_sessions_walks_the_pages_and_filters(rsps):
    rsps.add(
        responses.GET,
        SESSIONS,
        json={
            "sessions": [SESSION, {**SESSION, "session_id": "ses-2"}],
            "next_page_token": "p2",
        },
    )
    rsps.add(
        responses.GET,
        SESSIONS,
        json={"sessions": [{**SESSION, "session_id": "ses-3"}]},
    )
    boxes = list(
        Sandbox.list(kind="session", status="SESSION_STATUS_READY", search="x", **CONN)
    )
    assert [b.session_id for b in boxes] == ["ses-1", "ses-2", "ses-3"]
    assert all(isinstance(b, AgentSandbox) for b in boxes)
    assert "status=SESSION_STATUS_READY" in rsps.calls[0].request.url
    assert "name=x" in rsps.calls[0].request.url
    assert "page_token=p2" in rsps.calls[1].request.url


def test_list_keeps_each_kind_to_its_own_options(rsps):
    with pytest.raises(SandboxError, match="not sessions"):
        Sandbox.list(kind="session", limit=3, **CONN)
    with pytest.raises(SandboxError, match="need kind"):
        Sandbox.list(status="x", **CONN)
    rsps.add(responses.GET, API + "/v2/sandboxes", json={"sandboxes": [SANDBOX]})
    assert [s.kind for s in Sandbox.list(**CONN)] == ["sandbox"]


# -- a bare sandbox has no agent -----------------------------------------


def test_a_bare_sandbox_has_an_agent_that_raises_on_any_use(rsps):
    rsps.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": SANDBOX}, status=201
    )
    sbx = Sandbox.create(**CONN)
    assert sbx.agent is not None
    for use in (
        lambda: sbx.agent.run("hi"),
        lambda: sbx.agent.files.write,
        lambda: sbx.agent("codex"),
        lambda: sbx.agent.exec("ls"),
        lambda: sbx.agent.refresh(),
    ):
        with pytest.raises(UnsupportedError, match='kind "sandbox"') as err:
            use()
        assert "Sandbox.create(agent=...)" in str(err.value)
    with pytest.raises(UnsupportedError, match="purge_history"):
        sbx.delete(purge_history=True)
    assert len(rsps.calls) == 1


# -- the agent: run, approvals, events ------------------------------------


class FakeStream:
    def __init__(self, events):
        self.events = events
        self.closed = False

    def __iter__(self):
        return iter(self.events)

    def close(self):
        self.closed = True


class FakeSessions:
    def __init__(self, events=()):
        self.events = list(events)
        self.resolved = []
        self.sent = []

    def stream(self, _session_id, **kwargs):
        return FakeStream(self.events)

    def send_input(self, _session_id, *, text):
        self.sent.append(text)
        return {"run_id": "r1"}

    def resolve_hitl(
        self, _session_id, request_id, *, outcome, reason=None, source=None
    ):
        self.resolved.append((request_id, outcome, reason))

    def history_page(self, _session_id, *, before, limit=None):
        return SimpleNamespace(events=[], before=before, limit=limit)


def fake_box(events=()):
    sessions = FakeSessions(events)
    session = AgentSession(sessions, "ses-1", raw={"session": SESSION})
    return AgentSandbox(SimpleNamespace(), session), sessions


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


def test_run_streams_text_and_answers_approvals():
    box, sessions = fake_box(TURN)
    seen, text = [], []

    def handler(request):
        seen.append((request.id, request.tool))
        request.reject("not now")

    result = box.agent.run("hi", on_text=text.append, on_approval=handler)
    assert result.final_output == "Hello" and result.ok
    assert text == ["Hel", "lo"]
    assert seen == [("h1", "bash")]
    assert sessions.sent == ["hi"]
    assert sessions.resolved == [("h1", "HITL_OUTCOME_REJECT", "not now")]


def test_a_request_nobody_answers_stays_pending():
    box, sessions = fake_box(TURN)
    box.agent.run("hi")
    box.agent.run("hi", on_approval=lambda request: None)
    assert sessions.resolved == []


def test_on_approval_sets_a_default_handler_and_chains():
    box, sessions = fake_box(TURN)
    assert box.agent.on_approval(lambda request: request.approve()) is box.agent
    box.agent.run("hi")
    assert sessions.resolved == [("h1", "HITL_OUTCOME_APPROVE", None)]


def test_approve_reject_and_defer_by_id():
    box, sessions = fake_box()
    box.agent.approve("a")
    box.agent.reject("b", "no")
    box.agent.defer("c")
    assert sessions.resolved == [
        ("a", "HITL_OUTCOME_APPROVE", None),
        ("b", "HITL_OUTCOME_REJECT", "no"),
        ("c", "HITL_OUTCOME_DEFER", None),
    ]
    with pytest.raises(SandboxError, match="outcome"):
        box.agent.resolve_approval("d", "maybe")


def test_send_events_and_history():
    box, sessions = fake_box(TURN)
    assert box.agent.send("go") == "r1"
    assert sessions.sent == ["go"]
    assert len(list(box.agent.events())) == 4
    assert box.agent.history(before="e1", limit=5).before == "e1"


# -- triggers -------------------------------------------------------------

CREATED = {"trigger": {"trigger_id": "t-1", "name": "standup"}}


def test_sandbox_trigger_starts_a_fresh_session_per_run(rsps):
    rsps.add(responses.POST, TRIGGERS, json=CREATED, status=201)
    created = Sandbox.trigger(
        "standup",
        "Write a status note",
        agent=Agent("opencode", secrets={"OPENAI_API_KEY": "k"}),
        cron="0 9 * * 1-5",
        timezone="Asia/Kolkata",
        output=Email("me@example.com"),
        **CONN,
    )
    assert created.trigger_id == "t-1"
    body = manifest_sent(rsps)
    assert json.loads(body.pop("session_template")) == {
        "harness": "opencode",
        "secrets": {"OPENAI_API_KEY": "k"},
    }
    assert body == {
        "kind": "cron",
        "name": "standup",
        "prompt_template": "Write a status note",
        "session_mode": "fresh",
        "output": {"mode": "email", "email": "me@example.com"},
        "cron": {"cron_expr": "0 9 * * 1-5", "timezone": "Asia/Kolkata"},
    }


def test_a_webhook_trigger_returns_the_setup_with_its_secret(rsps):
    created = {
        "trigger": {
            "trigger_id": "t-2",
            "webhook": {"webhook_url": API + "/v2/agents/triggers/t-2/webhook"},
        },
        "webhook_secret": "whsec_once",
    }
    rsps.add(responses.POST, TRIGGERS, json=created, status=201)
    rsps.add(
        responses.GET,
        API + "/v2/agents/webhook-providers",
        json={
            "providers": [
                {
                    "key": "github",
                    "display_name": "GitHub",
                    "paste_hint": "Content type: JSON",
                }
            ]
        },
    )
    result = Sandbox.trigger(
        "prs",
        "Review it",
        manifest="harness: opencode\n",
        webhook="github",
        output=Slack("https://hooks.slack.test/x"),
        **CONN,
    )
    assert result.trigger.trigger_id == "t-2"
    assert result.setup.secret == "whsec_once"
    assert "Configure a GitHub webhook:" in result.setup.text
    assert "Content type: JSON" in result.setup.text
    body = manifest_sent(rsps)
    assert body["kind"] == "webhook" and body["webhook"] == {"provider": "github"}
    assert body["output"] == {
        "mode": "slack",
        "slack": {"webhook_url": "https://hooks.slack.test/x"},
    }
    assert body["session_template"] == "harness: opencode\n"


def test_a_webhook_trigger_keeps_its_secret_when_the_provider_list_fails(rsps):
    created = {
        "trigger": {"trigger_id": "t-2", "webhook": {"webhook_url": "https://u"}},
        "webhook_secret": "s",
    }
    rsps.add(responses.POST, TRIGGERS, json=created, status=201)
    rsps.add(responses.GET, API + "/v2/agents/webhook-providers", status=403)
    result = Sandbox.trigger(
        "p", "go", manifest="harness: opencode\n", webhook="custom", **CONN
    )
    assert result.setup.secret == "s"


@pytest.mark.parametrize(
    "options, match",
    [
        ({"name": " ", "cron": "* * * * *"}, "`name` is required"),
        ({"prompt": "", "cron": "* * * * *"}, "`prompt` is required"),
        ({}, "not both or neither"),
        ({"cron": "* * * * *", "webhook": "github"}, "not both or neither"),
        ({"cron": " "}, "must not be empty"),
        ({"webhook": "bitbucket"}, "github, gitlab or custom|must be"),
        ({"cron": "* * * * *", "agent": AGENT, "manifest": "harness: x\n"}, "not both"),
        ({"cron": "* * * * *"}, "`agent` or `manifest`"),
        ({"cron": "* * * * *", "manifest": "env: {}\n"}, "name an agent"),
    ],
)
def test_trigger_requests_are_checked_before_any_request(rsps, options, match):
    args = {"name": "n", "prompt": "p", **options}
    with pytest.raises(SandboxError, match=match):
        Sandbox.trigger(args.pop("name"), args.pop("prompt"), **args, **CONN)
    assert not rsps.calls


def test_box_trigger_binds_the_session_and_can_pause_it_first(box, rsps):
    rsps.add(responses.POST, SESSIONS + "/ses-1/pause", json={"session": SESSION})
    rsps.add(responses.POST, TRIGGERS, json=CREATED, status=201)
    box.trigger("docs-sync", "Sync the docs", cron="0 * * * *", pause=True)
    assert [c.request.url for c in rsps.calls] == [SESSIONS + "/ses-1/pause", TRIGGERS]
    body = manifest_sent(rsps, 1)
    assert body["session_mode"] == "reuse" and body["bound_session_id"] == "ses-1"
    assert body["cron"] == {"cron_expr": "0 * * * *", "timezone": "UTC"}
    assert body["output"] == {"mode": "none"}
    with pytest.raises(SandboxError, match="box.trigger"):
        box.trigger("x", "y")
    with pytest.raises(TypeError):
        box.trigger(
            "x", "y", cron="* * * * *", agent=AGENT
        )  # pylint: disable=unexpected-keyword-arg


def test_trigger_create_and_cron(box, rsps):
    rsps.add(responses.POST, TRIGGERS, json=CREATED, status=201)
    Trigger.create(name="a", prompt="p", cron="* * * * *", agent=AGENT, **CONN)
    assert manifest_sent(rsps)["session_mode"] == "fresh"
    Trigger.cron(
        "0 9 * * *", tz="Europe/Paris", prompt="p", manifest="harness: x\n", **CONN
    )
    body = manifest_sent(rsps, 1)
    assert body["cron"] == {"cron_expr": "0 9 * * *", "timezone": "Europe/Paris"}
    assert body["name"].startswith("cron-")
    Trigger.create(name="b", prompt="p", cron="* * * * *", sandbox=box)
    assert manifest_sent(rsps, 2)["bound_session_id"] == "ses-1"


def test_trigger_create_checks_its_options(box, rsps):
    with pytest.raises(UnsupportedError, match="profile"):
        Trigger.create(name="a", prompt="p", cron="* * * * *", agent=AGENT, profile="x")
    with pytest.raises(TypeError):
        Trigger.create(name="a", prompt="p", cron="* * * * *", agent=AGENT, shape=1)
    with pytest.raises(SandboxError, match="drop `token`"):
        Trigger.create(name="a", prompt="p", cron="* * * * *", sandbox=box, **CONN)
    with pytest.raises(SandboxError, match="not both"):
        Trigger.create(name="a", prompt="p", cron="* * * * *", sandbox=box, agent=AGENT)
    with pytest.raises(SandboxError, match="tz"):
        Trigger.cron("* * * * *", tz="UTC", timezone="UTC", prompt="p", agent=AGENT)
    bare = SimpleNamespace(kind="sandbox")
    with pytest.raises(UnsupportedError, match="agent session"):
        Trigger.create(name="a", prompt="p", cron="* * * * *", sandbox=bare)
    assert not rsps.calls


# -- the client -----------------------------------------------------------


def test_the_client_binds_the_connection_for_every_form(rsps):
    rsps.add(responses.POST, SESSIONS, json={"session": SESSION}, status=201)
    rsps.add(responses.GET, SESSIONS + "/ses-1", json={"session": SESSION})
    rsps.add(responses.GET, SESSIONS, json={"sessions": [SESSION]})
    rsps.add(responses.POST, TRIGGERS, json=CREATED, status=201)
    client = SandboxClient(**CONN)
    assert client.Sandbox.create(agent=AGENT).kind == "session"
    assert client.Sandbox.get("ses-1", kind="session").kind == "session"
    assert client.Sandbox.get_session("ses-1").kind == "session"
    assert [b.kind for b in client.Sandbox.list(kind="session")] == ["session"]
    client.Sandbox.trigger("t", "p", agent=AGENT, cron="* * * * *")
    assert all(
        c.request.headers["Authorization"] == "Bearer test-token" for c in rsps.calls
    )


def test_approval_request_reads_the_tool_and_command_from_the_payload():
    turn = [
        {
            "type": "run.human_input_requested",
            "data": {
                "hitl_id": "h2",
                "payload": {
                    "permission": "bash",
                    "metadata": {"command": "mkdir /workspace/x"},
                    "patterns": ["mkdir /workspace/x"],
                },
            },
            "run_id": "r1",
        },
        {"type": "run.completed", "data": {}, "run_id": "r1"},
    ]
    box, _sessions = fake_box(turn)
    seen = []
    box.agent.run(
        "hi",
        on_approval=lambda r: seen.append((r.id, r.tool, r.command)) or r.approve(),
    )
    assert seen == [("h2", "bash", "mkdir /workspace/x")]


# -- no HTTP response from the harness ---------------------------------------


def test_harness_errors_without_a_response_map_to_sandbox_errors():
    from azure.core.exceptions import (
        ServiceRequestError,
        ServiceResponseError,
        ServiceResponseTimeoutError,
    )

    refused = from_harness_error(ServiceRequestError("connection refused"))
    assert type(refused) is SandboxError and "connection refused" in str(refused)
    assert type(from_harness_error(ServiceResponseError("reset"))) is SandboxError
    assert isinstance(
        from_harness_error(ServiceResponseTimeoutError("Read timed out")),
        SandboxTimeoutError,
    )


def test_get_session_on_a_refused_host_is_a_sandbox_error():
    with pytest.raises(SandboxError) as err:
        Sandbox.get_session("ses-1", token="t", api_url="https://127.0.0.1:1")
    assert type(err.value).__module__.startswith("pydo.sandbox")


def test_agent_run_with_a_dead_harness_is_a_sandbox_error(box, monkeypatch):
    from azure.core.exceptions import ServiceRequestError

    def refuse(*_a, **_k):
        raise ServiceRequestError("connection refused")

    monkeypatch.setattr(box._session, "run_streamed", refuse)
    with pytest.raises(SandboxError, match="connection refused"):
        box.agent.run("hi")


def test_mapped_exec_timeout_uses_a_read_timeout_of_n_plus_15(box, monkeypatch):
    seen = {}

    def fake_exec(*_argv, **kwargs):
        seen.update(kwargs)
        return {"exit_code": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(box._session, "exec", fake_exec)
    box.exec("true", timeout=5)
    assert (seen["timeout_seconds"], seen["timeout"]) == (5, 20.0)


def test_mapped_exec_gives_up_when_the_harness_never_answers(box, monkeypatch):
    from azure.core.exceptions import ServiceResponseTimeoutError

    def hang(*_argv, **_kwargs):
        raise ServiceResponseTimeoutError("Read timed out")

    monkeypatch.setattr(box._session, "exec", hang)
    with pytest.raises(SandboxTimeoutError, match="may still be running"):
        box.exec("sleep 30", timeout=5)
    with pytest.raises(SandboxTimeoutError, match="timed out"):
        box.exec("sleep 30")  # no command timeout: a plain transport timeout


def test_mapped_exec_on_a_refused_host_is_a_sandbox_error(box, monkeypatch):
    from azure.core.exceptions import ServiceRequestError

    def refuse(*_argv, **_kwargs):
        raise ServiceRequestError("connection refused")

    monkeypatch.setattr(box._session, "exec", refuse)
    with pytest.raises(SandboxError) as err:
        box.exec("true", timeout=5)
    assert "may still be running" not in str(err.value)


# -- the trigger handle ---------------------------------------------------

WEBHOOK_CREATED = {
    "trigger": {
        "trigger_id": "t-2",
        "name": "pr-reviewer",
        "kind": "webhook",
        "status": "active",
        "webhook": {"webhook_url": API + "/v2/agents/triggers/t-2/webhook"},
    },
    "webhook_secret": "whsec_once",
}


def webhook_handle(rsps):
    rsps.add(responses.POST, TRIGGERS, json=WEBHOOK_CREATED, status=201)
    rsps.add(
        responses.GET, API + "/v2/agents/webhook-providers", json={"providers": []}
    )
    return Trigger.create(
        name="pr-reviewer", prompt="p", webhook="github", agent=AGENT, **CONN
    )


def test_trigger_create_returns_a_handle_with_the_url_and_secret(rsps):
    t = webhook_handle(rsps)
    assert (t.id, t.name, t.kind) == ("t-2", "pr-reviewer", "webhook")
    assert t.url == API + "/v2/agents/triggers/t-2/webhook"
    assert t.secret == "whsec_once"
    assert t["name"] == "pr-reviewer" and t.get("kind") == "webhook"


def test_a_cron_trigger_handle_has_no_url_or_secret(rsps):
    rsps.add(responses.POST, TRIGGERS, json=CREATED, status=201)
    cron = Trigger.create(name="a", prompt="p", cron="* * * * *", agent=AGENT, **CONN)
    assert cron.url is None and cron.secret is None


def test_trigger_pause_resume_update_delete(rsps):
    rsps.add(responses.POST, TRIGGERS, json=CREATED, status=201)
    t = Trigger.create(name="a", prompt="p", cron="* * * * *", agent=AGENT, **CONN)
    one = TRIGGERS + "/t-1"
    rsps.add(
        responses.PATCH,
        one,
        json={"trigger": {"trigger_id": "t-1", "status": "paused"}},
    )
    assert t.pause().status == "paused"
    assert json.loads(rsps.calls[-1].request.body) == {"status": "paused"}
    rsps.add(
        responses.PATCH,
        one,
        json={"trigger": {"trigger_id": "t-1", "status": "active"}},
    )
    assert t.resume().status == "active"
    assert json.loads(rsps.calls[-1].request.body) == {"status": "active"}
    rsps.add(responses.PATCH, one, json={"trigger": {"trigger_id": "t-1", "name": "b"}})
    assert t.update(name="b", prompt="q").name == "b"
    assert json.loads(rsps.calls[-1].request.body) == {
        "name": "b",
        "prompt_template": "q",
    }
    with pytest.raises(SandboxError, match="name"):
        t.update()
    rsps.add(responses.DELETE, one, status=204)
    t.delete()
    assert rsps.calls[-1].request.method == "DELETE"
    t.close()


def test_trigger_rotate_secret_keeps_the_new_secret(rsps):
    t = webhook_handle(rsps)
    rsps.add(
        responses.POST,
        TRIGGERS + "/t-2/rotate-secret",
        json={"webhook_secret": "whsec_new", "previous_secret_revoked": True},
    )
    assert t.rotate_secret(grace_period_seconds=0) == "whsec_new"
    assert t.secret == "whsec_new"
    assert "grace_period_seconds=0" in rsps.calls[-1].request.url


def test_trigger_executions_list_get_cancel(rsps):
    rsps.add(responses.POST, TRIGGERS, json=CREATED, status=201)
    t = Trigger.create(name="a", prompt="p", cron="* * * * *", agent=AGENT, **CONN)
    runs = TRIGGERS + "/t-1/executions"
    rsps.add(
        responses.GET,
        runs,
        json={"executions": [{"execution_id": "e1"}], "next_page_token": "n"},
    )
    rsps.add(responses.GET, runs, json={"executions": [{"execution_id": "e2"}]})
    assert [e["execution_id"] for e in t.executions.list()] == ["e1", "e2"]
    assert "page_token=n" in rsps.calls[-1].request.url
    rsps.add(
        responses.GET, runs + "/e1", json={"execution_id": "e1", "status": "succeeded"}
    )
    assert t.executions.get("e1")["status"] == "succeeded"
    rsps.add(responses.POST, runs + "/e1/cancel", json={"execution_id": "e1"})
    t.executions.cancel("e1", force=True)
    assert "force=true" in rsps.calls[-1].request.url


def test_trigger_for_sandbox_finds_the_bound_trigger(box, rsps):
    rsps.add(
        responses.GET,
        TRIGGERS + "/by-session/ses-1",
        json={"trigger": {"trigger_id": "t-9"}},
    )
    assert Trigger.for_sandbox(box).id == "t-9"
    rsps.replace(
        responses.GET,
        TRIGGERS + "/by-session/ses-1",
        json={"id": "not_found", "message": "x"},
        status=404,
    )
    assert Trigger.for_sandbox(box) is None
    with pytest.raises(UnsupportedError, match="agent session"):
        Trigger.for_sandbox(SimpleNamespace(kind="sandbox"))


def test_trigger_get_by_id_reads_the_record(rsps):
    rsps.add(
        responses.GET,
        TRIGGERS + "/t-5",
        json={"trigger": {"trigger_id": "t-5", "name": "n"}},
    )
    with Trigger.get_by_id("t-5", **CONN) as t:
        assert t.name == "n"
