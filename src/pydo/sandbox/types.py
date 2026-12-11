# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Types shared by the sync and async Sandbox SDK."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping, Optional, Sequence

from .errors import SandboxError

#: ``SANDBOX_STATE_UNSPECIFIED``, ``SANDBOX_STATE_RUNNING``,
#: ``SANDBOX_STATE_PAUSED`` or ``SANDBOX_STATE_CREATING``.
SandboxState = str

RUNNING = "SANDBOX_STATE_RUNNING"
PAUSED = "SANDBOX_STATE_PAUSED"
CREATING = "SANDBOX_STATE_CREATING"

#: Template used when ``template`` is omitted.
DEFAULT_TEMPLATE = "coding-base"

#: ``size_slug`` used when ``size`` is omitted. It must be an enabled size.
DEFAULT_SIZE = "mars-2vcpu-4gb"


@dataclass
class SandboxInfo:
    """A sandbox record as the API last returned it."""

    sandbox_id: str
    template: str
    state: SandboxState
    size_slug: Optional[str] = None
    created_at: Optional[datetime] = None
    #: The snapshot the sandbox was started from, if any.
    restored_from_snapshot_id: Optional[str] = None
    #: The persistent workspace attached to the sandbox, if any.
    workspace_id: Optional[str] = None
    #: The managed agent the sandbox was created with (``harness``, ``model``,
    #: ``permissions``, ``skills``, ``tools`` and the rest), or ``None`` for a bare
    #: sandbox. The API never returns its ``secrets`` or ``runtime_config``.
    agent: Optional[Mapping[str, Any]] = None
    #: Optional lifetime of the sandbox in seconds before it is deleted.
    max_timeout_seconds: Optional[int] = None
    #: When the sandbox will be deleted, running or paused.
    expires_at: Optional[datetime] = None


@dataclass
class ForkError:
    """Why one fork did not start."""

    id: str
    message: str


@dataclass
class ForkResult:
    """The outcome of one fork: a started ``sandbox``, or the ``error`` that stopped it."""

    sandbox: Optional[Any] = None
    error: Optional[ForkError] = None
    #: The snapshot the fork started from. You own it and it counts against your
    #: snapshot quota: delete it when you no longer need it.
    snapshot_id: Optional[str] = None


def to_info(body: Any) -> SandboxInfo:
    """Builds a :class:`SandboxInfo` from the ``{"sandbox": {...}}`` response."""
    raw: Optional[Mapping[str, Any]] = (
        body.get("sandbox") if isinstance(body, dict) else None
    )
    if not raw or not raw.get("sandbox_id"):
        raise SandboxError("the API response did not include the sandbox")
    created = raw.get("created_at")
    agent = raw.get("agent")
    if isinstance(agent, Mapping):
        # Defensive: these two are never in the response, and never kept if they are.
        agent = {
            k: v for k, v in agent.items() if k not in ("secrets", "runtime_config")
        }
    else:
        agent = None
    expires = raw.get("expires_at")
    return SandboxInfo(
        sandbox_id=raw["sandbox_id"],
        template=raw.get("template") or "",
        state=raw.get("state") or "SANDBOX_STATE_UNSPECIFIED",
        size_slug=raw.get("size_slug"),
        created_at=_parse_time(created) if created else None,
        restored_from_snapshot_id=raw.get("restored_from_snapshot_id"),
        workspace_id=raw.get("workspace_id"),
        agent=agent or None,
        max_timeout_seconds=raw.get("max_timeout_seconds"),
        expires_at=_parse_time(expires) if expires else None,
    )


