# pylint: disable=missing-function-docstring,redefined-outer-name,protected-access
"""Mocked tests for agent sandboxes (``pydo.sandbox``): the agent routes, triggers and the kind split."""

import base64
import json
from types import SimpleNamespace

import pytest
import responses
from azure.core.exceptions import HttpResponseError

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
SANDBOXES = API + "/v2/sandboxes"
BOX = SANDBOXES + "/sb-1"
AGENT_API = BOX + "/agent"
SESSIONS = API + "/v2/agents/sessions"
TRIGGERS = API + "/v2/agents/triggers"

SANDBOX = {
    "sandbox_id": "sb-1",
    "template": "coding-opencode",
    "state": "SANDBOX_STATE_RUNNING",
    "size_slug": "mars-2vcpu-4gb",
}
SESSION = {
    "session_id": "sb-1",
    "name": "session-opencode",
    "status": "SESSION_STATUS_READY",
    "sandbox_id": "sb-1",
    "config_id": "cfg-1",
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
    rsps.add(responses.POST, SANDBOXES, json={"sandbox": SANDBOX}, status=201)
    created = Sandbox.create(agent=AGENT, **CONN)
    rsps.calls.reset()
    return created


def manifest_sent(rsps, index=0):
    return json.loads(rsps.calls[index].request.body)


def b64(text):
    return base64.b64encode(text.encode()).decode()


def ev(kind, data=None, run_id="r1", event_id=None):
    return {
        "event_id": event_id or "01-%s-%s" % (kind, json.dumps(data, sort_keys=True)),
        "run_id": run_id,
        "type": kind,
        "data": data or {},
    }


def sse(*events):
    return "".join("event: x\ndata: %s\n\n" % json.dumps(e) for e in events)


def add_feed(rsps, *events, replay_only=None):
    rsps.add(
        responses.GET,
        AGENT_API + "/events",
        body=": keepalive\n\n" + sse(*events),
        content_type="text/event-stream",
    )


# -- create ---------------------------------------------------------------


def test_create_with_an_agent_posts_it_to_the_sandbox_api(rsps):
    rsps.add(responses.POST, SANDBOXES, json={"sandbox": SANDBOX}, status=201)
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
        secrets={"TOKEN": Secret("t", url="https://api.example.com/v1/")},
        **CONN,
    )
    assert isinstance(created, AgentSandbox)
    assert (created.kind, created.session_id, created.sandbox_id) == (
        "session",
        "sb-1",
        "sb-1",
    )
    request = rsps.calls[0].request
    assert request.headers["Authorization"] == "Bearer test-token"
    assert request.headers["Idempotency-Key"]
    assert json.loads(request.body) == {
        "template": "acme/tools",
        "size_slug": "mars-2vcpu-4gb",
        "env_vars": {"A": "1"},
        "network": {"allow_hosts": ["api.github.com"]},
        "agent": {
            "harness": "opencode",
            "model": "anthropic-claude-sonnet-5.5",
            "secrets": {
                "K": {"value": "v"},
                "TOKEN": {"value": "t", "url": "https://api.example.com/v1/"},
            },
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
        },
    }
    assert [c.request.method for c in rsps.calls] == ["POST"]


def test_the_template_follows_the_harness_and_the_create_options_go_through(rsps):
    rsps.add(responses.POST, SANDBOXES, json={"sandbox": SANDBOX}, status=201)
    Sandbox.create(
        agent=Agent("claude-code"),
        size="mars-4vcpu-8gb",
        env_vars={"E": "1"},
        egress="none",
        workspace_id="ws-1",
        ingress_ports=[3000],
        idempotency_key="my-key",
        **CONN,
    )
    request = rsps.calls[0].request
    assert request.headers["Idempotency-Key"] == "my-key"
    assert json.loads(request.body) == {
        "template": "coding-claude-code",
        "size_slug": "mars-4vcpu-8gb",
        "allow_internet_access": False,
        "env_vars": {"E": "1"},
        "workspace_id": "ws-1",
        "ingress_ports": [3000],
        "agent": {"harness": "claude-code"},
    }
    Sandbox.create(
        agent=Agent("codex"),
        network={"allow_hosts": ["a.com"], "allow_ips": ["1.2.3.4"]},
        template="mine",
        **CONN,
    )
    body = manifest_sent(rsps, 1)
    assert body["template"] == "mine"
    assert body["network"] == {"allow_hosts": ["a.com"], "allow_ips": ["1.2.3.4"]}
    assert rsps.calls[1].request.headers["Idempotency-Key"] != "my-key"


