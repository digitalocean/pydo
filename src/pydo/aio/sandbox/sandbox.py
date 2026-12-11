# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Async DigitalOcean Sandbox SDK over ``/v2/sandboxes``.

Hand-written; preserved across ``make generate``. The async twin of
:mod:`pydo.sandbox`: same names, with ``await`` and ``async for``.

.. code-block:: python

    from pydo.aio.sandbox import Sandbox

    async with await Sandbox.create(template="coding-base") as sandbox:
        await sandbox.pause()
        await sandbox.resume()
"""

import asyncio
import time
import uuid
from datetime import datetime
from typing import (
    Any,
    AsyncIterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Union,
    overload,
)

from pydo.agents.custom_models import SessionStatus
from pydo.aio.agents.session import AsyncAgentSession
from pydo.sandbox import _agent
from pydo.sandbox import _metrics as _m
from pydo.sandbox._metrics import Metric
from pydo.sandbox import _snapshots as _snap
from pydo.sandbox import types as _t
from pydo.sandbox._agent import Agent, Manifest, WebhookTrigger
from pydo.sandbox._connection import resolve
from pydo.sandbox._hybrid import by_id_or_self
from pydo.sandbox._spec import (
    Egress,
    ImageBase,
    Secret,
    egress_to_internet_access,
    refuse_unknown,
    resolve_image,
    secrets_to_env,
)
from pydo.sandbox.errors import (
    NotFoundError,
    SandboxError,
    SandboxTimeoutError,
    UnsupportedError,
)
from pydo.sandbox.sandbox import note_kill_failure
from .ingress import PreviewUrl, expose as _expose
from pydo.sandbox.types import (
    ForkError,
    ForkResult,
    SandboxInfo,
    SandboxState,
    create_body,
    require_id,
    to_info,
)

from ._transport import call as _call, via_harness
from .agent_sandbox import AgentSandbox
from .commands import Commands
from .exec import Exec, ExecStream
from .files import Files
from .snapshots import Snapshot, _create as _create_snapshot
from .triggers import create_trigger

#: What ``Sandbox.get`` and ``Sandbox.list`` take as ``kind``.
_KINDS = ("sandbox", "session")


def _make_client(
    token: Optional[str],
    api_url: Optional[str],
) -> Any:
    from pydo.aio import Client  # pylint: disable=import-outside-toplevel

    resolved, url = resolve(token, api_url)
    # The Hosted Agents API is on the same origin; agent sessions use it.
    client = Client(resolved, endpoint=url, agents_endpoint=url)
    # Kept so a fork can open its own connection: it must outlive this one.
    client._sandbox_conn = (resolved, url)  # pylint: disable=protected-access
    return client


def _check_kind(kind: Any, where: str) -> None:
    if kind is not None and kind not in _KINDS:
        raise SandboxError('%s: `kind` must be "sandbox" or "session"' % where)


class _NoAgent:
    """``sandbox.agent`` on a bare sandbox: reading it is fine, any use raises."""

    def _fail(self) -> UnsupportedError:
        return UnsupportedError(
            'a bare sandbox (kind "sandbox") has no agent. Create one with '
            "Sandbox.create(agent=...) or Sandbox.create(manifest=...) to use `sbx.agent`."
        )

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        raise self._fail()

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        raise self._fail()


class Sandbox:
    """A DigitalOcean Sandbox (async).

    Create one with :meth:`create`, or find one with :meth:`get`,
    :meth:`connect` or :meth:`list`. Use ``async with`` to delete it at the end
    of the block, or call :meth:`close` when you are done with it.
    """

    #: Tells this apart from an ``AgentSandbox``, which has ``kind == "session"``.
    kind = "sandbox"

    def __init__(self, client: Any, info: SandboxInfo) -> None:
        self._client = client
        #: The record as last returned by the API. Await :meth:`get_info` to refresh it.
        self.info = info
        #: Start, list and stream the commands running in this sandbox.
        self.commands = Commands(client, info.sandbox_id)
        #: Read, write and manage the files in this sandbox.
        self.files = Files(client, info.sandbox_id)
        #: Run processes in this sandbox and stream their output, with stdin and PTY.
        self.exec = Exec(client, info.sandbox_id)

    def __repr__(self) -> str:
        return "Sandbox(sandbox_id=%r, state=%r)" % (self.sandbox_id, self.state)

    @property
    def sandbox_id(self) -> str:
        return self.info.sandbox_id

    @property
    def state(self) -> SandboxState:
        return self.info.state

    @property
    def template(self) -> str:
        return self.info.template

    @property
    def agent(self) -> _NoAgent:
        """A bare sandbox has no agent: reading this is fine, but any use raises
        :class:`~pydo.sandbox.UnsupportedError`. Create the sandbox with ``agent``
        or ``manifest`` to get an :class:`~pydo.aio.sandbox.AgentSandbox`.
        """
        return _NoAgent()

    @overload
    @classmethod
    async def create(
        cls,
        *,
        template: Optional[str] = None,
        size: Optional[str] = None,
        allow_internet_access: Optional[bool] = None,
        env_vars: Optional[Mapping[str, str]] = None,
        image: Union[str, ImageBase, None] = None,
        environment: Optional[str] = None,
        egress: Optional[Egress] = None,
        secrets: Optional[Mapping[str, Union[str, Secret]]] = None,
        restore_from_snapshot_id: Optional[str] = None,
        network: Optional[Mapping[str, Any]] = None,
        mounts: Optional[Sequence[Mapping[str, Any]]] = None,
        workspace_id: Optional[str] = None,
        ingress_ports: Optional[Sequence[int]] = None,
        idempotency_key: Optional[str] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> "Sandbox": ...

    @overload
    @classmethod
    async def create(
        cls,
        *,
        agent: Union[Agent, Mapping[str, Any], None] = None,
        manifest: Optional[Manifest] = None,
        image: Union[str, ImageBase, None] = None,
        environment: Optional[str] = None,
        egress: Optional[Egress] = None,
        secrets: Optional[Mapping[str, Union[str, Secret]]] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> AgentSandbox: ...

    @classmethod
    async def create(
        cls,
        *,
        template: Optional[str] = None,
        size: Optional[str] = None,
        allow_internet_access: Optional[bool] = None,
        env_vars: Optional[Mapping[str, str]] = None,
        image: Union[str, ImageBase, None] = None,
        environment: Optional[str] = None,
        egress: Optional[Egress] = None,
        secrets: Optional[Mapping[str, Union[str, Secret]]] = None,
        restore_from_snapshot_id: Optional[str] = None,
        network: Optional[Mapping[str, Any]] = None,
        mounts: Optional[Sequence[Mapping[str, Any]]] = None,
        workspace_id: Optional[str] = None,
        ingress_ports: Optional[Sequence[int]] = None,
        idempotency_key: Optional[str] = None,
        agent: Union[Agent, Mapping[str, Any], None] = None,
        manifest: Optional[Manifest] = None,
        name: Optional[str] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
        **unsupported: Any,
    ) -> Union["Sandbox", AgentSandbox]:
        """Creates a sandbox. Returns once it is running. See :meth:`pydo.sandbox.Sandbox.create`.

        Without ``agent`` or ``manifest`` it calls the sandbox API and returns a
        bare :class:`Sandbox`. With one it creates an agent session through the
        Hosted Agents API and returns an :class:`~pydo.aio.sandbox.AgentSandbox`.
        """
        refuse_unknown(unsupported, "Sandbox.create")
        if agent is not None or manifest is not None:
            if (
                restore_from_snapshot_id is not None
                or network is not None
                or mounts is not None
                or workspace_id is not None
                or ingress_ports is not None
                or idempotency_key is not None
            ):
                raise UnsupportedError(
                    "Sandbox.create: `restore_from_snapshot_id`, `network`, "
                    "`mounts`, `workspace_id`, `ingress_ports` and `idempotency_key` are not supported on an agent sandbox"
                )
            return await cls._create_agent(
                agent, manifest, name, template, size, allow_internet_access, env_vars,
                image, environment, egress, secrets, token, api_url,
            )  # fmt: skip
        if name is not None:
            raise UnsupportedError(
                "Sandbox.create: `name` is not supported on a bare sandbox yet: "
                "the sandbox API has no name field"
            )
        template = _bare_template(template, image, environment)
        if egress is not None and allow_internet_access is not None:
            raise SandboxError(
                "Sandbox.create: pass `egress` or `allow_internet_access`, not both"
            )
        if egress is not None:
            allow_internet_access = egress_to_internet_access(egress, "Sandbox.create")
        if secrets is not None:
            plain = secrets_to_env(secrets, "Sandbox.create")
            dup = [k for k in plain if env_vars and k in env_vars]
            if dup:
                raise SandboxError(
                    "Sandbox.create: %s is in both `secrets` and `env_vars`"
                    % ", ".join(dup)
                )
            env_vars = {**(env_vars or {}), **plain}
        body = create_body(
            template,
            size,
            allow_internet_access,
            env_vars,
            restore_from_snapshot_id,
            network,
            mounts,
            workspace_id,
            ingress_ports,
        )
        # One key per call, the same on every retry of it.
        idempotency_key = idempotency_key or str(uuid.uuid4())
        client = _make_client(token, api_url)
        try:
            return cls(
                client,
                to_info(
                    await _call(
                        client.sandboxes.create, body, idempotency_key=idempotency_key
                    )
                ),
            )
        except BaseException:
            await client.close()
            raise

    @classmethod
    async def _create_agent(
        cls, agent, manifest, name, template, size, allow_internet_access, env_vars,
        image, environment, egress, secrets, token, api_url,
    ) -> AgentSandbox:  # fmt: skip
        where = "Sandbox.create"
        if name is not None:
            raise UnsupportedError(
                "Sandbox.create: `name` is not supported yet: the sessions API this SDK calls names the session itself"
            )
        bare = {
            "template": template,
            "size": size,
            "allow_internet_access": allow_internet_access,
            "env_vars": env_vars,
        }
        clash = [k for k, v in bare.items() if v is not None]
        if clash:
            raise SandboxError(
                "%s: `manifest` and `agent` cannot be combined with %s"
                % (where, ", ".join(clash))
            )
        if agent is not None and manifest is not None:
            raise SandboxError("%s: pass `agent` or `manifest`, not both" % where)
        layered = {
            "image": image,
            "environment": environment,
            "egress": egress,
            "secrets": secrets,
        }
        layers = [k for k, v in layered.items() if v is not None]
        if manifest is not None and layers:
            raise SandboxError(
                "%s: a `manifest` holds the whole spec, so put %s in it, or use `agent`"
                % (where, ", ".join(layers))
            )
        if agent is not None:
            manifest = _agent.manifest_from_agent(agent, where)
            _agent.apply_sandbox_layer(
                manifest, image, environment, egress, secrets, where
            )
        _agent.assert_agent_manifest(manifest, where + "(manifest)")
        client = _make_client(token, api_url)
        try:
            handle = await via_harness(
                client.agents.start, _agent.manifest_text(manifest)
            )
            return await cls._ready(client, handle)
        except BaseException:
            await client.close()
            raise

    @staticmethod
    async def _ready(client: Any, session: AsyncAgentSession) -> AgentSandbox:
        """Waits for a new session to be ready. One that fails to start is destroyed."""
        box = AgentSandbox(client, session)
        try:
            if session.status != SessionStatus.READY:
                await via_harness(session.wait_until_ready)
        except BaseException:
            try:
                await box.kill()
            except Exception:  # pylint: disable=broad-except
                pass
            raise
        return box

    @classmethod
    async def get(
        cls,
        sandbox_id: str,
        *,
        kind: Optional[str] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> Union["Sandbox", AgentSandbox]:
        """Fetches a sandbox by id through the sandbox API and returns a bare ``Sandbox``.

        With ``kind="session"`` it fetches an agent session through the harness
        API only and returns an :class:`~pydo.aio.sandbox.AgentSandbox`.
        """
        _check_kind(kind, "Sandbox.get")
        if kind == "session":
            return await cls.get_session(sandbox_id, token=token, api_url=api_url)
        client = _make_client(token, api_url)
        try:
            return cls(
                client,
                to_info(await _call(client.sandboxes.get, require_id(sandbox_id))),
            )
        except BaseException:
            await client.close()
            raise

    @classmethod
    async def get_session(
        cls,
        session_id: str,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> AgentSandbox:
        """Fetches an agent session by session id, through the harness API. Returns an :class:`~pydo.aio.sandbox.AgentSandbox`."""
        if not session_id or not str(session_id).strip():
            raise SandboxError("`session_id` is required")
        client = _make_client(token, api_url)
        try:
            session = await via_harness(client.agents.sessions.get, session_id)
            return AgentSandbox(
                client,
                AsyncAgentSession(client.agents.sessions, session_id, raw=session),
            )
        except BaseException:
            await client.close()
            raise

    @classmethod
    async def trigger(
        cls,
        name: str,
        prompt: str,
        *,
        agent: Union[Agent, Mapping[str, Any], None] = None,
        manifest: Optional[Manifest] = None,
        cron: Optional[str] = None,
        webhook: Optional[str] = None,
        timezone: Optional[str] = None,
        output: Any = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> Union[Any, WebhookTrigger]:
        """Runs an agent on a schedule or from a webhook, in a fresh session for each run.

        See :meth:`pydo.sandbox.Sandbox.trigger`.
        """
        where = "Sandbox.trigger"
        _agent.check_trigger_request(name, prompt, cron, webhook, where)
        if manifest is not None and agent is not None:
            raise SandboxError("%s: pass `agent` or `manifest`, not both" % where)
        if manifest is None and agent is None:
            raise SandboxError(
                "%s: pass `agent` or `manifest`, the agent each run starts. "
                "To use an existing session, call box.trigger()" % where
            )
        if agent is not None:
            manifest = _agent.manifest_from_agent(agent, where)
        _agent.assert_agent_manifest(manifest, where)
        body = _agent.trigger_body(
            name, prompt, cron, webhook, timezone, output, manifest=manifest
        )
        async with _make_client(token, api_url) as client:
            return await create_trigger(client, body)

    @classmethod
    async def connect(
        cls,
        sandbox_id: str,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> "Sandbox":
        """Fetches a sandbox by id and resumes it if it is paused."""
        sandbox = await cls.get(sandbox_id, token=token, api_url=api_url)
        if sandbox.state == _t.PAUSED:
            await sandbox.resume()
        return sandbox

    @classmethod
    def list(
        cls,
        *,
        kind: Optional[str] = None,
        state: Optional[SandboxState] = None,
        limit: Optional[int] = None,
        next_token: Optional[str] = None,
        status: Optional[str] = None,
        search: Optional[str] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> Union["SandboxPaginator", AsyncIterator[AgentSandbox]]:
        """Lists the team's sandboxes. ``async for`` over it, or await :meth:`SandboxPaginator.next_items`.

        With ``kind="session"`` it lists agent sessions through the harness API
        only, and returns an async iterator of :class:`~pydo.aio.sandbox.AgentSandbox`;
        ``status`` and ``search`` filter them, and ``state``, ``limit`` and
        ``next_token`` are not taken.
        """
        _check_kind(kind, "Sandbox.list")
        if kind == "session":
            if state is not None or limit is not None or next_token is not None:
                raise SandboxError(
                    "Sandbox.list: `state`, `limit` and `next_token` are for sandboxes, not sessions"
                )
            return _list_sessions(_make_client(token, api_url), status, search)
        if status is not None or search is not None:
            raise SandboxError(
                'Sandbox.list: `status` and `search` need kind="session"'
            )
        return SandboxPaginator(
            _make_client(token, api_url),
            state=state,
            limit=limit,
            next_token=next_token,
        )

    async def get_info(self) -> SandboxInfo:
        """Reads the sandbox again."""
        self.info = to_info(await _call(self._client.sandboxes.get, self.sandbox_id))
        return self.info

    @by_id_or_self
    async def get_metrics(
        self,
        start: datetime,
        end: datetime,
        *,
        step: Optional[float] = None,
    ) -> List[Metric]:
        """Returns E2B-shaped host metrics from Insights PromQL.

        Runs the sync Insights queries in a worker thread. Also callable as
        ``await Sandbox.get_metrics(sandbox_id, start, end)`` without fetching
        the sandbox first (same dual shape as :meth:`pause` / :meth:`kill`).
        """
        return await asyncio.to_thread(
            _m.get_metrics,
            self._client,
            self.sandbox_id,
            start=start,
            end=end,
            step=step,
        )

    @get_metrics.by_id
    async def get_metrics(  # type: ignore[no-redef]  # pylint: disable=function-redefined
        cls,
        sandbox_id: str,
        start: datetime,
        end: datetime,
        *,
        step: Optional[float] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> List[Metric]:
        async with _make_client(token, api_url) as client:
            return await asyncio.to_thread(
                _m.get_metrics,
                client,
                require_id(sandbox_id),
                start=start,
                end=end,
                step=step,
            )

    async def is_running(self) -> bool:
        """True when the sandbox is running right now. Reads the API."""
        return (await self.get_info()).state == _t.RUNNING

    async def rollback(
        self, snapshot_id: str, *, idempotency_key: Optional[str] = None
    ) -> SandboxInfo:
        """Restores this sandbox to one of its own ``COMPLETE`` snapshots.

        It keeps its id and is running when this returns. Running commands end
        and in-flight file transfers are cancelled. A sandbox with a workspace
        cannot be rolled back.

        :keyword idempotency_key: Makes a retried call safe: within 24 hours the same
            key and arguments return the first result, and the same key with
            different arguments raises :class:`~pydo.sandbox.InvalidRequestError`
            (422). Up to 255 printable ASCII characters. No key is sent unless you pass one.
        """
        if not snapshot_id or not str(snapshot_id).strip():
            raise SandboxError("Sandbox.rollback: `snapshot_id` is required")
        self.info = to_info(
            await _call(
                self._client.sandboxes.post_rollback,
                self.sandbox_id,
                {"snapshot_id": snapshot_id},
                idempotency_key=idempotency_key,
            )
        )
        return self.info

    async def fork(
        self, count: int = 1, *, idempotency_key: Optional[str] = None
    ) -> List[ForkResult]:
        """Starts ``count`` (1 to 4, default 1) new sandboxes from the current state of this one.

        The source must be running or paused. The results come back in order:
        check each ``error``, because one fork can fail while the others start.
        Every fork starts from one snapshot that you own: delete it when you no
        longer need it, it counts against your snapshot quota. A retry creates
        new forks, unless you pass ``idempotency_key``: then a retry with the same
        key and count returns the first forks. Each started fork has its own connection, so it outlives this
        sandbox's.

        :keyword idempotency_key: Makes a retried call safe: within 24 hours the same
            key and arguments return the first result, and the same key with
            different arguments raises :class:`~pydo.sandbox.InvalidRequestError`
            (422). Up to 255 printable ASCII characters. No key is sent unless you pass one.
        """
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 4:
            raise SandboxError(
                "Sandbox.fork: `count` must be a whole number from 1 to 4"
            )
        body = await _call(
            self._client.sandboxes.post_fork,
            self.sandbox_id,
            {"count": count},
            idempotency_key=idempotency_key,
        )
        conn = getattr(self._client, "_sandbox_conn", None)
        results: List[ForkResult] = []
        for entry in (body or {}).get("forks") or []:
            raw = entry.get("sandbox")
            if raw and raw.get("sandbox_id"):
                info = to_info(
                    {
                        "sandbox": {
                            **raw,
                            "template": self.info.template,
                            "restored_from_snapshot_id": raw.get("snapshot_id"),
                        }
                    }
                )
                client = _make_client(*conn) if conn else self._client
                results.append(
                    ForkResult(
                        sandbox=Sandbox(client, info),
                        snapshot_id=raw.get("snapshot_id"),
                    )
                )
            else:
                err = entry.get("error") or {}
                results.append(
                    ForkResult(
                        error=ForkError(
                            err.get("id") or "unknown",
                            err.get("message") or "the fork did not start",
                        )
                    )
                )
        return results

    async def expose(
        self,
        port: int,
        *,
        wait: bool = True,
        timeout: float = 120.0,
        poll_interval: float = 1.0,
    ) -> PreviewUrl:
        """Returns the HTTPS preview URL of one of the sandbox's ingress ports.

        See :meth:`pydo.sandbox.Sandbox.expose`.
        """
        return await _expose(
            self._client,
            self.sandbox_id,
            port,
            wait=wait,
            timeout=timeout,
            poll_interval=poll_interval,
        )

    async def resume(self) -> SandboxInfo:
        """Resumes a paused sandbox."""
        self.info = to_info(
            await _call(self._client.sandboxes.post_resume, self.sandbox_id)
        )
        return self.info

    @by_id_or_self
    async def pause(self) -> SandboxInfo:
        """Pauses the sandbox. Also callable as ``await Sandbox.pause(sandbox_id)``."""
        self.info = to_info(
            await _call(self._client.sandboxes.post_pause, self.sandbox_id)
        )
        return self.info

    @pause.by_id
    async def pause(  # type: ignore[no-redef]  # pylint: disable=function-redefined
        cls,
        sandbox_id: str,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> SandboxInfo:
        async with _make_client(token, api_url) as client:
            return to_info(
                await _call(client.sandboxes.post_pause, require_id(sandbox_id))
            )

    @by_id_or_self
    async def kill(self) -> bool:
        """Deletes the sandbox. Returns ``False`` when it is already gone.

        Also callable as ``await Sandbox.kill(sandbox_id)``.
        """
        return await _delete(self._client, self.sandbox_id)

    @kill.by_id
    async def kill(  # type: ignore[no-redef]  # pylint: disable=function-redefined
        cls,
        sandbox_id: str,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> bool:
        async with _make_client(token, api_url) as client:
            return await _delete(client, require_id(sandbox_id))

    def exec_stream(self, command: Any, **options: Any) -> ExecStream:
        """Runs a command and streams its output as it arrives: ``async for chunk in sandbox.exec_stream("npm ci")``."""
        return self.exec.stream(command, **options)

    async def spawn(self, command: str, **options: Any) -> Any:
        """Starts a shell command (``bash -lc``) in the background and returns while it runs."""
        return await self.commands.start("bash", args=["-lc", command], **options)

    @property
    def processes(self) -> Commands:
        """The background commands: ``sandbox.processes.list()``."""
        return self.commands

    async def delete(self, *, purge_history: bool = False) -> bool:
        """Deletes the sandbox. The same as :meth:`kill`.

        ``purge_history`` is refused: a bare sandbox keeps no platform records to purge.
        """
        if purge_history:
            raise UnsupportedError(
                "sandbox.delete: `purge_history` is not supported: a bare sandbox has no platform records"
            )
        return await self.kill()

    async def create_snapshot(
        self, *, name: Optional[str] = None, ttl: Optional[str] = None
    ) -> Snapshot:
        """Starts a snapshot of this sandbox, which must be running or paused.

        Returns as soon as the snapshot is accepted, in the ``CREATING`` state.
        Await ``snapshot.wait_until_ready()`` before relying on it. The snapshot
        shares this sandbox's connection: closing the sandbox closes it too.
        """
        body = _snap.create_body(name, ttl)
        return await _create_snapshot(self._client, self.sandbox_id, body, False)

    async def wait_until_running(
        self, *, timeout: float = 120.0, poll_interval: float = 1.0
    ) -> "Sandbox":
        """Polls until the sandbox is running. Raises if it is paused or the wait runs out."""
        deadline = time.monotonic() + timeout
        while True:
            if self.state == _t.RUNNING:
                return self
            if self.state != _t.CREATING:
                raise SandboxError(
                    "sandbox %s will not become running: %s"
                    % (self.sandbox_id, self.state)
                )
            if time.monotonic() >= deadline:
                raise SandboxTimeoutError(
                    "sandbox %s was not running in time (last state %s)"
                    % (self.sandbox_id, self.state)
                )
            await asyncio.sleep(poll_interval)
            await self.get_info()

    async def close(self) -> None:
        """Closes the HTTP connection. Does not delete the sandbox."""
        await self._client.close()

    async def __aenter__(self) -> "Sandbox":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        """Deletes the sandbox and closes the connection.

        If the ``async with`` body raised, a failed delete does not replace that
        error: the body's error propagates and the delete failure is logged and
        added to it as a note.
        """
        try:
            await self.kill()
        except SandboxError as err:
            if exc is None:
                raise
            note_kill_failure(exc, self.sandbox_id, err)
        finally:
            await self.close()


class SandboxPaginator:
    """One page at a time via :meth:`next_items`, or every sandbox with ``async for``.

    The connection closes when the last page has been read; call :meth:`close`
    if you stop early.
    """

    def __init__(
        self,
        client: Any,
        *,
        state: Optional[SandboxState],
        limit: Optional[int],
        next_token: Optional[str],
    ) -> None:
        self._client = client
        self._state = state
        self._limit = limit
        self._token = next_token or None
        self._started = False

    @property
    def has_next(self) -> bool:
        """True until a page came back without a next-page token."""
        return not self._started or self._token is not None

    @property
    def next_token(self) -> Optional[str]:
        """The token that resumes after the last page read, if there is one."""
        return self._token

    async def next_items(self) -> List[Sandbox]:
        """Reads the next page."""
        if not self.has_next:
            raise SandboxError("no more sandboxes to list")
        res = await _call(
            self._client.sandboxes.list,
            page_size=self._limit,
            page_token=self._token,
            state=self._state,
        )
        self._started = True
        self._token = (res or {}).get("next_page_token") or None
        # Each sandbox gets its own connection, as a fork does: leaving one's
        # ``async with`` block closes only that one.
        conn = getattr(self._client, "_sandbox_conn", None)
        sandboxes = [
            Sandbox(
                _make_client(*conn) if conn else self._client,
                to_info({"sandbox": item}),
            )
            for item in (res or {}).get("sandboxes") or []
        ]
        if conn and self._token is None:
            await self._client.close()  # it served only the pages
        return sandboxes

    async def close(self) -> None:
        """Closes the HTTP connection shared by the pages."""
        await self._client.close()

    async def __aiter__(self) -> AsyncIterator[Sandbox]:
        while self.has_next:
            for item in await self.next_items():
                yield item


def _bare_template(
    template: Optional[str],
    image: Union[str, ImageBase, None],
    environment: Optional[str],
) -> Optional[str]:
    resolved = resolve_image(image, environment, "Sandbox.create")
    if resolved is not None and template is not None:
        raise SandboxError("Sandbox.create: pass `image` or `template`, not both")
    return resolved if resolved is not None else template


async def _list_sessions(
    client: Any, status: Optional[str], search: Optional[str]
) -> AsyncIterator[AgentSandbox]:
    """Walks the team's sessions. The yielded sandboxes share one connection: closing any of them closes it."""
    token = None
    while True:
        page = await via_harness(
            client.agents.sessions.list, page_token=token, status=status, name=search
        )
        for item in (page or {}).get("sessions") or []:
            session = AsyncAgentSession(
                client.agents.sessions, item.get("session_id"), raw=item
            )
            yield AgentSandbox(client, session)
        token = (page or {}).get("next_page_token")
        if not token:
            return


async def _delete(client: Any, sandbox_id: str) -> bool:
    try:
        await _call(client.sandboxes.delete, sandbox_id)
        return True
    except NotFoundError:
        return False
