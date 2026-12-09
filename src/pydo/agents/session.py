# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""High-level, self-contained agent interface over the Hosted Agents session API.

The low-level :class:`~pydo.agents.custom_sessions.SessionsOperations` mirrors the
REST endpoints one-to-one, which means consuming a run requires hand-wiring the
SSE feed: spawn a reader, dispatch on raw ``run.*`` event strings, accumulate
token deltas, resolve HITL prompts, and coordinate completion.

This module wraps that into an ergonomic surface inspired by
``openai-agents-python``::

    with client.agents.start(manifest) as agent:        # create + auto-destroy
        result = agent.run("Summarize the repo")        # blocking
        print(result.final_output)

        for event in agent.run_streamed("Now add tests"):  # streamed, typed
            if event.type == AgentEventType.TOKEN:
                print(event.text, end="")

No threads, no raw event-string matching, no manual teardown.
"""
from __future__ import annotations

import queue
import threading
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Union

from .custom_models import (
    HITLOutcome,
    ResolutionSource,
    SessionConfigUpdateState,
    SessionStatus,
)
from .custom_openai_sandbox import (
    is_openai_codex_session,
    normalize_openai_session_event_type,
    openai_event_usage,
    resolve_openai_api_key,
    send_openai_session_input,
    stream_openai_session_events,
)
from .custom_sessions import SessionConfigUpdateError, session_create_warnings

# Normalized event type -> raw SPI ``type`` it maps from.
_RAW_TO_TYPE = {
    "run.started": "run_started",
    "run.token_delta": "token",
    "run.tool_call_started": "tool_call",
    "run.tool_call_completed": "tool_result",
    "run.human_input_requested": "hitl_requested",
    "run.human_input_received": "hitl_resolved",
    "run.completed": "completed",
    "run.failed": "failed",
}

_HITL_OUTCOMES = {
    "approve": HITLOutcome.APPROVE,
    "reject": HITLOutcome.REJECT,
    "defer": HITLOutcome.DEFER,
}

# A HITL policy is either a fixed decision ("approve"/"reject"/"defer"), an
# explicit HITLOutcome constant, a callable mapping an event -> decision, or
# None to leave prompts unresolved for the caller to handle.
HITLPolicy = Union[str, Callable[["AgentEvent"], Optional[str]], None]


class AgentEventType:
    """Normalized, friendly event kinds yielded by a run stream."""

    RUN_STARTED = "run_started"
    TOKEN = "token"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    HITL_REQUESTED = "hitl_requested"
    HITL_RESOLVED = "hitl_resolved"
    COMPLETED = "completed"
    FAILED = "failed"
    OTHER = "other"


class AgentEvent:
    """A normalized view over a raw harness SSE event.

    Exposes a stable :attr:`type` (see :class:`AgentEventType`) plus typed
    accessors, while keeping the underlying event available as :attr:`raw`.
    """

    def __init__(self, raw: Any):
        self.raw = raw
        get = getattr(raw, "get", None)
        self.raw_type: Optional[str] = get("type") if get else None
        self.type = _RAW_TO_TYPE.get(self.raw_type or "", AgentEventType.OTHER)
        data = get("data") if get else None
        self.data = data if data is not None else {}
        self.run_id: str = (get("run_id") if get else None) or ""

    def _d(self, key: str, default: Any = None) -> Any:
        get = getattr(self.data, "get", None)
        return get(key, default) if get else default

    @property
    def text(self) -> str:
        """Token text for ``TOKEN`` events ("" otherwise)."""
        return self._d("text", "") or ""

    @property
    def tool_name(self) -> Optional[str]:
        """Tool name for ``TOOL_CALL`` events."""
        return self._d("name")

    @property
    def request_id(self) -> Optional[str]:
        """HITL request id for ``HITL_REQUESTED`` / ``HITL_RESOLVED`` events."""
        return self._d("hitl_id") or self._d("request_id")

    @property
    def usage(self) -> Dict[str, Any]:
        """Token/cost totals for ``COMPLETED`` events."""
        return {
            "tokens_in": self._d("total_tokens_in"),
            "tokens_out": self._d("total_tokens_out"),
            "cost_micros": self._d("run_cost_micros"),
        }

    @property
    def error(self) -> Optional[Dict[str, Any]]:
        """Failure ``{code, message}`` for ``FAILED`` events."""
        if self.type != AgentEventType.FAILED:
            return None
        return {"code": self._d("code"), "message": self._d("message")}

    def __repr__(self) -> str:
        return f"AgentEvent(type={self.type!r}, run_id={self.run_id!r})"


class RunResult:
    """The outcome of a single run: assembled output, usage, and raw events."""

    def __init__(
        self,
        *,
        run_id: Optional[str],
        final_output: str,
        events: List[AgentEvent],
        usage: Dict[str, Any],
        status: str,
        error: Optional[Dict[str, Any]] = None,
    ):
        self.run_id = run_id
        self.final_output = final_output
        self.events = events
        self.usage = usage
        self.status = status  # "completed" | "failed" | "timeout"
        self.error = error

    @property
    def ok(self) -> bool:
        return self.status == "completed"

    def __str__(self) -> str:
        return self.final_output

    def __repr__(self) -> str:
        return (
            f"RunResult(status={self.status!r}, run_id={self.run_id!r}, "
            f"chars={len(self.final_output)})"
        )


def _decide_hitl(policy: HITLPolicy, event: AgentEvent) -> Optional[str]:
    """Resolve a HITL policy to a concrete outcome constant (or None)."""
    decision: Any = policy(event) if callable(policy) else policy
    if not decision:
        return None
    if isinstance(decision, str):
        return _HITL_OUTCOMES.get(decision.lower(), decision)
    return decision


class RunStream:
    """Iterable of :class:`AgentEvent` for one run.

    Iterating yields normalized events, auto-resolves HITL prompts per the
    configured policy, and accumulates the assembled output. After iteration,
    :attr:`final_output`, :attr:`usage`, :attr:`status`, and :attr:`result`
    are populated.
    """

    def __init__(
        self,
        *,
        raw_stream: Any,
        run_id: Optional[str],
        session: "AgentSession",
        hitl: HITLPolicy = "approve",
        timeout: Optional[float] = None,
    ):
        self._raw = raw_stream
        self.run_id = run_id
        self._session = session
        self._hitl = hitl
        self._timeout = timeout
        self._chunks: List[str] = []
        self.events: List[AgentEvent] = []
        self.usage: Dict[str, Any] = {}
        self.status = "running"
        self.error: Optional[Dict[str, Any]] = None

    def __iter__(self):
        deadline = time.monotonic() + self._timeout if self._timeout else None
        try:
            for raw in self._raw:
                event = AgentEvent(raw)
                self.events.append(event)

                if event.type == AgentEventType.TOKEN:
                    self._chunks.append(event.text)
                elif event.type == AgentEventType.HITL_REQUESTED:
                    self._auto_resolve(event)

                yield event

                if self._is_terminal(event):
                    break
                if deadline and time.monotonic() > deadline:
                    self.status = "timeout"
                    break
        finally:
            self.close()

    def _auto_resolve(self, event: AgentEvent) -> None:
        outcome = _decide_hitl(self._hitl, event)
        if not outcome or not event.request_id:
            return
        try:
            self._session.resolve_hitl(
                event.request_id,
                outcome=outcome,
                source=ResolutionSource.OUT_OF_BAND,
            )
        except Exception:  # noqa: BLE001 - best-effort; surfaced via the feed
            pass

    def _is_terminal(self, event: AgentEvent) -> bool:
        if self.run_id and event.run_id and event.run_id != self.run_id:
            return False
        if event.type == AgentEventType.COMPLETED:
            self.usage = event.usage
            self.status = "completed"
            return True
        if event.type == AgentEventType.FAILED:
            self.error = event.error
            self.status = "failed"
            return True
        return False

    @property
    def final_output(self) -> str:
        return "".join(self._chunks).strip()

    @property
    def result(self) -> RunResult:
        return RunResult(
            run_id=self.run_id,
            final_output=self.final_output,
            events=self.events,
            usage=self.usage,
            status=self.status,
            error=self.error,
        )

    def close(self) -> None:
        closer = getattr(self._raw, "close", None)
        if closer:
            try:
                closer()
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self) -> "RunStream":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


class AgentSession:
    """A self-managing handle to one hosted-agent session.

    Wraps :class:`~pydo.agents.custom_sessions.SessionsOperations`, binding the
    ``session_id`` so callers never re-pass it, and adds :meth:`run` /
    :meth:`run_streamed`. Use as a context manager to auto-destroy on exit.

    For ``AGENT_KIND_OPENAI_CODEX`` sessions, :meth:`run` / :meth:`run_streamed`
    bridge to the OpenAI Agents API (design §5) using ``openai_session_id``
    from the DO session read model — they never call DO ``stream`` /
    ``send_input``.
    """

    def __init__(
        self,
        sessions: Any,
        session_id: str,
        *,
        raw: Any = None,
        openai_api_key: Optional[str] = None,
        openai_base_url: Optional[str] = None,
    ):
        self._sessions = sessions
        self.session_id = session_id
        self._raw = raw
        self._openai_api_key = openai_api_key
        self._openai_base_url = openai_base_url

    @property
    def sessions(self) -> Any:
        """The underlying low-level operations object."""
        return self._sessions

    @property
    def info(self) -> Any:
        """The most recent session object (``{...}``), if known."""
        raw = self._raw
        if raw is None:
            return None
        get = getattr(raw, "get", None)
        inner = get("session") if get else None
        return inner if inner is not None else raw

    @property
    def status(self) -> Optional[str]:
        info = self.info
        get = getattr(info, "get", None)
        return get("status") if get else None

    @property
    def agent_kind(self) -> Optional[str]:
        info = self.info
        get = getattr(info, "get", None)
        return get("agent_kind") if get else None

    @property
    def openai_session_id(self) -> Optional[str]:
        info = self.info
        get = getattr(info, "get", None)
        value = get("openai_session_id") if get else None
        return str(value) if value else None

    @property
    def openai_environment_id(self) -> Optional[str]:
        info = self.info
        get = getattr(info, "get", None)
        value = get("openai_environment_id") if get else None
        return str(value) if value else None

    @property
    def warnings(self) -> List[str]:
        """Create-time advisories from the server (empty when unknown/omitted).

        Populated on the create response only (manifest + policy fidelity);
        get/list typically omit ``warnings``. See MARSOHS-1019 / godo
        ``HostedAgentSession.Warnings``.
        """
        return session_create_warnings(
            self.info if self.info is not None else self._raw
        )

    @property
    def is_openai_codex(self) -> bool:
        """Whether attach/run should bridge to OpenAI (design §5)."""
        return is_openai_codex_session(self.info)

    def _cache(self, resp: Any) -> None:
        """Cache a response that carries the session, so ``info`` keeps up."""
        get = getattr(resp, "get", None)
        if get and (get("session") is not None or get("session_id") is not None):
            self._raw = resp

    def refresh(self) -> Any:
        """Fetch and cache the latest session state."""
        self._raw = self._sessions.get(self.session_id)
        return self.info

    def wait_until_ready(
        self, *, timeout: float = 120.0, poll_interval: float = 2.0
    ) -> "AgentSession":
        """Block until the session reports ``READY`` (or raise)."""
        deadline = time.monotonic() + timeout
        while True:
            status = (getattr(self.refresh(), "get", lambda *_: None))("status")
            if status == SessionStatus.READY:
                return self
            if status in (SessionStatus.FAILED, SessionStatus.DESTROYED):
                raise RuntimeError(f"session {self.session_id} is {status}")
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"session {self.session_id} not ready after {timeout}s"
                )
            time.sleep(poll_interval)

    def _require_openai_bridge(self) -> tuple:
        if self.info is None:
            self.refresh()
        if not self.is_openai_codex:
            raise RuntimeError(
                f"session {self.session_id} is not AGENT_KIND_OPENAI_CODEX"
            )
        oai_id = self.openai_session_id
        if not oai_id:
            raise RuntimeError(
                f"session {self.session_id} is missing openai_session_id"
            )
        api_key = resolve_openai_api_key(self._openai_api_key)
        return oai_id, api_key

    def run_streamed(
        self,
        prompt: str,
        *,
        hitl: HITLPolicy = "approve",
        timeout: Optional[float] = 300.0,
    ) -> RunStream:
        """Send ``prompt`` and return a :class:`RunStream` of typed events.

        Managed-loop sessions open DO's SSE feed before ``send_input``.
        OpenAI sandbox-provider sessions bridge to api.openai.com instead.
        """
        if self.info is None:
            self.refresh()
        if self.is_openai_codex:
            return self._run_streamed_openai(prompt, timeout=timeout)

        raw_stream = self._sessions.stream(self.session_id)
        run = self._sessions.send_input(self.session_id, text=prompt)
        run_id = (getattr(run, "get", lambda *_: None))("run_id")
        return RunStream(
            raw_stream=raw_stream,
            run_id=run_id,
            session=self,
            hitl=hitl,
            timeout=timeout,
        )

    def _run_streamed_openai(
        self,
        prompt: str,
        *,
        timeout: Optional[float] = 300.0,
    ) -> RunStream:
        oai_id, api_key = self._require_openai_bridge()
        # Match doctl agents attach: open SSE and send input concurrently.
        # Self-hosted POST /events often blocks until the sandbox executor
        # connects; turn output arrives on the GET stream in parallel.
        stream_timeout = timeout or 300.0
        raw_events = stream_openai_session_events(
            oai_id,
            api_key=api_key,
            base_url=self._openai_base_url,
            timeout=stream_timeout,
        )
        concurrent = _ConcurrentOpenAITurn(
            raw_events,
            send=None,  # set below once abort hook exists
            timeout=stream_timeout,
        )
        concurrent.set_send(
            lambda: send_openai_session_input(
                oai_id,
                text=prompt,
                api_key=api_key,
                base_url=self._openai_base_url,
                timeout=max(stream_timeout, 600.0),
                should_abort=concurrent.aborted,
                on_request_sent=concurrent.mark_input_sent,
            )
        )
        concurrent.start()
        return RunStream(
            raw_stream=_OpenAIEventAdapter(concurrent),
            run_id=None,
            session=self,
            hitl=None,
            timeout=timeout,
        )

    def run(
        self,
        prompt: str,
        *,
        hitl: HITLPolicy = "approve",
        timeout: Optional[float] = 300.0,
    ) -> RunResult:
        """Send ``prompt`` and block until the run finishes, returning a result."""
        stream = self.run_streamed(prompt, hitl=hitl, timeout=timeout)
        for _ in stream:
            pass
        return stream.result

    # --- thin passthroughs (session id bound) ---------------------------
    def send_input(self, text: str) -> Any:
        if self.info is None:
            self.refresh()
        if self.is_openai_codex:
            oai_id, api_key = self._require_openai_bridge()
            return send_openai_session_input(
                oai_id,
                text=text,
                api_key=api_key,
                base_url=self._openai_base_url,
            )
        return self._sessions.send_input(self.session_id, text=text)

    def pause(self) -> Any:
        return self._sessions.pause(self.session_id)

    def resume(self) -> Any:
        return self._sessions.resume(self.session_id)

    def update(
        self,
        *,
        resume_on_topoff: Optional[bool] = None,
        name: Optional[str] = None,
        keep_warm: Optional[bool] = None,
    ) -> Any:
        """Patch session-scoped settings: ``resume_on_topoff``, ``name`` (a
        rename, unique among the team's live sessions) and ``keep_warm`` (the
        exemption from idle auto-pause)."""
        resp = self._sessions.update(
            self.session_id,
            resume_on_topoff=resume_on_topoff,
            name=name,
            keep_warm=keep_warm,
        )
        self._cache(resp)
        return resp

    def update_config(self, manifest_yaml: str) -> Any:
        """Patch the live config (tools, env, secrets, egress) from partial YAML.

        Action Gateway (``do.actions``) tools can change. A custom MCP server
        can be added, modified or removed only where the session's
        ``mutability.custom_tools`` is true, otherwise ``409``; the agent
        restarts to apply it. The model is set in ``env``:
        ``HARNESS_INFERENCE_MODEL`` on DigitalOcean Serverless Inference,
        ``MODEL`` on the session's own OpenAI-compatible endpoint, or
        ``ANTHROPIC_MODEL`` on its own Anthropic endpoint; the endpoint itself
        cannot change, and its provider API key can only be rotated. URL-bound
        secrets can be rotated, moved, added or removed, and ``egress`` replaces
        ``allow_hosts`` and ``allow_ips``; the VPC cannot change. An OAuth secret
        created with ``actor`` can switch to another connection of its provider.
        The session must be
        ``SESSION_STATUS_READY``, ``SESSION_STATUS_DETACHED`` or
        ``SESSION_STATUS_PAUSED`` (not paused for zero balance) and idle. See
        :meth:`SessionsOperations.update_config` for the full rules.

        Returns the PATCH response (``session``, ``outcome``, ``warnings``). On
        ``ACCEPTED`` call :meth:`wait_until_updated`.
        """
        return self._sessions.update_config(
            self.session_id, manifest_yaml=manifest_yaml
        )

    def wait_until_updated(
        self, *, timeout: float = 300.0, poll_interval: float = 2.0
    ) -> Any:
        """Block until the session leaves ``UPDATING`` and return its ``update``.

        Raises :class:`SessionConfigUpdateError` (with ``reverted``/``detail``)
        when the update FAILED, and ``TimeoutError`` on timeout.
        """
        deadline = time.monotonic() + timeout
        while True:
            info = self.refresh()
            status = (getattr(info, "get", lambda *_: None))("status")
            if status != SessionStatus.UPDATING:
                update = (getattr(info, "get", lambda *_: None))("update")
                _raise_if_update_failed(self.session_id, update)
                return update
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"session {self.session_id} still updating after {timeout}s"
                )
            time.sleep(poll_interval)

    def exec(
        self,
        *argv: str,
        workdir: Optional[str] = None,
        timeout_seconds: Optional[int] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        """Run a command in this session's sandbox."""
        return self._sessions.exec_in_sandbox(
            self.session_id,
            argv=argv,
            workdir=workdir,
            timeout_seconds=timeout_seconds,
            timeout=timeout,
        )

    def relay(self, source_raw: Any, *, timeout: Optional[float] = None) -> Any:
        """Forward one native agent-protocol request frame."""
        return self._sessions.relay_request(
            self.session_id, source_raw=source_raw, timeout=timeout
        )

    def create_checkpoint(
        self, *, label: Optional[str] = None, timeout: Optional[float] = None
    ) -> Any:
        return self._sessions.create_checkpoint(
            self.session_id, label=label, timeout=timeout
        )

    def list_checkpoints(
        self,
        *,
        page_token: Optional[str] = None,
        page_size: Optional[int] = None,
    ) -> Any:
        return self._sessions.list_checkpoints(
            self.session_id, page_token=page_token, page_size=page_size
        )

    def get_checkpoint(self, checkpoint_id: str) -> Any:
        return self._sessions.get_checkpoint(self.session_id, checkpoint_id)

    def delete_checkpoint(self, checkpoint_id: str) -> Any:
        return self._sessions.delete_checkpoint(self.session_id, checkpoint_id)

    def rollback(self, checkpoint_id: str) -> Any:
        return self._sessions.rollback_to_checkpoint(self.session_id, checkpoint_id)

    def fork(
        self,
        *,
        from_checkpoint_id: Optional[str] = None,
        count: int = 1,
        timeout: Optional[float] = None,
    ) -> Any:
        return self._sessions.fork(
            self.session_id,
            from_checkpoint_id=from_checkpoint_id,
            count=count,
            timeout=timeout,
        )

    def port_forward_url(self, remote_port: int) -> str:
        return self._sessions.port_forward_url(self.session_id, remote_port)

    def stream(self, **kwargs: Any) -> Any:
        if self.info is None:
            self.refresh()
        if self.is_openai_codex:
            oai_id, api_key = self._require_openai_bridge()
            return _OpenAIEventAdapter(
                stream_openai_session_events(
                    oai_id,
                    api_key=api_key,
                    base_url=self._openai_base_url,
                    timeout=float(kwargs.get("timeout") or 300.0),
                )
            )
        return self._sessions.stream(self.session_id, **kwargs)

    def history(self, *, before: str, limit: Optional[int] = None) -> Any:
        """Read one page of history older than ``before``.

        See :meth:`SessionsOperations.history_page`.
        """
        return self._sessions.history_page(self.session_id, before=before, limit=limit)

    def resolve_hitl(
        self,
        request_id: str,
        *,
        outcome: str,
        reason: Optional[str] = None,
        source: Optional[str] = None,
    ) -> None:
        self._sessions.resolve_hitl(
            self.session_id,
            request_id,
            outcome=outcome,
            reason=reason,
            source=source,
        )

    def upload_file(
        self,
        *,
        path: str,
        data: Any,
        is_archive: bool = False,
        content_sha256: Optional[str] = None,
        poll_interval: float = 1.0,
        timeout: float = 600.0,
    ) -> Any:
        """Upload bytes/a tar into the session workspace via staged transfers."""
        return self._sessions.workspace_upload(
            self.session_id,
            path=path,
            data=data,
            is_archive=is_archive,
            content_sha256=content_sha256,
            poll_interval=poll_interval,
            timeout=timeout,
        )

    def download_file(
        self,
        *,
        path: str,
        as_archive: bool = False,
        require_checksum: bool = False,
        poll_interval: float = 1.0,
        timeout: float = 600.0,
    ) -> Any:
        """Download a workspace file/tar via staged transfers."""
        return self._sessions.workspace_download(
            self.session_id,
            path=path,
            as_archive=as_archive,
            require_checksum=require_checksum,
            poll_interval=poll_interval,
            timeout=timeout,
        )

    def destroy(self) -> None:
        self._sessions.destroy(self.session_id)

    def __enter__(self) -> "AgentSession":
        return self

    def __exit__(self, *args: Any) -> None:
        try:
            self.destroy()
        except Exception:  # noqa: BLE001 - teardown best-effort
            pass

    def __repr__(self) -> str:
        return f"AgentSession(session_id={self.session_id!r})"