def test_a_manifest_is_split_into_the_agent_and_the_create_fields(rsps):
    rsps.add(responses.POST, SANDBOXES, json={"sandbox": SANDBOX}, status=201)
    Sandbox.create(
        manifest=(
            "harness: opencode\n"
            "template: acme/tools\n"
            "size: mars-4vcpu-8gb\n"
            "env:\n  A: '1'\n  HARNESS_INFERENCE_MODEL: m1\n"
            "secrets:\n  K: v\n"
            "egress:\n  allow_hosts: [a.com]\n"
            "system_prompt: be brief\n"
            "tools:\n  - name: do.actions\n"
        ),
        **CONN,
    )
    assert manifest_sent(rsps) == {
        "template": "acme/tools",
        "size_slug": "mars-4vcpu-8gb",
        "env_vars": {"A": "1"},
        "network": {"allow_hosts": ["a.com"]},
        "agent": {
            "harness": "opencode",
            "model": "m1",
            "secrets": {"K": {"value": "v"}},
            "system_prompt": "be brief",
            "tools": [{"name": "do.actions"}],
        },
    }
    Sandbox.create(manifest={"harness": "codex", "model": "x"}, **CONN)
    assert manifest_sent(rsps, 1)["template"] == "coding-codex"
    Sandbox.create(manifest='{"harness": "codex"}', **CONN)
    assert manifest_sent(rsps, 2)["agent"] == {"harness": "codex"}


def test_a_manifest_key_with_no_home_is_named_and_nothing_is_sent(rsps):
    for manifest, key in (
        ({"harness": "opencode", "name": "x"}, "name"),
        ({"harness": "opencode", "metadata": {}}, "metadata"),
        ({"apiVersion": "v1", "harness": "opencode"}, "apiVersion"),
    ):
        with pytest.raises(UnsupportedError, match="`%s`" % key) as err:
            Sandbox.create(manifest=manifest, **CONN)
        assert isinstance(err.value, TypeError)  # the unsupported-option error
    assert not rsps.calls


def test_create_waits_for_a_sandbox_that_is_not_running_yet(rsps):
    booting = {**SANDBOX, "state": "SANDBOX_STATE_CREATING"}
    rsps.add(responses.POST, SANDBOXES, json={"sandbox": booting}, status=201)
    rsps.add(responses.GET, BOX, json={"sandbox": SANDBOX})
    created = Sandbox.create(agent=AGENT, **CONN)
    assert created.status == "SANDBOX_STATE_RUNNING"


def test_a_sandbox_that_will_not_run_is_deleted(rsps):
    booting = {**SANDBOX, "state": "SANDBOX_STATE_CREATING"}
    paused = {**SANDBOX, "state": "SANDBOX_STATE_PAUSED"}
    rsps.add(responses.POST, SANDBOXES, json={"sandbox": booting}, status=201)
    rsps.add(responses.GET, BOX, json={"sandbox": paused})
    rsps.add(responses.DELETE, BOX, status=204)
    with pytest.raises(SandboxError, match="will not become running"):
        Sandbox.create(agent=AGENT, **CONN)
    assert rsps.calls[-1].request.method == "DELETE"


@pytest.mark.parametrize(
    "options, match",
    [
        ({"manifest": "env: {}\n"}, "name an agent"),
        ({"manifest": "harness: sandbox\n"}, "name an agent"),
        ({"manifest": {"harness": "none"}}, "name an agent"),
        ({"manifest": "- a\n- b\n"}, "must be a mapping"),
        ({"agent": Agent("")}, "harness"),
        ({"agent": AGENT, "manifest": "harness: x\n"}, "not both"),
        ({"manifest": "harness: x\n", "template": "t"}, "put template in it"),
        ({"manifest": "harness: x\n", "egress": "none"}, "put egress in it"),
        ({"agent": AGENT, "template": "t", "image": "i"}, "not both"),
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
        (
            {"agent": Agent("opencode", env={"A": "1"}), "env_vars": {"A": "2"}},
            "both",
        ),
        ({"agent": AGENT, "image": "t", "environment": "coding"}, "not both"),
        ({"agent": AGENT, "egress": "sometimes"}, "egress must be"),
        ({"agent": AGENT, "egress": "none", "allow_internet_access": True}, "not both"),
        ({"agent": AGENT, "workspace_id": " "}, "workspace_id"),
    ],
)
def test_a_bad_agent_create_fails_before_any_request(rsps, options, match):
    with pytest.raises(SandboxError, match=match):
        Sandbox.create(**options, **CONN)
    assert not rsps.calls