def _parse_time(value: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def create_body(
    template: Optional[str],
    size: Optional[str],
    allow_internet_access: Optional[bool],
    env_vars: Optional[Mapping[str, str]],
    restore_from_snapshot_id: Optional[str] = None,
    network: Optional[Mapping[str, Any]] = None,
    mounts: Optional[Sequence[Mapping[str, Any]]] = None,
    workspace_id: Optional[str] = None,
    ingress_ports: Optional[Sequence[int]] = None,
    max_timeout_seconds: Optional[int] = None,
) -> dict:
    """Validates create arguments and builds the request body."""
    restore = restore_from_snapshot_id
    if restore is not None and not str(restore).strip():
        raise SandboxError(
            "Sandbox.create: `restore_from_snapshot_id` must not be empty"
        )
    if restore is not None and env_vars:
        raise SandboxError(
            "Sandbox.create: `env_vars` must be empty when restoring: "
            "the snapshot keeps its environment"
        )
    # The API still wants a template when restoring.
    if template is None:
        template = DEFAULT_TEMPLATE
    if not str(template).strip():
        raise SandboxError("Sandbox.create: `template` must not be empty")
    body: dict = {"template": template, "size_slug": size or DEFAULT_SIZE}
    if allow_internet_access is not None:
        body["allow_internet_access"] = allow_internet_access
    if env_vars:
        body["env_vars"] = dict(env_vars)
    if restore is not None:
        body["restore_from_snapshot_id"] = restore
    if network is not None:
        body["network"] = _network_body(network, allow_internet_access)
    if mounts:
        if restore is not None:
            raise SandboxError(
                "Sandbox.create: `mounts` cannot be combined with `restore_from_snapshot_id`"
            )
        body["mounts"] = _mounts_body(mounts)
    if workspace_id is not None:
        if not str(workspace_id).strip():
            raise SandboxError("Sandbox.create: `workspace_id` must not be empty")
        if restore is not None:
            raise SandboxError(
                "Sandbox.create: `workspace_id` cannot be combined with `restore_from_snapshot_id`"
            )
        if mounts:
            raise SandboxError(
                "Sandbox.create: `workspace_id` cannot be combined with `mounts`"
            )
        body["workspace_id"] = workspace_id
    if ingress_ports:
        # Imported here: _ingress imports this module.
        from ._ingress import check_ports  # pylint: disable=import-outside-toplevel

        body["ingress_ports"] = check_ports(ingress_ports)
    if max_timeout_seconds is not None:
        body["max_timeout_seconds"] = max_timeout_seconds
    return body


_MOUNT_KEYS = ("path", "bucket", "endpoint", "access_key", "secret_key")
_MOUNT_OPTIONAL = ("prefix", "read_only")


def _mounts_body(mounts: Sequence[Mapping[str, Any]]) -> list:
    if len(mounts) > 8:
        raise SandboxError("Sandbox.create: at most 8 `mounts`")
    out = []
    for i, m in enumerate(mounts):
        where = "Sandbox.create: mounts[%d]" % i
        unknown = [k for k in m if k not in _MOUNT_KEYS + _MOUNT_OPTIONAL]
        if unknown:
            raise SandboxError(
                "%s: unsupported key %s (use %s)"
                % (where, unknown[0], ", ".join(_MOUNT_KEYS + _MOUNT_OPTIONAL))
            )
        missing = [k for k in _MOUNT_KEYS if not m.get(k)]
        if missing:
            raise SandboxError("%s: `%s` is required" % (where, missing[0]))
        path = str(m["path"])
        if not path.startswith("/workspace/") or ".." in path:
            raise SandboxError(
                "%s: `path` must be a plain absolute path below /workspace" % where
            )
        if "/" in str(m["bucket"]):
            raise SandboxError("%s: `bucket` must be a bucket name only" % where)
        if not str(m["endpoint"]).startswith("https://"):
            raise SandboxError("%s: `endpoint` must be an https:// URL" % where)
        out.append({k: m[k] for k in _MOUNT_KEYS + _MOUNT_OPTIONAL if k in m})
    return out


_NETWORK_KEYS = ("allow_hosts", "allow_ips", "vpc_uuid", "subnet_uuid")


def _network_body(
    network: Mapping[str, Any], allow_internet_access: Optional[bool]
) -> dict:
    unknown = [k for k in network if k not in _NETWORK_KEYS]
    if unknown:
        raise SandboxError(
            "Sandbox.create: unsupported `network` key %s (use %s)"
            % (unknown[0], ", ".join(_NETWORK_KEYS))
        )
    out = {k: network[k] for k in _NETWORK_KEYS if network.get(k)}
    if not (out.get("allow_hosts") or out.get("allow_ips") or out.get("vpc_uuid")):
        raise SandboxError(
            "Sandbox.create: `network` needs at least one of allow_hosts, allow_ips or vpc_uuid"
        )
    if allow_internet_access is False:
        raise SandboxError(
            "Sandbox.create: `allow_internet_access=False` cannot be combined with `network`"
        )
    for key in ("allow_hosts", "allow_ips"):
        if key in out:
            out[key] = list(out[key])
    return out


def require_id(sandbox_id: str) -> str:
    if not sandbox_id or not str(sandbox_id).strip():
        raise SandboxError("`sandbox_id` is required")
    return sandbox_id
