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
import uuid
from datetime import datetime
from typing import Any, Iterator, List, Mapping, Optional, Sequence, Union, overload

from . import _agent
from . import _exec as _e
from . import _metrics as _m
from . import types as _t
from ._agent import Agent, Manifest, WebhookTrigger
from ._connection import resolve
from ._metrics import Metric
from ._hybrid import by_id_or_self
from ._spec import (
    Egress,
    ImageBase,
    Secret,
    egress_to_internet_access,
    refuse_unknown,
    resolve_image,
    secrets_to_env,
)
from ._transport import call as _call
from .agent_sandbox import AgentSandbox
from .commands import Commands
from .exec import Exec, ExecStream
from .files import Files
from .ingress import PreviewUrl, expose as _expose
from . import _snapshots as _snap
from .errors import (
    NotFoundError,
    SandboxError,
    SandboxTimeoutError,
    UnsupportedError,
    via_harness,
)
from .snapshots import Snapshot, _create as _create_snapshot
from .triggers import create_trigger
from .types import (
    ForkError,
    ForkResult,
    SandboxInfo,
    SandboxState,
    create_body,
    require_id,
    to_info,
)

#: What ``Sandbox.get`` and ``Sandbox.list`` take as ``kind``.
_KINDS = ("sandbox", "session")