def test_an_agent_create_refuses_what_the_api_cannot_do(rsps):
    with pytest.raises(UnsupportedError, match="name"):
        Sandbox.create(agent=AGENT, name="x", **CONN)
    with pytest.raises(UnsupportedError, match="bound to `hosts`"):
        Sandbox.create(agent=AGENT, secrets={"K": Secret("v", hosts=["a.com"])}, **CONN)
    with pytest.raises(UnsupportedError, match="registry image"):
        Sandbox.create(agent=AGENT, image=Image.from_registry("r/i:1"), **CONN)
    for options in (
        {"restore_from_snapshot_id": "s-1"},
        {"mounts": [{"path": "/workspace/d"}]},
    ):
        with pytest.raises(UnsupportedError, match="with an agent"):
            Sandbox.create(agent=AGENT, **options, **CONN)
    assert not rsps.calls


def test_create_without_an_agent_is_still_a_bare_sandbox(rsps):
    rsps.add(responses.POST, SANDBOXES, json={"sandbox": SANDBOX}, status=201)
    sbx = Sandbox.create(egress="none", **CONN)
    assert (sbx.kind, sbx.sandbox_id) == ("sandbox", "sb-1")
    assert manifest_sent(rsps)["allow_internet_access"] is False
    assert "agent" not in manifest_sent(rsps)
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
    rsps.add(responses.POST, SANDBOXES, json={"sandbox": SANDBOX}, status=201)
    Sandbox.create(agent=AGENT, api_url=API)
    assert rsps.calls[0].request.headers["Authorization"] == "Bearer from-env"
    monkeypatch.delenv("DIGITALOCEAN_TOKEN")
    with pytest.raises(AuthenticationError, match="DIGITALOCEAN_ACCESS_TOKEN"):
        Sandbox.create(agent=AGENT)


# -- the sandbox API on an agent sandbox -----------------------------------


def test_exec_is_the_sandbox_exec(box, rsps):
    rsps.add(
        responses.POST,
        BOX + "/exec",
        content_type="application/json",
        body=json.dumps({"result": {"stdout": b64("hi\n")}})
        + "\n"
        + json.dumps({"result": {"exit": {"exit_code": 0, "status": "exited"}}})
        + "\n",
    )
    result = box.exec(
        "echo hi",
        cwd="/workspace",
        env={"A": "1"},
        stdin="in",
        timeout="1m",
        check=True,
    )
    assert (result.stdout, result.exit_code, result.ok) == ("hi\n", 0, True)
    assert isinstance(result, ExecResult)
    assert [c.request.url for c in rsps.calls] == [BOX + "/exec"]
    body = manifest_sent(rsps)
    assert body["argv"] == ["bash", "-lc", "echo hi"]
    assert body["workdir"] == "/workspace" and body["env_vars"] == {"A": "1"}
    assert str(body["timeout_seconds"]) == "60"


def test_the_sandbox_members_are_the_bare_sandboxes_and_make_no_request(box, rsps):
    inner = box._sandbox
    assert box.exec is not None and box.exec._sandbox_id == "sb-1"
    assert box.files._sandbox_id == "sb-1"
    assert box.commands is inner.commands and box.processes is inner.commands
    assert box.template == "coding-opencode"
    assert not rsps.calls


