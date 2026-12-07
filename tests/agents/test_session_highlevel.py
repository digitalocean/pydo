# pylint: disable=line-too-long,missing-class-docstring,missing-function-docstring,protected-access
# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Unit tests for the high-level agent interface (:mod:`pydo.agents.session`)."""
from __future__ import annotations

from typing import Any, List

import pytest

from pydo.agents import (
    AgentEvent,
    AgentEventType,
    AgentSession,
    RunResult,
    SessionConfigUpdateError,
)
from pydo.agents.custom_models import HITLOutcome
from pydo.agents.custom_sessions import _unwrap_harness_sse_chunk
from pydo.aio.agents import AsyncAgentSession


# ---------------------------------------------------------------------------
# Sync fakes
# ---------------------------------------------------------------------------


class _FakeRawStream:
    def __init__(self, events: List[dict]):
        self._events = events
        self.closed = False

    def __iter__(self):
        return iter(self._events)

    def close(self):
        self.closed = True


class _FakeSessions:
    """Stands in for SessionsOperations, recording call order."""

    def __init__(self, events: List[dict]):
        self._events = events
        self.calls: List[Any] = []
        self.resolved: List[Any] = []
        self.destroyed = False

    def create_from_manifest(self, manifest, **kwargs):
        self.calls.append(("create", manifest, kwargs))
        return {"session": {"session_id": "s1", "status": "SESSION_STATUS_READY"}}

    def stream(self, session_id, **kwargs):
        self.calls.append(("stream", session_id))
        return _FakeRawStream(self._events)

    def send_input(self, session_id, *, text):
        self.calls.append(("send_input", session_id, text))
        return {"run_id": "r1"}

    def resolve_hitl(
        self, session_id, request_id, *, outcome, reason=None, source=None
    ):
        self.calls.append(("resolve_hitl", session_id, request_id, outcome))
        self.resolved.append((request_id, outcome))

    def get(self, session_id):
        return {"session": {"session_id": session_id, "status": "SESSION_STATUS_READY"}}

    def destroy(self, session_id):
        self.calls.append(("destroy", session_id))
        self.destroyed = True


# ---------------------------------------------------------------------------
# AgentEvent normalization
# ---------------------------------------------------------------------------


def test_agent_event_normalizes_token():
    ev = AgentEvent({"type": "run.token_delta", "data": {"text": "hi"}, "run_id": "r1"})
    assert ev.type == AgentEventType.TOKEN
    assert ev.text == "hi"
    assert ev.run_id == "r1"


def test_agent_event_normalizes_completed_and_failed():
    done = AgentEvent({"type": "run.completed", "data": {"total_tokens_out": 7}})
    assert done.type == AgentEventType.COMPLETED
    assert done.usage["tokens_out"] == 7

    failed = AgentEvent({"type": "run.failed", "data": {"code": 3, "message": "boom"}})
    assert failed.type == AgentEventType.FAILED
    assert failed.error == {"code": 3, "message": "boom"}


def test_agent_event_unknown_type_is_other():
    assert AgentEvent({"type": "session.updated"}).type == AgentEventType.OTHER


def test_agent_event_raw_has_no_tenant_id():
    event = _unwrap_harness_sse_chunk(
        {
            "event_id": "e1",
            "tenant_id": "10212320",
            "run_id": "r1",
            "type": "run.token_delta",
            "data": {"text": "hi"},
        }
    )
    ev = AgentEvent(event)

    assert "tenant_id" not in ev.raw
    assert "team_id" not in ev.raw
    assert ev.type == AgentEventType.TOKEN
    assert ev.text == "hi"


def test_agent_session_warnings_property():
    warn_msg = 'permissions.rules (tool bash, match.command "*"): inexpressible'
    sessions = _FakeSessions([])
    agent = AgentSession(
        sessions,
        "s1",
        raw={
            "session": {
                "session_id": "s1",
                "status": "SESSION_STATUS_READY",
                "warnings": [warn_msg],
            }
        },
    )
    assert agent.warnings == [warn_msg]
    assert (
        AgentSession(sessions, "s2", raw={"session": {"session_id": "s2"}}).warnings
        == []
    )


# ---------------------------------------------------------------------------
# run / run_streamed
# ---------------------------------------------------------------------------


def test_run_collects_final_output_usage_and_order():
    events = [
        {"type": "run.started", "data": {}},
        {"type": "run.token_delta", "data": {"text": "Hello "}},
        {"type": "run.token_delta", "data": {"text": "world"}},
        {
            "type": "run.completed",
            "data": {
                "total_tokens_in": 3,
                "total_tokens_out": 5,
                "run_cost_micros": 1234,
            },
        },
    ]
    sessions = _FakeSessions(events)
    result = AgentSession(sessions, "s1").run("hi")

    assert isinstance(result, RunResult)
    assert result.final_output == "Hello world"
    assert result.status == "completed" and result.ok
    assert result.usage["tokens_out"] == 5
    assert result.run_id == "r1"
    # stream is opened BEFORE input is sent (so no early events are missed)
    kinds = [c[0] for c in sessions.calls]
    assert kinds.index("stream") < kinds.index("send_input")


