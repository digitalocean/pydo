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

from pydo.sandbox import _agent
from pydo.sandbox import _metrics as _m
from pydo.sandbox._metrics import Metric
from pydo.sandbox import _snapshots as _snap
from pydo.sandbox import types as _t
from pydo.sandbox._agent import Agent, Manifest, WebhookTrigger
from pydo.sandbox._connection import resolve, triggers_url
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

from ._transport import call as _call
from .agent_sandbox import AgentSandbox
from .commands import Commands
from .exec import Exec, ExecStream
from .files import Files
from .snapshots import Snapshot, _create as _create_snapshot
from .triggers import create_trigger


def _make_client(
    token: Optional[str],
    api_url: Optional[str],
) -> Any:
    from pydo.aio import Client  # pylint: disable=import-outside-toplevel

    resolved, url = resolve(token, api_url)
    # Only triggers use the Harness API: they go to the mem1 host when the API URL is
    # the default, and to a custom URL as given. Sandbox calls keep `url`.
    client = Client(resolved, endpoint=url, agents_endpoint=triggers_url(url))
    # Kept so a fork can open its own connection: it must outlive this one.
    client._sandbox_conn = (resolved, url)  # pylint: disable=protected-access
    return client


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
        max_timeout_seconds: Optional[int] = None,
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
        template: Optional[str] = None,
        size: Optional[str] = None,
        allow_internet_access: Optional[bool] = None,
        env_vars: Optional[Mapping[str, str]] = None,
        image: Union[str, ImageBase, None] = None,
        environment: Optional[str] = None,
        egress: Optional[Egress] = None,
        secrets: Optional[Mapping[str, Union[str, Secret]]] = None,
        network: Optional[Mapping[str, Any]] = None,
        workspace_id: Optional[str] = None,
        ingress_ports: Optional[Sequence[int]] = None,
        max_timeout_seconds: Optional[int] = None,
        idempotency_key: Optional[str] = None,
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
        max_timeout_seconds: Optional[int] = None,
        idempotency_key: Optional[str] = None,
        agent: Union[Agent, Mapping[str, Any], None] = None,
        manifest: Optional[Manifest] = None,
        name: Optional[str] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
        **unsupported: Any,
    ) -> Union["Sandbox", AgentSandbox]:
        """Creates a sandbox. Returns once it is running. See :meth:`pydo.sandbox.Sandbox.create`.

        Without ``agent`` or ``manifest`` it returns a bare :class:`Sandbox`. With one it
        creates the sandbox with that agent running in it (the same ``POST /v2/sandboxes``,
        with an ``agent`` object) and returns an :class:`~pydo.aio.sandbox.AgentSandbox`.
        """
        refuse_unknown(unsupported, "Sandbox.create")
        if agent is not None or manifest is not None:
            if restore_from_snapshot_id is not None or mounts is not None:
                raise UnsupportedError(
                    "Sandbox.create: `restore_from_snapshot_id` and `mounts` cannot be "
                    "combined with an agent"
                )
            if name is not None:
                raise UnsupportedError(
                    "Sandbox.create: `name` is not supported yet: the sandbox API has no name field"
                )
            body = _agent.agent_create_body(
                agent,
                manifest,
                template=template,
                size=size,
                allow_internet_access=allow_internet_access,
                env_vars=env_vars,
                image=image,
                environment=environment,
                egress=egress,
                secrets=secrets,
                network=network,
                workspace_id=workspace_id,
                ingress_ports=ingress_ports,
                max_timeout_seconds=max_timeout_seconds,
            )
            return await cls._create_agent(
                body, idempotency_key or str(uuid.uuid4()), token, api_url
            )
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
            max_timeout_seconds,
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
        cls,
        body: dict,
        idempotency_key: str,
        token: Optional[str],
        api_url: Optional[str],
    ) -> AgentSandbox:
        """Creates the sandbox with its agent and waits until it runs. One that does not start is deleted."""
        client = _make_client(token, api_url)
        try:
            bare = cls(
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
        box = AgentSandbox(client, bare)
        try:
            await bare.wait_until_running()
        except BaseException:
            try:
                await box.kill()
            except Exception:  # pylint: disable=broad-except
                pass
            await client.close()
            raise
        return box

    @classmethod
    async def get(
        cls,
        sandbox_id: str,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> Union["Sandbox", AgentSandbox]:
        """Fetches a sandbox by id through the sandbox API.

        Returns an :class:`~pydo.aio.sandbox.AgentSandbox` when the record has an ``agent``
        (read from the response, with no extra request), otherwise a bare ``Sandbox``.
        """
        client = _make_client(token, api_url)
        try:
            return _wrap(
                client,
                to_info(await _call(client.sandboxes.get, require_id(sandbox_id))),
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
    ) -> Union["Sandbox", AgentSandbox]:
        """Fetches a sandbox by id (an ``AgentSandbox`` if it has an agent) and resumes it if it is paused."""
        sandbox = await cls.get(sandbox_id, token=token, api_url=api_url)
        if sandbox.state == _t.PAUSED:
            await sandbox.resume()
        return sandbox

    @classmethod
    def list(
        cls,
        *,
        state: Optional[SandboxState] = None,
        limit: Optional[int] = None,
        next_token: Optional[str] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> "SandboxPaginator":
        """Lists the team's sandboxes. ``async for`` over it, or await :meth:`SandboxPaginator.next_items`.

        Each item is an :class:`~pydo.aio.sandbox.AgentSandbox` when its record has an ``agent``,
        otherwise a bare ``Sandbox``.
        """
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

    async def update(self, *, max_timeout_seconds: Optional[int] = None) -> SandboxInfo:
        """Updates mutable settings on a running or paused durable sandbox."""
        body: dict = {}
        if max_timeout_seconds is not None:
            body["max_timeout_seconds"] = max_timeout_seconds
        self.info = to_info(
            await _call(self._client.sandboxes.update, self.sandbox_id, body)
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


def _wrap(client: Any, info: SandboxInfo) -> Union["Sandbox", AgentSandbox]:
    """An ``AgentSandbox`` when the record carries an ``agent``, else a bare ``Sandbox``.

    Read from the record: no extra request.
    """
    bare = Sandbox(client, info)
    return AgentSandbox(client, bare) if info.agent else bare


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

    async def next_items(self) -> List[Union[Sandbox, AgentSandbox]]:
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
            _wrap(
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

    async def __aiter__(self) -> AsyncIterator[Union[Sandbox, AgentSandbox]]:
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


async def _delete(client: Any, sandbox_id: str) -> bool:
    try:
        await _call(client.sandboxes.delete, sandbox_id)
        return True
    except NotFoundError:
        return False