def test_get_info_pause_resume_and_snapshots_use_the_sandbox_routes(box, rsps):
    rsps.add(responses.GET, BOX, json={"sandbox": SANDBOX})
    rsps.add(
        responses.POST,
        BOX + "/pause",
        json={"sandbox": {**SANDBOX, "state": "SANDBOX_STATE_PAUSED"}},
    )
    rsps.add(responses.POST, BOX + "/resume", json={"sandbox": SANDBOX})
    rsps.add(
        responses.POST,
        BOX + "/snapshots",
        json={
            "snapshot": {"snapshot_id": "snap-1", "state": "SNAPSHOT_STATE_CREATING"}
        },
        status=202,
    )
    assert box.is_running() is True  # reads the sandbox again
    assert box.get_info().sandbox_id == "sb-1"
    assert (
        box.pause().state == "SANDBOX_STATE_PAUSED"
        and box.status == "SANDBOX_STATE_PAUSED"
    )
    box.resume()
    assert box.create_snapshot(name="s").snapshot_id == "snap-1"
    assert [(c.request.method, c.request.url) for c in rsps.calls] == [
        ("GET", BOX),
        ("GET", BOX),
        ("POST", BOX + "/pause"),
        ("POST", BOX + "/resume"),
        ("POST", BOX + "/snapshots"),
    ]


def test_fork_gives_agent_sandboxes(box, rsps):
    rsps.add(
        responses.POST,
        BOX + "/fork",
        json={
            "forks": [
                {"sandbox": {"sandbox_id": "sb-2", "snapshot_id": "snap-1"}},
                {"error": {"id": "x", "message": "no"}},
            ]
        },
        status=201,
    )
    results = box.fork(2)
    assert isinstance(results[0].sandbox, AgentSandbox)
    assert (results[0].sandbox.kind, results[0].sandbox.session_id) == (
        "session",
        "sb-2",
    )
    assert results[1].error.message == "no"
    results[0].sandbox.close()


def test_the_ids_are_one(box):
    assert box.session_id == box.sandbox_id == "sb-1"
    assert "sb-1" in repr(box) and "sb-1" in repr(box.agent)


# -- the agent calls --------------------------------------------------------


def test_send_posts_a_run_and_returns_its_id(box, rsps):
    rsps.add(responses.POST, AGENT_API + "/runs", json={"run_id": "r1"})
    assert box.agent.send("go") == "r1"
    assert manifest_sent(rsps) == {"text": "go"}
    assert "Idempotency-Key" not in rsps.calls[0].request.headers
    with pytest.raises(SandboxError, match="text"):
        box.agent.send(" ")
    rsps.replace(responses.POST, AGENT_API + "/runs", json={})
    assert box.agent.send("go") is None


def test_cancel_posts_the_run_id_when_given(box, rsps):
    rsps.add(responses.POST, AGENT_API + "/cancel", json={"outcome": "no_turn"})
    assert box.agent.cancel() == {"outcome": "no_turn"}
    assert manifest_sent(rsps) == {}
    box.agent.cancel("r1")
    assert manifest_sent(rsps, 1) == {"run_id": "r1"}


def test_approve_reject_and_defer_by_id(box, rsps):
    rsps.add(responses.POST, AGENT_API + "/approvals/a", status=204)
    rsps.add(responses.POST, AGENT_API + "/approvals/b", status=204)
    rsps.add(responses.POST, AGENT_API + "/approvals/c", status=204)
    box.agent.approve("a")
    box.agent.reject("b", "no")
    box.agent.defer("c")
    source = "RESOLUTION_SOURCE_OUT_OF_BAND"
    assert [manifest_sent(rsps, i) for i in range(3)] == [
        {"outcome": "HITL_OUTCOME_APPROVE", "source": source},
        {"outcome": "HITL_OUTCOME_REJECT", "source": source, "reason": "no"},
        {"outcome": "HITL_OUTCOME_DEFER", "source": source},
    ]
    with pytest.raises(SandboxError, match="outcome"):
        box.agent.resolve_approval("d", "maybe")
    with pytest.raises(SandboxError, match="request_id"):
        box.agent.approve(" ")
    rsps.add(
        responses.POST, AGENT_API + "/approvals/gone", json={"message": "x"}, status=404
    )
    with pytest.raises(NotFoundError):
        box.agent.approve("gone")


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
    ev("run.completed", {"total_tokens_in": 3}, event_id="e4"),
]


