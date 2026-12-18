# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""DigitalOcean Sandbox SDK over ``/v2/sandboxes``.

Hand-written; preserved across ``make generate``. Every call goes through the
generated ``client.sandboxes`` operations, so auth, retries and User-Agent
match the rest of pydo.

.. code-block:: python

    from pydo.sandbox import Sandbox

    sandbox = Sandbox.create(template="coding-base")
    sandbox.pause()
    sandbox.resume()
    sandbox.kill()
"""

import logging
import time
from datetime import datetime
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence

from . import _exec as _e
from . import _metrics as _m
from . import types as _t
from ._connection import resolve
from ._hybrid import by_id_or_self
from ._metrics import Metric
from ._transport import call as _call
from .commands import Commands
from .exec import Exec
from .files import Files
from .ingress import PreviewUrl, expose as _expose
from . import _snapshots as _snap
from .errors import (
    AlreadyExistsError,
    ConflictError,
    NotFoundError,
    SandboxError,
    SandboxTimeoutError,
)
from .snapshots import Snapshot, _create as _create_snapshot
from .types import (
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
    from pydo import Client  # pylint: disable=import-outside-toplevel

    resolved, url = resolve(token, api_url)
    client = Client(resolved, endpoint=url)
    # Kept so a fork can open its own connection: it must outlive this one.
    client._sandbox_conn = (resolved, url)
    return client


class Sandbox:
    """A DigitalOcean Sandbox.

    Create one with :meth:`create`, or find one with :meth:`get`,
    :meth:`connect` or :meth:`list`. Use it as a context manager to delete it
    at the end of the block.
    """

    def __init__(self, client: Any, info: SandboxInfo) -> None:
        self._client = client
        #: The record as last returned by the API. Call :meth:`get_info` to refresh it.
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

    # -- constructors --------------------------------------------------

    @classmethod
    def create(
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
        """Creates a sandbox. Returns once it is running.

        :keyword template: The template to create the sandbox from. Defaults to ``coding-base``.
        :keyword size: A size slug. Defaults to ``mars-2vcpu-4gb``.
        :keyword allow_internet_access: ``False`` limits egress to the platform
            file-transfer host. Defaults to unrestricted.
        :keyword env_vars: Environment variables for the sandbox. The values are secrets.
        :keyword restore_from_snapshot_id: Start from a ``COMPLETE`` snapshot of your
            team. ``size`` must match the snapshot's source sandbox (pass it if the
            source did not use the default) and ``env_vars`` must be empty.
        :keyword network: Create-time egress: a mapping with ``allow_hosts`` (such as
            ``api.github.com`` or ``*.example.com``), ``allow_ips`` (exact addresses),
            ``vpc_uuid`` and ``subnet_uuid``. At least one of the first three is
            required and it cannot be combined with ``allow_internet_access=False``.
        :keyword mounts: Spaces or S3 buckets mounted with FUSE before create returns.
            A list of up to 8 mappings with ``path`` (a plain absolute path below
            ``/workspace``), ``bucket`` (the name only), ``endpoint`` (an ``https://``
            URL), ``access_key`` and ``secret_key``, and optionally ``prefix`` and
            ``read_only``. The keys are used for the mount only and are never
            returned. Cannot be combined with ``restore_from_snapshot_id``.
        :keyword workspace_id: Attach a persistent workspace (see
            :class:`~pydo.sandbox.Workspace`) at ``/workspace``. It must be available.
            Cannot be combined with ``restore_from_snapshot_id`` or ``mounts``.
        :keyword ingress_ports: Guest ports the sandbox may publish as preview URLs, for
            :meth:`expose`. At most 5, each from 1024 to 65535, no duplicates. Leave it out for
            the defaults (8642, 8080, 9090, 8000, 9000); a list replaces them. Fixed for the
            life of the sandbox. The ``openhands`` template publishes none.
        :keyword name: A name unique among your team's live sandboxes, compared
            without case: 1 to 64 letters, digits, ``-``, ``.`` and ``_``, starting and
            ending with a letter or digit, never in UUID form. A taken name raises
            :class:`~pydo.sandbox.AlreadyExistsError` with the holder's ``sandbox_id``;
            see :meth:`get_or_create`.
        :keyword labels: Up to 50 key-value labels to find the sandbox by with
            :meth:`list`. Keys are 1 to 63 letters, digits, ``-``, ``.`` and ``_``;
            values are at most 255 characters.
        :keyword token: An API token. Defaults to ``DIGITALOCEAN_ACCESS_TOKEN``.
        :keyword api_url: The API origin. Defaults to ``DIGITALOCEAN_API_URL``,
            then https://api.digitalocean.com.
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
            name,
            labels,
        )
        client = _make_client(token, api_url)
        try:
            sandbox = cls(client, to_info(_call(client.sandboxes.create, body)))
        except BaseException:
            client.close()
            raise
        sandbox.created = True
        return sandbox

    @classmethod
    def get_or_create(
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

        Safe to call from many processes at once: exactly one creates the sandbox
        and the others get it. When another call holds the name, this waits until
        that sandbox is running or paused (never returns one still being created).
        If it disappears first, the create is tried again, at most 3 times in all.
        ``sandbox.created`` tells whether this call created it.

        The name wins: an existing sandbox is returned even if its template, size or
        labels differ from the arguments. The other arguments are those of
        :meth:`create`.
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
            return _get_or_create(cls, client, body)
        except BaseException:
            client.close()
            raise

    @classmethod
    def get(
        cls,
        name_or_id: str,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> "Sandbox":
        """Fetches a sandbox by id, or by name.

        A value in UUID form is a sandbox id. Anything else is looked up as the
        name of a live sandbox; :class:`~pydo.sandbox.NotFoundError` if none has it.
        """
        require_id(name_or_id)
        client = _make_client(token, api_url)
        try:
            return cls(client, _lookup(client, name_or_id))
        except BaseException:
            client.close()
            raise

    @classmethod
    def connect(
        cls,
        sandbox_id: str,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> "Sandbox":
        """Fetches a sandbox as :meth:`get` does and resumes it if it is paused."""
        sandbox = cls.get(sandbox_id, token=token, api_url=api_url)
        if sandbox.state == _t.PAUSED:
            sandbox.resume()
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
        """Lists the team's sandboxes, newest first.

        Iterate the result to walk every page, or call
        :meth:`SandboxPaginator.next_items` for one page at a time.

        :keyword state: Only sandboxes in this state: ``running``, ``paused``,
            ``creating`` or a ``SANDBOX_STATE_*`` value.
        :keyword labels: Only sandboxes that have every one of these labels, matched
            exactly and with case.
        :keyword name: Only the sandbox with this name, compared without case.
        :keyword template: Only sandboxes created from this template.
        """
        params = list_params(name, labels, template)
        return SandboxPaginator(
            _make_client(token, api_url),
            state=state_filter(state),
            limit=limit,
            next_token=next_token,
            params=params,
        )

    # -- instance operations ------------------------------------------

    def get_info(self) -> SandboxInfo:
        """Reads the sandbox again."""
        self.info = to_info(_call(self._client.sandboxes.get, self.sandbox_id))
        return self.info

    @by_id_or_self
    def get_metrics(
        self,
        start: datetime,
        end: datetime,
        *,
        step: Optional[float] = None,
    ) -> List[Metric]:
        """Returns E2B-shaped host metrics from Insights PromQL.

        The token needs ``insights:read`` or ``monitoring:read``.

        Also callable as ``Sandbox.get_metrics(sandbox_id, start, end)`` without
        fetching the sandbox first (same dual shape as :meth:`pause` / :meth:`kill`).
        """
        return _m.get_metrics(
            self._client,
            self.sandbox_id,
            start=start,
            end=end,
            step=step,
        )

    @get_metrics.by_id
    def get_metrics(  # type: ignore[no-redef]  # pylint: disable=function-redefined
        cls,
        sandbox_id: str,
        start: datetime,
        end: datetime,
        *,
        step: Optional[float] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> List[Metric]:
        with _make_client(token, api_url) as client:
            return _m.get_metrics(
                client,
                require_id(sandbox_id),
                start=start,
                end=end,
                step=step,
            )

    def is_running(self) -> bool:
        """True when the sandbox is running right now. Reads the API."""
        return self.get_info().state == _t.RUNNING

    def rollback(self, snapshot_id: str) -> SandboxInfo:
        """Restores this sandbox to one of its own ``COMPLETE`` snapshots.

        It keeps its id and is running when this returns. Running commands end
        and in-flight file transfers are cancelled. A sandbox with a workspace
        cannot be rolled back.
        """
        if not snapshot_id or not str(snapshot_id).strip():
            raise SandboxError("Sandbox.rollback: `snapshot_id` is required")
        self.info = to_info(
            _call(
                self._client.sandboxes.post_rollback,
                self.sandbox_id,
                {"snapshot_id": snapshot_id},
            )
        )
        return self.info

    def fork(self, count: int = 1) -> List[ForkResult]:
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
        body = _call(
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

    def expose(
        self,
        port: int,
        *,
        wait: bool = True,
        timeout: float = 120.0,
        poll_interval: float = 1.0,
    ) -> PreviewUrl:
        """Returns the HTTPS preview URL of one of the sandbox's ingress ports.

        Publishes it on the first call and, by default, waits until it serves
        requests. The port must be one the sandbox published (see ``ingress_ports``
        on :meth:`create`). Your service must listen on ``0.0.0.0``. Requests to the
        URL carry a DigitalOcean token as a Bearer header. Pausing the sandbox
        suspends the URL.
        """
        return _expose(
            self._client,
            self.sandbox_id,
            port,
            wait=wait,
            timeout=timeout,
            poll_interval=poll_interval,
        )

    def resume(self) -> SandboxInfo:
        """Resumes a paused sandbox."""
        self.info = to_info(_call(self._client.sandboxes.post_resume, self.sandbox_id))
        return self.info

    @by_id_or_self
    def pause(self) -> SandboxInfo:
        """Pauses the sandbox. Resume it to use it again.

        Also callable as ``Sandbox.pause(sandbox_id)``.
        """
        self.info = to_info(_call(self._client.sandboxes.post_pause, self.sandbox_id))
        return self.info

    @pause.by_id
    def pause(  # type: ignore[no-redef]  # pylint: disable=function-redefined
        cls,
        sandbox_id: str,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> SandboxInfo:
        with _make_client(token, api_url) as client:
            return to_info(_call(client.sandboxes.post_pause, require_id(sandbox_id)))

    @by_id_or_self
    def kill(self) -> bool:
        """Deletes the sandbox. Returns ``False`` when it is already gone.

        Also callable as ``Sandbox.kill(sandbox_id)``.
        """
        return _delete(self._client, self.sandbox_id)

    @kill.by_id
    def kill(  # type: ignore[no-redef]  # pylint: disable=function-redefined
        cls,
        sandbox_id: str,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> bool:
        with _make_client(token, api_url) as client:
            return _delete(client, require_id(sandbox_id))

    def create_snapshot(
        self, *, name: Optional[str] = None, ttl: Optional[str] = None
    ) -> Snapshot:
        """Starts a snapshot of this sandbox, which must be running or paused.

        Returns as soon as the snapshot is accepted, in the ``CREATING`` state.
        Call ``snapshot.wait_until_ready()`` before relying on it. The snapshot
        shares this sandbox's connection: closing the sandbox closes it too.

        :keyword name: Optional name: 1 to 63 lowercase letters, digits and hyphens.
        :keyword ttl: How long to keep the snapshot, such as ``168h``. Defaults to the platform's.
        """
        body = _snap.create_body(name, ttl)
        return _create_snapshot(self._client, self.sandbox_id, body, False)

    def wait_until_running(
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
            time.sleep(poll_interval)
            self.get_info()

    def close(self) -> None:
        """Closes the HTTP connection. Does not delete the sandbox."""
        self._client.close()

    def shell(
        self,
        argv: Optional[_e.Command] = None,
        *,
        cwd: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
        timeout: Any = None,
        rows: Optional[int] = None,
        cols: Optional[int] = None,
        term: Optional[str] = None,
    ) -> int:
        """Opens an interactive shell on your terminal and returns its exit code.

        Needs a real terminal on stdin. With no ``argv`` you get the guest's
        default shell. The local window size is sent at the start and on every
        resize; ``rows``, ``cols`` and ``term`` override the detected values.
        A non-zero exit is returned, not raised. Sync only: there is no
        ``pydo.aio`` version.
        """
        from .shell import attach_shell  # pylint: disable=import-outside-toplevel

        return attach_shell(
            self.exec,
            argv=argv,
            cwd=cwd,
            env=env,
            timeout=timeout,
            rows=rows,
            cols=cols,
            term=term,
        )

    def __enter__(self) -> "Sandbox":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        """Deletes the sandbox and closes the connection.

        If the ``with`` body raised, a failed delete does not replace that error:
        the body's error propagates and the delete failure is logged and added
        to it as a note.
        """
        try:
            self.kill()
        except SandboxError as err:
            if exc is None:
                raise
            note_kill_failure(exc, self.sandbox_id, err)
        finally:
            self.close()


class SandboxPaginator:
    """One page at a time via :meth:`next_items`, or every sandbox by iterating."""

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

    def next_items(self) -> List[Sandbox]:
        """Reads the next page."""
        if not self.has_next:
            raise SandboxError("no more sandboxes to list")
        filters = {"params": dict(self._params)} if self._params else {}
        res = _call(
            self._client.sandboxes.list,
            page_size=self._limit,
            page_token=self._token,
            state=self._state,
            **filters,
        )
        self._started = True
        self._token = (res or {}).get("next_page_token") or None
        # Each sandbox gets its own connection, as a fork does: leaving one's
        # ``with`` block closes only that one.
        conn = getattr(self._client, "_sandbox_conn", None)
        sandboxes = [
            Sandbox(
                _make_client(*conn) if conn else self._client,
                to_info({"sandbox": item}),
            )
            for item in (res or {}).get("sandboxes") or []
        ]
        if conn and self._token is None:
            self._client.close()  # it served only the pages
        return sandboxes

    def __iter__(self) -> Iterator[Sandbox]:
        while self.has_next:
            yield from self.next_items()


_LOG = logging.getLogger("pydo.sandbox")


def note_kill_failure(exc: BaseException, sandbox_id: str, err: SandboxError) -> None:
    """Records that the sandbox was not deleted while another error propagates."""
    message = "sandbox %s was not deleted and may still be running: %s" % (
        sandbox_id,
        err,
    )
    _LOG.warning(message)
    if hasattr(exc, "add_note"):  # Python 3.11+
        exc.add_note(message)


def _delete(client: Any, sandbox_id: str) -> bool:
    try:
        _call(client.sandboxes.delete, sandbox_id)
        return True
    except NotFoundError:
        return False


def _lookup(client: Any, name_or_id: str) -> SandboxInfo:
    """Reads a sandbox by id, or lists by name when the value is not in UUID form."""
    if is_sandbox_id(name_or_id):
        return to_info(_call(client.sandboxes.get, name_or_id))
    res = _call(
        client.sandboxes.list,
        page_size=2,
        state=None,
        params=list_params(name_or_id, None, None),
    )
    return pick_named(res, name_or_id)


def pick_named(res: Any, name: str) -> SandboxInfo:
    """The one sandbox in a list-by-name response. Raises if there is none."""
    items = (res or {}).get("sandboxes") or []
    if not items:
        raise NotFoundError(
            "no live sandbox is named %r" % name, status=404, code="not_found"
        )
    if len(items) > 1:
        # TODO(MSANDBOX-934): names are unique among live sandboxes; confirm the list
        # never returns a failed or deleted one with the same name.
        raise SandboxError("more than one sandbox is named %r" % name)
    return to_info({"sandbox": items[0]})


def _wait_for_holder(client: Any, sandbox_id: str) -> Optional[SandboxInfo]:
    """Polls the sandbox holding a name until it is running or paused.

    ``None`` when it is gone or will not start, so the create can be tried again.
    """
    deadline = time.monotonic() + _t.HOLDER_WAIT_TIMEOUT
    while True:
        try:
            info = to_info(_call(client.sandboxes.get, sandbox_id))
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
        time.sleep(_t.HOLDER_POLL_INTERVAL)


def _get_or_create(cls: Any, client: Any, body: dict) -> Any:
    last: Optional[AlreadyExistsError] = None
    for _ in range(_t.GET_OR_CREATE_ATTEMPTS):
        try:
            info = to_info(_call(client.sandboxes.create, body))
        except AlreadyExistsError as err:
            if not err.sandbox_id:
                raise
            last = err
            held = _wait_for_holder(client, err.sandbox_id)
            if held is not None:
                return cls(client, held)
            continue
        sandbox = cls(client, info)
        sandbox.created = True
        return sandbox
    raise give_up_error(body, last) from last


def give_up_error(body: dict, last: Optional[AlreadyExistsError]) -> ConflictError:
    """The error ``get_or_create`` raises once every attempt met a vanishing holder."""
    return ConflictError(
        "Sandbox.get_or_create: the name %r was held by a sandbox that did not "
        "start, %d times" % (body.get("name"), _t.GET_OR_CREATE_ATTEMPTS),
        status=409,
        code="name_conflict",
        request_id=last.request_id if last else None,
    )