def test_run_streamed_yields_typed_events():
    events = [
        {"type": "run.token_delta", "data": {"text": "hi"}},
        {"type": "run.completed", "data": {}},
    ]
    stream = AgentSession(_FakeSessions(events), "s1").run_streamed("x")
    seen = [e.type for e in stream]
    assert seen == [AgentEventType.TOKEN, AgentEventType.COMPLETED]
    assert stream.final_output == "hi"
    assert stream.status == "completed"


def test_run_failed_sets_status_and_error():
    events = [
        {"type": "run.token_delta", "data": {"text": "partial"}},
        {"type": "run.failed", "data": {"code": 3, "message": "boom"}},
    ]
    result = AgentSession(_FakeSessions(events), "s1").run("x")
    assert result.status == "failed" and not result.ok
    assert result.error["message"] == "boom"


# ---------------------------------------------------------------------------
# HITL policy
# ---------------------------------------------------------------------------


def test_run_auto_approves_hitl_by_default():
    events = [
        {"type": "run.human_input_requested", "data": {"hitl_id": "req-1"}},
        {"type": "run.token_delta", "data": {"text": "done"}},
        {"type": "run.completed", "data": {}},
    ]
    sessions = _FakeSessions(events)
    result = AgentSession(sessions, "s1").run("do it")
    assert ("req-1", HITLOutcome.APPROVE) in sessions.resolved
    assert result.final_output == "done"


def test_hitl_callable_policy_receives_event():
    events = [
        {"type": "run.human_input_requested", "data": {"hitl_id": "req-9"}},
        {"type": "run.completed", "data": {}},
    ]
    sessions = _FakeSessions(events)
    seen = []

    def policy(event):
        seen.append(event.request_id)
        return "reject"

    AgentSession(sessions, "s1").run("x", hitl=policy)
    assert seen == ["req-9"]
    assert ("req-9", HITLOutcome.REJECT) in sessions.resolved


def test_hitl_none_leaves_prompt_unresolved():
    events = [
        {"type": "run.human_input_requested", "data": {"hitl_id": "req-9"}},
        {"type": "run.completed", "data": {}},
    ]
    sessions = _FakeSessions(events)
    AgentSession(sessions, "s1").run("x", hitl=None)
    assert sessions.resolved == []


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------


def test_context_manager_destroys():
    sessions = _FakeSessions([])
    with AgentSession(sessions, "s1") as agent:
        assert agent.session_id == "s1"
    assert sessions.destroyed


def test_run_stream_closes_underlying_stream():
    events = [{"type": "run.completed", "data": {}}]
    sessions = _FakeSessions(events)
    stream = AgentSession(sessions, "s1").run_streamed("x")
    raw = stream._raw
    list(stream)
    assert raw.closed


# ---------------------------------------------------------------------------
# Async parity
# ---------------------------------------------------------------------------


class _FakeAsyncRawStream:
    def __init__(self, events: List[dict]):
        self._events = events
        self.closed = False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for ev in self._events:
            yield ev

    async def close(self):
        self.closed = True


class _FakeAsyncSessions:
    def __init__(self, events: List[dict]):
        self._events = events
        self.calls: List[Any] = []
        self.resolved: List[Any] = []
        self.destroyed = False

    async def stream(self, session_id, **kwargs):
        self.calls.append(("stream", session_id))
        return _FakeAsyncRawStream(self._events)

    async def send_input(self, session_id, *, text):
        self.calls.append(("send_input", session_id, text))
        return {"run_id": "r1"}

    async def resolve_hitl(
        self, session_id, request_id, *, outcome, reason=None, source=None
    ):
        self.resolved.append((request_id, outcome))

    async def get(self, session_id):
        return {
            "session": {
                "session_id": session_id,
                "status": "SESSION_STATUS_READY",
                "agent_kind": "AGENT_KIND_CLAUDE_CODE",
            }
        }

    async def destroy(self, session_id):
        self.destroyed = True


@pytest.mark.asyncio
async def test_async_run_collects_output_and_order():
    events = [
        {"type": "run.token_delta", "data": {"text": "Hi "}},
        {"type": "run.token_delta", "data": {"text": "there"}},
        {"type": "run.completed", "data": {"total_tokens_out": 2}},
    ]
    sessions = _FakeAsyncSessions(events)
    result = await AsyncAgentSession(sessions, "s1").run("x")
    assert result.final_output == "Hi there"
    assert result.status == "completed"
    assert result.usage["tokens_out"] == 2
    kinds = [c[0] for c in sessions.calls]
    assert kinds.index("stream") < kinds.index("send_input")