def test_run_streams_text_and_answers_approvals(box, rsps):
    add_feed(rsps, *TURN)
    rsps.add(responses.POST, AGENT_API + "/runs", json={"run_id": "r1"})
    rsps.add(responses.POST, AGENT_API + "/approvals/h1", status=204)
    seen, text = [], []

    def handler(request):
        seen.append((request.id, request.tool))
        request.reject("not now")

    result = box.agent.run("hi", on_text=text.append, on_approval=handler)
    assert result.final_output == "Hello" and result.ok
    assert result.run_id == "r1" and result.usage["tokens_in"] == 3
    assert text == ["Hel", "lo"]
    assert seen == [("h1", "bash")]
    methods = [(c.request.method, c.request.url.split("?")[0]) for c in rsps.calls]
    assert methods == [  # the feed is opened before the prompt is sent
        ("GET", AGENT_API + "/events"),
        ("POST", AGENT_API + "/runs"),
        ("POST", AGENT_API + "/approvals/h1"),
    ]
    assert manifest_sent(rsps, 2)["outcome"] == "HITL_OUTCOME_REJECT"
    assert manifest_sent(rsps, 2)["reason"] == "not now"


def test_a_request_nobody_answers_stays_pending(box, rsps):
    add_feed(rsps, *TURN)
    rsps.add(responses.POST, AGENT_API + "/runs", json={"run_id": "r1"})
    box.agent.run("hi")
    box.agent.run("hi", on_approval=lambda request: None)
    assert not [c for c in rsps.calls if "approvals" in c.request.url]


def test_on_approval_sets_a_default_handler_and_chains(box, rsps):
    add_feed(rsps, *TURN)
    rsps.add(responses.POST, AGENT_API + "/runs", json={"run_id": "r1"})
    rsps.add(responses.POST, AGENT_API + "/approvals/h1", status=204)
    assert box.agent.on_approval(lambda request: request.approve()) is box.agent
    box.agent.run("hi")
    assert manifest_sent(rsps, 2)["outcome"] == "HITL_OUTCOME_APPROVE"


def test_a_failed_run_is_reported(box, rsps):
    add_feed(rsps, ev("run.failed", {"code": "boom", "message": "bad"}, event_id="f1"))
    rsps.add(responses.POST, AGENT_API + "/runs", json={"run_id": "r1"})
    result = box.agent.run("hi")
    assert (result.status, result.ok, result.error["message"]) == (
        "failed",
        False,
        "bad",
    )


def test_approval_request_reads_the_tool_and_command_from_the_payload(box, rsps):
    add_feed(
        rsps,
        ev(
            "run.human_input_requested",
            {
                "hitl_id": "h2",
                "payload": {
                    "permission": "bash",
                    "metadata": {"command": "mkdir /workspace/x"},
                },
            },
            event_id="p1",
        ),
        ev("run.completed", event_id="p2"),
    )
    rsps.add(responses.POST, AGENT_API + "/runs", json={"run_id": "r1"})
    rsps.add(responses.POST, AGENT_API + "/approvals/h2", status=204)
    seen = []
    box.agent.run(
        "hi", on_approval=lambda r: seen.append((r.id, r.tool, r.command)) or r.defer()
    )
    assert seen == [("h2", "bash", "mkdir /workspace/x")]


def test_events_yield_each_event_once_and_send_the_resume_options(box, rsps):
    add_feed(rsps, *TURN)
    stream = box.agent.events(replay_from="e0", last_event_id="e1", device_id="d")
    ids = [e["event_id"] for e in stream]
    assert ids.count("e3") == 1 and stream.last_event_id == "e4"
    request = rsps.calls[0].request
    assert request.headers["Last-Event-ID"] == "e1"
    assert request.headers["Accept"] == "text/event-stream"
    assert "replay_from=e0" in request.url and "device_id=d" in request.url
    assert "replay_only=true" not in request.url
    stream.close()


def test_history_replays_the_transcript_and_pages_forward(box, rsps):
    add_feed(rsps, *[ev("run.log", {"i": i}, event_id="h%d" % i) for i in range(4)])
    page = box.agent.history()
    assert "replay_only=true" in rsps.calls[0].request.url
    assert [e["event_id"] for e in page.events] == ["h0", "h1", "h2", "h3"]
    assert page.next_after == "h3"
    page = box.agent.history(after="h0", limit=2)
    assert "replay_from=h0" in rsps.calls[1].request.url
    assert (len(page.events), page.has_more, page.next_after) == (2, True, "h1")
    with pytest.raises(UnsupportedError, match="forward"):
        box.agent.history(before="h2")
    with pytest.raises(SandboxError, match="limit"):
        box.agent.history(limit=0)


