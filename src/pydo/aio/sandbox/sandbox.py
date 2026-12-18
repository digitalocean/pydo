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
from datetime import datetime
from typing import Any, AsyncIterator, Dict, List, Mapping, Optional, Sequence

from pydo.sandbox import _metrics as _m
from pydo.sandbox import _snapshots as _snap
from pydo.sandbox import types as _t
from pydo.sandbox._connection import resolve
from pydo.sandbox._hybrid import by_id_or_self
from pydo.sandbox.sandbox import give_up_error, note_kill_failure, pick_named
from pydo.sandbox._metrics import Metric

from ._transport import call as _call
from .commands import Commands
from .exec import Exec
from .files import Files
from .ingress import PreviewUrl, expose as _expose
from .snapshots import Snapshot, _create as _create_snapshot
from pydo.sandbox.errors import (
    AlreadyExistsError,
    NotFoundError,
    SandboxError,
    SandboxTimeoutError,
)
from pydo.sandbox.types import (
    ForkError,
    ForkResult,
    SandboxInfo,
    SandboxState,
    check_name,
    create_body,
    is_sandbox_id,
    list_params,
    require_id,
    state_filter,
    to_info,
)


def _make_client(
    token: Optional[str],
    api_url: Optional[str],
) -> Any:
    from pydo.aio import Client  # pylint: disable=import-outside-toplevel

    resolved, url = resolve(token, api_url)
    client = Client(resolved, endpoint=url)
    # Kept so a fork can open its own connection: it must outlive this one.
    client._sandbox_conn = (resolved, url)
    return client