def _is_timeout_exc(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    name = type(exc).__name__.lower()
    if "timeout" in name:
        return True
    return "timed out" in str(exc).lower()


class _ConcurrentOpenAITurn:
    """OpenAI self-hosted turns need concurrent send + SSE (doctl attach).

    ``POST .../events`` often blocks until the sandbox executor connects.
    Output arrives on the already-open ``GET .../events?stream=true`` feed,
    so both must run in parallel or the POST hangs with nobody reading SSE.

    A timed-out POST must not abort the turn: SSE is authoritative. Hard send
    failures (HTTP 4xx/5xx) still fail the run immediately.

    Manifest ``spec.openai`` / ``runtime.config`` seed ``input`` can replay on
    stream connect. Events are ignored until the POST body is written, then
    until a new turn starts, so ``run()`` does not return the seed reply.

    :meth:`close` releases the SSE socket and aborts a hung POST so the next
    ``run()`` is not starved by a leftover connection (doctl keeps one stream
    for the whole attach; we open one per ``run`` and must close it).
    """

    _TURN_START_TYPES = frozenset(
        {
            "session.turn.created",
            "session.turn.in_progress",
            "session.in_progress",
            "response.created",
            "session.started",
            "run.started",
        }
    )

    def __init__(
        self,
        events: Iterator[Any],
        *,
        send: Optional[Callable[[], Any]] = None,
        timeout: Optional[float] = None,
    ) -> None:
        self._events = events
        self._send = send
        self._timeout = timeout
        self._q: "queue.Queue[tuple[str, Any]]" = queue.Queue()
        self._started = False
        self._abort = threading.Event()

    def set_send(self, send: Callable[[], Any]) -> None:
        self._send = send

    def aborted(self) -> bool:
        return self._abort.is_set()

    def mark_input_sent(self) -> None:
        """Signal that the POST body was written (seed SSE may be ignored now)."""
        self._q.put(("input_sent", None))

    def close(self) -> None:
        self._abort.set()
        closer = getattr(self._events, "close", None)
        if closer:
            try:
                closer()
            except Exception:  # noqa: BLE001
                pass

    def start(self) -> None:
        if self._started:
            return
        if self._send is None:
            raise RuntimeError("OpenAI turn send callback not set")
        self._started = True

        def reader() -> None:
            try:
                for event in self._events:
                    if self._abort.is_set():
                        break
                    self._q.put(("event", event))
            except BaseException as exc:  # noqa: BLE001 - surface on consumer
                if not self._abort.is_set():
                    self._q.put(("error", exc))
            finally:
                self._q.put(("done", None))

        def sender() -> None:
            try:
                self._send()
            except BaseException as exc:  # noqa: BLE001
                if self._abort.is_set():
                    return
                # Soft: POST timeout is expected while waiting on the executor;
                # turn completion still arrives on SSE.
                if _is_timeout_exc(exc):
                    self._q.put(("send_timeout", exc))
                else:
                    self._q.put(("error", exc))

        threading.Thread(target=reader, daemon=True).start()
        threading.Thread(target=sender, daemon=True).start()

    def __iter__(self) -> Iterator[Any]:
        if not self._started:
            self.start()
        deadline = (
            time.monotonic() + self._timeout if self._timeout is not None else None
        )
        armed = False
        in_new_turn = False
        try:
            while True:
                if deadline is not None and time.monotonic() > deadline:
                    raise TimeoutError(
                        "OpenAI turn timed out waiting for session events"
                    )
                try:
                    wait = 1.0
                    if deadline is not None:
                        wait = min(wait, max(0.05, deadline - time.monotonic()))
                    kind, payload = self._q.get(timeout=wait)
                except queue.Empty:
                    continue
                if kind == "input_sent":
                    armed = True
                    continue
                if kind == "event":
                    if not armed:
                        # Drop seed-turn / history replayed before our POST.
                        continue
                    if not in_new_turn:
                        etype = normalize_openai_session_event_type(
                            payload.get("type") or payload.get("event") or ""
                            if isinstance(payload, dict)
                            else ""
                        )
                        if etype not in self._TURN_START_TYPES:
                            continue
                        in_new_turn = True
                    yield payload
                elif kind == "send_timeout":
                    # Ignore — keep reading SSE until turn.completed / deadline.
                    continue
                elif kind == "error":
                    raise payload
                elif kind == "done":
                    break
        finally:
            self.close()


class _OpenAIEventAdapter:
    """Map OpenAI Agents stream events onto harness-shaped dicts for RunStream."""

    def __init__(self, events):
        self._events = events
        self._closed = False

    def close(self) -> None:
        self._closed = True
        closer = getattr(self._events, "close", None)
        if closer:
            try:
                closer()
            except Exception:  # noqa: BLE001
                pass

    def __iter__(self):
        yielded_start = False
        try:
            for event in self._events:
                if self._closed:
                    break
                etype = normalize_openai_session_event_type(
                    event.get("type") or event.get("event") or ""
                )

                if etype in (
                    "session.turn.created",
                    "session.turn.in_progress",
                    "session.in_progress",
                    "response.created",
                    "session.started",
                    "run.started",
                ):
                    if not yielded_start:
                        yielded_start = True
                        yield {
                            "type": "run.started",
                            "run_id": event.get("id") or "",
                            "data": event,
                        }
                    continue

                if etype in (
                    "session.turn.output_text.delta",
                    "response.output_text.delta",
                    "output_text_delta",
                    "response.output_text_delta",
                ):
                    text = event.get("delta") or event.get("text") or ""
                    data = event.get("data")
                    if not text and isinstance(data, dict):
                        text = data.get("text") or data.get("delta") or ""
                    yield {
                        "type": "run.token_delta",
                        "run_id": event.get("id") or "",
                        "data": {"text": text},
                    }
                    continue

                if etype in (
                    "session.turn.completed",
                    "response.completed",
                    "session.completed",
                    "run.completed",
                ):
                    in_tok, out_tok = openai_event_usage(event)
                    yield {
                        "type": "run.completed",
                        "run_id": event.get("id") or "",
                        "data": {
                            "total_tokens_in": in_tok,
                            "total_tokens_out": out_tok,
                            **(event.get("data") or {}),
                        },
                    }
                    break

                if etype in (
                    "session.turn.failed",
                    "session.turn.cancelled",
                    "response.failed",
                    "session.failed",
                    "error",
                    "run.failed",
                ):
                    err_obj = event.get("error")
                    err_msg = None
                    if isinstance(err_obj, dict):
                        err_msg = err_obj.get("message")
                    yield {
                        "type": "run.failed",
                        "run_id": event.get("id") or "",
                        "data": {
                            "code": event.get("code"),
                            "message": event.get("message")
                            or err_msg
                            or event.get("error")
                            or "openai session failed",
                        },
                    }
                    break
        finally:
            self.close()


def _raise_if_update_failed(session_id: str, update: Any) -> None:
    getter = getattr(update, "get", None)
    if getter is None or getter("state") != SessionConfigUpdateState.FAILED:
        return
    detail = getter("detail")
    reverted = bool(getter("reverted"))
    msg = f"session {session_id} config update failed"
    if detail:
        msg += f": {detail}"
    if reverted:
        msg += " (reverted)"
    raise SessionConfigUpdateError(msg, reverted=reverted, detail=detail, update=update)


__all__ = [
    "AgentEvent",
    "AgentEventType",
    "AgentSession",
    "RunResult",
    "RunStream",
    "HITLPolicy",
]