def test_the_feed_of_a_sandbox_without_an_agent_is_a_404(box, rsps):
    rsps.add(
        responses.GET,
        AGENT_API + "/events",
        json={"id": "not_found", "message": "session not found"},
        status=404,
    )
    with pytest.raises(NotFoundError, match="session not found"):
        box.agent.events()


def test_agent_pause_resume_and_destroy_are_the_sandboxes(box, rsps):
    rsps.add(responses.POST, BOX + "/pause", json={"sandbox": SANDBOX})
    rsps.add(responses.POST, BOX + "/resume", json={"sandbox": SANDBOX})
    rsps.add(responses.DELETE, BOX, status=204)
    box.agent.pause()
    box.agent.resume()
    assert box.agent.destroy() is True
    assert [c.request.url for c in rsps.calls] == [BOX + "/pause", BOX + "/resume", BOX]


def test_other_agent_calls_are_the_hosted_agents_session_api(box, rsps):
    rsps.add(responses.GET, SESSIONS + "/sb-1", json={"session": SESSION})
    rsps.add(
        responses.POST,
        SESSIONS + "/sb-1/checkpoints",
        json={"checkpoint": {"checkpoint_id": "cp-1"}},
    )
    assert box.agent.refresh().status == "SESSION_STATUS_READY"
    assert box.agent().refresh.__name__ == "refresh"
    assert box.agent.checkpoint(label="x").checkpoint.checkpoint_id == "cp-1"
    assert "sb-1" in box.agent.port_forward(8080)
    assert box.agent.session_id == "sb-1"


def test_errors_are_sandbox_errors_by_status(box, rsps):
    rsps.add(responses.GET, SESSIONS + "/sb-1", json={"message": "gone"}, status=404)
    rsps.add(responses.POST, AGENT_API + "/runs", json={"message": "busy"}, status=409)
    with pytest.raises(NotFoundError) as gone:
        box.agent.refresh()
    assert gone.value.status == 404
    with pytest.raises(StateError):
        box.agent.send("x")
    with pytest.raises(ConflictError):
        box.agent.send("x")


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
        Sandbox.get_session("sb-1", token="t", api_url="https://127.0.0.1:1")
    assert type(err.value).__module__.startswith("pydo.sandbox")


def test_what_an_agent_cannot_do_is_unsupported(box, rsps):
    with pytest.raises(UnsupportedError, match="detach"):
        box.agent.detach()
    with pytest.raises(UnsupportedError, match="after create"):
        box.agent("codex", model="x")
    with pytest.raises(UnsupportedError, match="purge_history"):
        box.delete(purge_history=True)
    assert not rsps.calls


# -- kill and delete ------------------------------------------------------


def test_kill_deletes_the_sandbox_and_nothing_else(box, rsps):
    rsps.add(responses.DELETE, BOX, status=204)
    assert box.kill() is True
    assert [(c.request.method, c.request.url) for c in rsps.calls] == [("DELETE", BOX)]


def test_kill_is_false_when_the_sandbox_is_gone(box, rsps):
    rsps.add(responses.DELETE, BOX, json={"message": "gone"}, status=404)
    assert box.delete() is False


def test_kill_raises_other_failures(box, rsps):
    rsps.add(responses.DELETE, BOX, json={"message": "no"}, status=403)
    with pytest.raises(SandboxError) as err:
        box.kill()
    assert err.value.status == 403


def test_leaving_the_with_block_kills_the_sandbox(rsps):
    rsps.add(responses.POST, SANDBOXES, json={"sandbox": SANDBOX}, status=201)
    rsps.add(responses.DELETE, BOX, status=204)
    with Sandbox.create(agent=AGENT, **CONN):
        pass
    assert [c.request.method for c in rsps.calls] == ["POST", "DELETE"]


# -- get, list and kind ---------------------------------------------------