@pytest.mark.asyncio
async def test_async_auto_approves_hitl():
    events = [
        {"type": "run.human_input_requested", "data": {"hitl_id": "req-1"}},
        {"type": "run.completed", "data": {}},
    ]
    sessions = _FakeAsyncSessions(events)
    await AsyncAgentSession(sessions, "s1").run("x")
    assert ("req-1", HITLOutcome.APPROVE) in sessions.resolved


@pytest.mark.asyncio
async def test_async_context_manager_destroys():
    sessions = _FakeAsyncSessions([])
    async with AsyncAgentSession(sessions, "s1") as agent:
        assert agent.session_id == "s1"
    assert sessions.destroyed


class _UpdatingSessions:
    """get() walks through a scripted list of session payloads."""

    def __init__(self, payloads):
        self._payloads = list(payloads)
        self.patched = None

    def get(self, session_id):
        payload = (
            self._payloads.pop(0) if len(self._payloads) > 1 else self._payloads[0]
        )
        return {"session": {"session_id": session_id, **payload}}

    def update_config(self, session_id, *, manifest_yaml):
        self.patched = (session_id, manifest_yaml)
        return {"outcome": "ACCEPTED"}

    def update(self, session_id, *, resume_on_topoff=None, name=None, keep_warm=None):
        self.patched = (session_id, resume_on_topoff, name, keep_warm)
        return {"session": {"session_id": session_id, "name": name}}


def test_agent_session_update_caches_the_renamed_session():
    sessions = _UpdatingSessions([{"name": "old"}])
    agent = AgentSession(
        sessions, "s1", raw={"session": {"session_id": "s1", "name": "old"}}
    )

    agent.update(name="renamed")

    assert sessions.patched == ("s1", None, "renamed", None)
    assert agent.info["name"] == "renamed"


def test_agent_session_update_keeps_the_cache_without_a_session():
    sessions = _UpdatingSessions([{}])
    raw = {"session": {"session_id": "s1", "name": "old"}}
    agent = AgentSession(sessions, "s1", raw=raw)

    agent._cache({"outcome": "UNCHANGED"})

    assert agent.info["name"] == "old"


def test_agent_session_update_config_delegates():
    sessions = _UpdatingSessions([{}])
    assert AgentSession(sessions, "s1").update_config("tools: []\n") == {
        "outcome": "ACCEPTED"
    }
    assert sessions.patched == ("s1", "tools: []\n")


def test_wait_until_updated_returns_final_update():
    sessions = _UpdatingSessions(
        [
            {"status": "SESSION_STATUS_UPDATING"},
            {
                "status": "SESSION_STATUS_READY",
                "update": {"state": "APPLIED", "update_id": "u1"},
            },
        ]
    )
    update = AgentSession(sessions, "s1").wait_until_updated(poll_interval=0)
    assert update["state"] == "APPLIED"


def test_wait_until_updated_raises_on_failed_with_revert_info():
    sessions = _UpdatingSessions(
        [
            {
                "status": "SESSION_STATUS_READY",
                "update": {"state": "FAILED", "reverted": True, "detail": "boom"},
            }
        ]
    )
    with pytest.raises(SessionConfigUpdateError) as exc:
        AgentSession(sessions, "s1").wait_until_updated(poll_interval=0)
    assert exc.value.reverted is True
    assert exc.value.detail == "boom"
    assert "boom" in str(exc.value)


def test_wait_until_updated_times_out():
    sessions = _UpdatingSessions([{"status": "SESSION_STATUS_UPDATING"}])
    with pytest.raises(TimeoutError):
        AgentSession(sessions, "s1").wait_until_updated(timeout=0, poll_interval=0)


@pytest.mark.asyncio
async def test_async_wait_until_updated():
    class _S:
        def __init__(self):
            self.n = 0

        async def get(self, session_id):
            self.n += 1
            if self.n < 2:
                return {
                    "session": {
                        "session_id": session_id,
                        "status": "SESSION_STATUS_UPDATING",
                    }
                }
            return {
                "session": {
                    "session_id": session_id,
                    "status": "SESSION_STATUS_READY",
                    "update": {"state": "FAILED", "reverted": True, "detail": "x"},
                }
            }

    with pytest.raises(SessionConfigUpdateError) as exc:
        await AsyncAgentSession(_S(), "s1").wait_until_updated(poll_interval=0)
    assert exc.value.reverted is True


@pytest.mark.asyncio
async def test_async_agent_session_update_caches_the_renamed_session():
    class _S:
        async def update(
            self, session_id, *, resume_on_topoff=None, name=None, keep_warm=None
        ):
            return {"session": {"session_id": session_id, "name": name}}

    agent = AsyncAgentSession(
        _S(), "s1", raw={"session": {"session_id": "s1", "name": "old"}}
    )

    await agent.update(name="renamed")

    assert agent.info["name"] == "renamed"