def _make_client(
    token: Optional[str],
    api_url: Optional[str],
) -> Any:
    from pydo import Client  # pylint: disable=import-outside-toplevel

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
    """A DigitalOcean Sandbox.

    Create one with :meth:`create`, or find one with :meth:`get`,
    :meth:`connect` or :meth:`list`. Use it as a context manager to delete it
    at the end of the block.
    """

    #: Tells this apart from an ``AgentSandbox``, which has ``kind == "session"``.
    kind = "sandbox"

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

    # -- constructors --------------------------------------------------

    @property
    def agent(self) -> _NoAgent:
        """A bare sandbox has no agent: reading this is fine, but any use raises
        :class:`~pydo.sandbox.UnsupportedError`. Create the sandbox with ``agent``
        or ``manifest`` to get an :class:`~pydo.sandbox.AgentSandbox`.
        """
        return _NoAgent()

    @overload
    @classmethod
    def create(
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
    def create(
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
        idempotency_key: Optional[str] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> AgentSandbox: ...

    @classmethod
    def create(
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
        """Creates a sandbox. Returns once it is running.

        Without ``agent`` or ``manifest`` it returns a bare :class:`Sandbox`. With one it
        creates the sandbox with that agent running in it (the same ``POST /v2/sandboxes``,
        with an ``agent`` object) and returns an :class:`~pydo.sandbox.AgentSandbox`. The
        template defaults to the one that carries the agent, such as ``coding-claude-code``.

        :keyword template: The template to create the sandbox from. Defaults to ``coding-base``,
            or ``coding-<harness>`` with an agent.
        :keyword size: A size slug. Defaults to ``mars-2vcpu-4gb``.
        :keyword allow_internet_access: ``False`` limits egress to the platform
            file-transfer host. Defaults to unrestricted.
        :keyword env_vars: Environment variables for the sandbox. The values are secrets.
        :keyword image: What to boot from: an ``Image`` or a saved template name. The same as ``template``.
        :keyword environment: A ready-made environment by name. Only ``"coding"`` exists.
        :keyword egress: ``"none"``, ``[]`` or ``"unrestricted"``. A bare sandbox has
            no host allowlist; an agent takes a host list or ``{"allow_hosts": [...], "allow_ips": [...]}``,
            sent as ``network``.
        :keyword secrets: Credentials as environment variables. With an agent they go in
            ``agent.secrets``, and ``Secret(value, url=...)`` binds one to a URL. A ``Secret`` bound to ``hosts`` is refused.
        :keyword restore_from_snapshot_id: Start from a ``COMPLETE`` snapshot of your
            team. ``size`` must match the snapshot's source sandbox (pass it if the
            source did not use the default) and ``env_vars`` must be empty. Not with an agent.
        :keyword network: Create-time egress: a mapping with ``allow_hosts`` (such as
            ``api.github.com`` or ``*.example.com``), ``allow_ips`` (exact addresses),
            ``vpc_uuid`` and ``subnet_uuid``. At least one of the first three is
            required and it cannot be combined with ``allow_internet_access=False`` or ``egress``.
        :keyword mounts: Spaces or S3 buckets mounted with FUSE before create returns.
            A list of up to 8 mappings with ``path`` (a plain absolute path below
            ``/workspace``), ``bucket`` (the name only), ``endpoint`` (an ``https://``
            URL), ``access_key`` and ``secret_key``, and optionally ``prefix`` and
            ``read_only``. The keys are used for the mount only and are never
            returned. Cannot be combined with ``restore_from_snapshot_id`` or an agent.
        :keyword workspace_id: Attach a persistent workspace (see
            :class:`~pydo.sandbox.Workspace`) at ``/workspace``. It must be available.
            Cannot be combined with ``restore_from_snapshot_id`` or ``mounts``.
        :keyword ingress_ports: Guest ports the sandbox may publish as preview URLs, for
            :meth:`expose`. At most 5, each from 1024 to 65535, no duplicates. Leave it out for
            the defaults (8642, 8080, 9090, 8000, 9000); a list replaces them. Fixed for the
            life of the sandbox. The ``openhands`` template publishes none.
        :keyword agent: The agent to run: an :class:`~pydo.sandbox.Agent`. ``Agent.env`` joins ``env_vars``.
        :keyword manifest: The whole agent spec, as YAML text (needs PyYAML) or a mapping. Not with
            ``agent``, and none of the other create options go with it. Its keys are split into the
            ``agent`` object (``harness``, ``model``, ``permissions``, ``secrets``, ``system_prompt``,
            ``skills``, ``tools``, ``framework``, ``inputs``, ``runtime_config``, ``openai_session_id``)
            and the create fields (``template``, ``size``, ``env`` or ``env_vars``, ``egress``,
            ``network``, ``allow_internet_access``, ``workspace_id``, ``ingress_ports``). Any other key
            raises :class:`~pydo.sandbox.UnsupportedError`, naming it.
        :keyword idempotency_key: Makes a retried call safe: within 24 hours the same
            key and arguments return the first result, and the same key with
            different arguments raises :class:`~pydo.sandbox.InvalidRequestError`
            (422). Up to 255 printable ASCII characters. Defaults to a new random UUID per call, sent again on every retry of that call.
        :keyword token: An API token. Defaults to ``DIGITALOCEAN_ACCESS_TOKEN``, then ``DIGITALOCEAN_TOKEN``.
        :keyword api_url: The API origin. Defaults to ``DIGITALOCEAN_API_URL``,
            then https://api.digitalocean.com.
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
            )
            return cls._create_agent(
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
        )
        # One key per call, the same on every retry of it.
        idempotency_key = idempotency_key or str(uuid.uuid4())
        client = _make_client(token, api_url)
        try:
            return cls(
                client,
                to_info(
                    _call(
                        client.sandboxes.create, body, idempotency_key=idempotency_key
                    )
                ),
            )
        except BaseException:
            client.close()
            raise

    @classmethod
    def _create_agent(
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
                    _call(
                        client.sandboxes.create, body, idempotency_key=idempotency_key
                    )
                ),
            )
        except BaseException:
            client.close()
            raise
        box = AgentSandbox(client, bare)
        try:
            bare.wait_until_running()
        except BaseException:
            try:
                box.kill()
            except Exception:  # pylint: disable=broad-except
                pass
            client.close()
            raise
        return box

    @classmethod
    def get(
        cls,
        sandbox_id: str,
        *,
        kind: Optional[str] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> Union["Sandbox", AgentSandbox]:
        """Fetches a sandbox by id through the sandbox API and returns a bare ``Sandbox``.

        With ``kind="session"`` it returns an :class:`~pydo.sandbox.AgentSandbox` for the
        sandbox instead, the same as :meth:`get_session`. The sandbox API does not say
        whether a sandbox has an agent: ``box.agent`` calls on one without fail with 404.
        """
        _check_kind(kind, "Sandbox.get")
        if kind == "session":
            return cls.get_session(sandbox_id, token=token, api_url=api_url)
        client = _make_client(token, api_url)
        try:
            return cls(
                client, to_info(_call(client.sandboxes.get, require_id(sandbox_id)))
            )
        except BaseException:
            client.close()
            raise

    @classmethod
    def get_session(
        cls,
        session_id: str,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> AgentSandbox:
        """Fetches an agent sandbox by id (its session id is the sandbox id). Returns an :class:`~pydo.sandbox.AgentSandbox`."""
        if not session_id or not str(session_id).strip():
            raise SandboxError("`session_id` is required")
        client = _make_client(token, api_url)
        try:
            bare = cls(client, to_info(_call(client.sandboxes.get, session_id)))
            return AgentSandbox(client, bare)
        except BaseException:
            client.close()
            raise

    @classmethod
    def trigger(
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

        Describe the agent with ``agent`` or a full ``manifest``. ``cron`` (with an
        optional ``timezone``) returns the trigger record; ``webhook`` (``"github"``,
        ``"gitlab"`` or ``"custom"``) returns a :class:`~pydo.sandbox.WebhookTrigger`,
        whose ``setup.secret`` is shown only once. ``output`` is ``Email(...)`` or ``Slack(...)``.

        A trigger's sessions get no managed inference key, so the agent must bring
        its own: put it in ``agent.secrets`` (or the manifest's ``secrets``). To run
        an existing session on a schedule instead, use ``box.trigger(...)``.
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
        with _make_client(token, api_url) as client:
            return create_trigger(client, body)

    @classmethod
    def connect(
        cls,
        sandbox_id: str,
        *,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> "Sandbox":
        """Fetches a sandbox by id and resumes it if it is paused."""
        sandbox = cls.get(sandbox_id, token=token, api_url=api_url)
        if sandbox.state == _t.PAUSED:
            sandbox.resume()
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
    ) -> Union["SandboxPaginator", Iterator[AgentSandbox]]:
        """Lists the team's sandboxes.

        Iterate the result to walk every page, or call
        :meth:`SandboxPaginator.next_items` for one page at a time.

        With ``kind="session"`` it lists only the sandboxes that have an agent, through the
        Hosted Agents session list (the sandbox list does not say which they are), and
        returns an iterator of :class:`~pydo.sandbox.AgentSandbox`; ``status`` (a session
        status such as ``SESSION_STATUS_READY``) and ``search`` filter them, and ``state``,
        ``limit`` and ``next_token`` are not taken.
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

    def rollback(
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
            _call(
                self._client.sandboxes.post_rollback,
                self.sandbox_id,
                {"snapshot_id": snapshot_id},
                idempotency_key=idempotency_key,
            )
        )
        return self.info

    def fork(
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
        body = _call(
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

    def exec_stream(self, command: Any, **options: Any) -> ExecStream:
        """Runs a command and streams its output as it arrives. See :meth:`pydo.sandbox.exec.Exec.stream`."""
        return self.exec.stream(command, **options)

    def spawn(self, command: str, **options: Any) -> Any:
        """Starts a shell command (``bash -lc``) in the background and returns while it runs."""
        return self.commands.start("bash", args=["-lc", command], **options)

    @property
    def processes(self) -> Commands:
        """The background commands: ``sandbox.processes.list()``."""
        return self.commands

    def delete(self, *, purge_history: bool = False) -> bool:
        """Deletes the sandbox. The same as :meth:`kill`.

        ``purge_history`` is refused: a bare sandbox keeps no platform records to purge.
        """
        if purge_history:
            raise UnsupportedError(
                "sandbox.delete: `purge_history` is not supported: a bare sandbox has no platform records"
            )
        return self.kill()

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

    def next_items(self) -> List[Sandbox]:
        """Reads the next page."""
        if not self.has_next:
            raise SandboxError("no more sandboxes to list")
        res = _call(
            self._client.sandboxes.list,
            page_size=self._limit,
            page_token=self._token,
            state=self._state,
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


def _bare_template(
    template: Optional[str],
    image: Union[str, ImageBase, None],
    environment: Optional[str],
) -> Optional[str]:
    resolved = resolve_image(image, environment, "Sandbox.create")
    if resolved is not None and template is not None:
        raise SandboxError("Sandbox.create: pass `image` or `template`, not both")
    return resolved if resolved is not None else template


#: How a session status reads as a sandbox state, for a box built from the session list.
_SESSION_STATE = {
    "SESSION_STATUS_READY": _t.RUNNING,
    "SESSION_STATUS_DETACHED": _t.RUNNING,
    "SESSION_STATUS_UPDATING": _t.RUNNING,
    "SESSION_STATUS_PAUSED": _t.PAUSED,
    "SESSION_STATUS_PROVISIONING": _t.CREATING,
}


def _list_sessions(
    client: Any, status: Optional[str], search: Optional[str]
) -> Iterator[AgentSandbox]:
    """Walks the team's agent sessions. The yielded sandboxes share one connection: closing any of them closes it."""
    token = None
    while True:
        page = via_harness(
            client.agents.sessions.list, page_token=token, status=status, name=search
        )
        for item in (page or {}).get("sessions") or []:
            sandbox_id = item.get("sandbox_id") or item.get("session_id")
            if not sandbox_id:
                continue
            state = _SESSION_STATE.get(item.get("status"), "SANDBOX_STATE_UNSPECIFIED")
            info = to_info({"sandbox": {"sandbox_id": sandbox_id, "state": state}})
            yield AgentSandbox(client, Sandbox(client, info))
        token = (page or {}).get("next_page_token")
        if not token:
            return


def _delete(client: Any, sandbox_id: str) -> bool:
    try:
        _call(client.sandboxes.delete, sandbox_id)
        return True
    except NotFoundError:
        return False