def test_get_by_kind(rsps):
    rsps.add(responses.GET, BOX, json={"sandbox": SANDBOX})
    assert Sandbox.get("sb-1", **CONN).kind == "sandbox"
    for found in (
        Sandbox.get("sb-1", kind="session", **CONN),
        Sandbox.get_session("sb-1", **CONN),
    ):
        assert (found.kind, found.session_id, found.sandbox_id) == (
            "session",
            "sb-1",
            "sb-1",
        )
        assert found.status == "SANDBOX_STATE_RUNNING"
    assert [c.request.url for c in rsps.calls] == [BOX] * 3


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
            "sessions": [
                SESSION,
                {
                    **SESSION,
                    "session_id": "ses-2",
                    "sandbox_id": "sb-2",
                    "status": "SESSION_STATUS_PAUSED",
                },
            ],
            "next_page_token": "p2",
        },
    )
    rsps.add(
        responses.GET,
        SESSIONS,
        json={"sessions": [{**SESSION, "session_id": "sb-3", "sandbox_id": "sb-3"}]},
    )
    boxes = list(
        Sandbox.list(kind="session", status="SESSION_STATUS_READY", search="x", **CONN)
    )
    assert [b.sandbox_id for b in boxes] == ["sb-1", "sb-2", "sb-3"]
    assert [b.status for b in boxes] == [
        "SANDBOX_STATE_RUNNING",
        "SANDBOX_STATE_PAUSED",
        "SANDBOX_STATE_RUNNING",
    ]
    assert all(isinstance(b, AgentSandbox) for b in boxes)
    assert "status=SESSION_STATUS_READY" in rsps.calls[0].request.url
    assert "name=x" in rsps.calls[0].request.url
    assert "page_token=p2" in rsps.calls[1].request.url


def test_list_keeps_each_kind_to_its_own_options(rsps):
    with pytest.raises(SandboxError, match="not sessions"):
        Sandbox.list(kind="session", limit=3, **CONN)
    with pytest.raises(SandboxError, match="need kind"):
        Sandbox.list(status="x", **CONN)
    rsps.add(responses.GET, SANDBOXES, json={"sandboxes": [SANDBOX]})
    assert [s.kind for s in Sandbox.list(**CONN)] == ["sandbox"]


# -- a bare sandbox has no agent -----------------------------------------


def test_a_bare_sandbox_has_an_agent_that_raises_on_any_use(rsps):
    rsps.add(responses.POST, SANDBOXES, json={"sandbox": SANDBOX}, status=201)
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
    rsps.add(responses.POST, BOX + "/pause", json={"sandbox": SANDBOX})
    rsps.add(responses.POST, TRIGGERS, json=CREATED, status=201)
    box.trigger("docs-sync", "Sync the docs", cron="0 * * * *", pause=True)
    assert [c.request.url for c in rsps.calls] == [BOX + "/pause", TRIGGERS]
    body = manifest_sent(rsps, 1)
    assert body["session_mode"] == "reuse" and body["bound_session_id"] == "sb-1"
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
    assert manifest_sent(rsps, 2)["bound_session_id"] == "sb-1"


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
    rsps.add(responses.POST, SANDBOXES, json={"sandbox": SANDBOX}, status=201)
    rsps.add(responses.GET, BOX, json={"sandbox": SANDBOX})
    rsps.add(responses.GET, SESSIONS, json={"sessions": [SESSION]})
    rsps.add(responses.POST, TRIGGERS, json=CREATED, status=201)
    client = SandboxClient(**CONN)
    assert client.Sandbox.create(agent=AGENT).kind == "session"
    assert client.Sandbox.get("sb-1", kind="session").kind == "session"
    assert client.Sandbox.get_session("sb-1").kind == "session"
    assert [b.kind for b in client.Sandbox.list(kind="session")] == ["session"]
    client.Sandbox.trigger("t", "p", agent=AGENT, cron="* * * * *")
    assert all(
        c.request.headers["Authorization"] == "Bearer test-token" for c in rsps.calls
    )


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
        TRIGGERS + "/by-session/sb-1",
        json={"trigger": {"trigger_id": "t-9"}},
    )
    assert Trigger.for_sandbox(box).id == "t-9"
    rsps.replace(
        responses.GET,
        TRIGGERS + "/by-session/sb-1",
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