class Sandbox:
    """A DigitalOcean Sandbox (async).

    Create one with :meth:`create`, or find one with :meth:`get`,
    :meth:`connect` or :meth:`list`. Use ``async with`` to delete it at the end
    of the block, or call :meth:`close` when you are done with it.
    """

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
        #: True when :meth:`create` or :meth:`get_or_create` started this sandbox,
        #: False when it already existed.
        self.created = False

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
    def name(self) -> Optional[str]:
        return self.info.name

    @property
    def labels(self) -> Dict[str, str]:
        return self.info.labels

    @classmethod
    async def create(
        cls,
        *,
        template: Optional[str] = None,
        size: Optional[str] = None,
        allow_internet_access: Optional[bool] = None,
        env_vars: Optional[Mapping[str, str]] = None,
        restore_from_snapshot_id: Optional[str] = None,
        network: Optional[Mapping[str, Any]] = None,
        mounts: Optional[Sequence[Mapping[str, Any]]] = None,
        workspace_id: Optional[str] = None,
        ingress_ports: Optional[Sequence[int]] = None,
        name: Optional[str] = None,
        labels: Optional[Mapping[str, str]] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> "Sandbox":
        """Creates a sandbox. Returns once it is running. See :meth:`pydo.sandbox.Sandbox.create`."""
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
            name,
            labels,
        )
        client = _make_client(token, api_url)
        try:
            sandbox = cls(client, to_info(await _call(client.sandboxes.create, body)))
        except BaseException:
            await client.close()
            raise
        sandbox.created = True
        return sandbox

    @classmethod
    async def get_or_create(
        cls,
        *,
        name: str,
        template: Optional[str] = None,
        size: Optional[str] = None,
        allow_internet_access: Optional[bool] = None,
        env_vars: Optional[Mapping[str, str]] = None,
        restore_from_snapshot_id: Optional[str] = None,
        network: Optional[Mapping[str, Any]] = None,
        mounts: Optional[Sequence[Mapping[str, Any]]] = None,
        workspace_id: Optional[str] = None,
        ingress_ports: Optional[Sequence[int]] = None,
        labels: Optional[Mapping[str, str]] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> "Sandbox":
        """Returns the live sandbox named ``name``, creating it if there is none.

        See :meth:`pydo.sandbox.Sandbox.get_or_create`.
        """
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
            check_name(name, "Sandbox.get_or_create"),
            labels,
        )
        client = _make_client(token, api_url)
        try:
            return await _get_or_create(cls, client, body)
        except BaseException:
            await client.close()
            raise

    @classmethod
    async def get(
        cls,
        name_or_id: str,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> "Sandbox":
        """Fetches a sandbox by id, or by name. See :meth:`pydo.sandbox.Sandbox.get`."""
        require_id(name_or_id)
        client = _make_client(token, api_url)
        try:
            return cls(client, await _lookup(client, name_or_id))
        except BaseException:
            await client.close()
            raise

    @classmethod
    async def connect(
        cls,
        sandbox_id: str,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> "Sandbox":
        """Fetches a sandbox as :meth:`get` does and resumes it if it is paused."""
        sandbox = await cls.get(sandbox_id, token=token, api_url=api_url)
        if sandbox.state == _t.PAUSED:
            await sandbox.resume()
        return sandbox

    @classmethod
    def list(
        cls,
        *,
        state: Optional[SandboxState] = None,
        labels: Optional[Mapping[str, str]] = None,
        name: Optional[str] = None,
        template: Optional[str] = None,
        limit: Optional[int] = None,
        next_token: Optional[str] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> "SandboxPaginator":
        """Lists the team's sandboxes. ``async for`` over it, or await :meth:`SandboxPaginator.next_items`.

        The filters are those of :meth:`pydo.sandbox.Sandbox.list`.
        """
        params = list_params(name, labels, template)
        return SandboxPaginator(
            _make_client(token, api_url),
            state=state_filter(state),
            limit=limit,
            next_token=next_token,
            params=params,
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

    async def rollback(self, snapshot_id: str) -> SandboxInfo:
        """Restores this sandbox to one of its own ``COMPLETE`` snapshots.

        It keeps its id and is running when this returns. Running commands end
        and in-flight file transfers are cancelled. A sandbox with a workspace
        cannot be rolled back.
        """
        if not snapshot_id or not str(snapshot_id).strip():
            raise SandboxError("Sandbox.rollback: `snapshot_id` is required")
        self.info = to_info(
            await _call(
                self._client.sandboxes.post_rollback,
                self.sandbox_id,
                {"snapshot_id": snapshot_id},
            )
        )
        return self.info

    async def fork(self, count: int = 1) -> List[ForkResult]:
        """Starts ``count`` (1 to 4, default 1) new sandboxes from the current state of this one.

        The source must be running or paused. The results come back in order:
        check each ``error``, because one fork can fail while the others start.
        Every fork starts from one snapshot that you own: delete it when you no
        longer need it, it counts against your snapshot quota. A retry creates
        new forks. Each started fork has its own connection, so it outlives this
        sandbox's.
        """
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 4:
            raise SandboxError(
                "Sandbox.fork: `count` must be a whole number from 1 to 4"
            )
        body = await _call(
            self._client.sandboxes.post_fork, self.sandbox_id, {"count": count}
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
        params: Optional[Mapping[str, Any]] = None,
    ) -> None:
        self._client = client
        self._state = state
        self._limit = limit
        self._token = next_token or None
        self._started = False
        # The page token does not carry the filters: every page sends them again.
        self._params = dict(params or {})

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
        filters = {"params": dict(self._params)} if self._params else {}
        res = await _call(
            self._client.sandboxes.list,
            page_size=self._limit,
            page_token=self._token,
            state=self._state,
            **filters,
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


async def _delete(client: Any, sandbox_id: str) -> bool:
    try:
        await _call(client.sandboxes.delete, sandbox_id)
        return True
    except NotFoundError:
        return False


async def _lookup(client: Any, name_or_id: str) -> SandboxInfo:
    """Reads a sandbox by id, or lists by name when the value is not in UUID form."""
    if is_sandbox_id(name_or_id):
        return to_info(await _call(client.sandboxes.get, name_or_id))
    res = await _call(
        client.sandboxes.list,
        page_size=2,
        state=None,
        params=list_params(name_or_id, None, None),
    )
    return pick_named(res, name_or_id)


async def _wait_for_holder(client: Any, sandbox_id: str) -> Optional[SandboxInfo]:
    """Polls the sandbox holding a name until it is running or paused.

    ``None`` when it is gone or will not start, so the create can be tried again.
    """
    deadline = time.monotonic() + _t.HOLDER_WAIT_TIMEOUT
    while True:
        try:
            info = to_info(await _call(client.sandboxes.get, sandbox_id))
        except NotFoundError:
            return None
        if info.state in (_t.RUNNING, _t.PAUSED):
            return info
        if info.state != _t.CREATING:
            return None
        if time.monotonic() >= deadline:
            raise SandboxTimeoutError(
                "sandbox %s, which holds the name, was not running in time "
                "(last state %s)" % (sandbox_id, info.state)
            )
        await asyncio.sleep(_t.HOLDER_POLL_INTERVAL)


async def _get_or_create(cls: Any, client: Any, body: dict) -> Any:
    last: Optional[AlreadyExistsError] = None
    for _ in range(_t.GET_OR_CREATE_ATTEMPTS):
        try:
            info = to_info(await _call(client.sandboxes.create, body))
        except AlreadyExistsError as err:
            if not err.sandbox_id:
                raise
            last = err
            held = await _wait_for_holder(client, err.sandbox_id)
            if held is not None:
                return cls(client, held)
            continue
        sandbox = cls(client, info)
        sandbox.created = True
        return sandbox
    raise give_up_error(body, last) from last
