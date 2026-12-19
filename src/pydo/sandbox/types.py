# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Types shared by the sync and async Sandbox SDK."""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional, Sequence
from urllib.parse import quote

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

#: Create attempts ``get_or_create`` makes before it gives up.
GET_OR_CREATE_ATTEMPTS = 3

#: Seconds ``get_or_create`` waits for the sandbox holding the name to be running
#: or paused, and how often it reads it meanwhile. Same as ``wait_until_running``.
HOLDER_WAIT_TIMEOUT = 120.0
HOLDER_POLL_INTERVAL = 1.0

# TODO(MSANDBOX-934): the ticket's examples filter with ``state=running`` while the
# API takes ``SANDBOX_STATE_RUNNING``. Friendly values are mapped here until the
# wire format is settled; anything else is sent as given.
_FRIENDLY_STATES = {
    "running": RUNNING,
    "paused": PAUSED,
    "creating": CREATING,
}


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
    #: The name given at create, unique among the team's live sandboxes, if any.
    name: Optional[str] = None
    #: Key-value labels given at create.
    labels: Dict[str, str] = field(default_factory=dict)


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
    return SandboxInfo(
        sandbox_id=raw["sandbox_id"],
        template=raw.get("template") or "",
        state=raw.get("state") or "SANDBOX_STATE_UNSPECIFIED",
        size_slug=raw.get("size_slug"),
        created_at=_parse_time(created) if created else None,
        restored_from_snapshot_id=raw.get("restored_from_snapshot_id"),
        workspace_id=raw.get("workspace_id"),
        name=raw.get("name") or None,
        labels=dict(raw.get("labels") or {}),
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
    name: Optional[str] = None,
    labels: Optional[Mapping[str, str]] = None,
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
    if name is not None:
        body["name"] = check_name(name, "Sandbox.create")
    if labels:
        body["labels"] = _labels_body(labels)
    return body


_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,62}[A-Za-z0-9])?$")
_LABEL_KEY = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,61}[A-Za-z0-9])?$")
_UUID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
_MAX_LABELS = 50
_MAX_LABEL_VALUE = 255


def is_sandbox_id(value: str) -> bool:
    """True when ``value`` has the UUID form of a sandbox id. A name never does."""
    return bool(_UUID.fullmatch(str(value)))


def check_name(name: str, where: str) -> str:
    """Checks a sandbox name: 1 to 64 letters, digits, ``-``, ``.`` and ``_``.

    It starts and ends with a letter or digit and is never in UUID form, so
    ``Sandbox.get`` can tell a name from an id.
    """
    if not isinstance(name, str) or not _NAME.fullmatch(name) or is_sandbox_id(name):
        raise SandboxError(
            "%s: `name` must be 1 to 64 letters, digits, '-', '.' or '_', start and "
            "end with a letter or digit, and not look like a sandbox id" % where
        )
    return name


def _check_label(key: Any, value: Any, where: str) -> None:
    if not isinstance(key, str) or not _LABEL_KEY.fullmatch(key):
        raise SandboxError(
            "%s: label key %r must be 1 to 63 letters, digits, '-', '.' or '_', "
            "starting and ending with a letter or digit" % (where, key)
        )
    # TODO(MSANDBOX-934): keys under a reserved prefix (``do.`` in the plan, ``do:``
    # in the ticket) are refused by the server. Check them here once it is settled.
    if not isinstance(value, str) or len(value) > _MAX_LABEL_VALUE:
        raise SandboxError(
            "%s: the value of label %r must be a string of at most %d characters"
            % (where, key, _MAX_LABEL_VALUE)
        )
    if any(unicodedata.category(c) == "Cc" for c in value):
        raise SandboxError(
            "%s: the value of label %r must not contain control characters"
            % (where, key)
        )


def _labels_body(labels: Mapping[str, str]) -> dict:
    if len(labels) > _MAX_LABELS:
        raise SandboxError("Sandbox.create: at most %d `labels`" % _MAX_LABELS)
    for key, value in labels.items():
        _check_label(key, value, "Sandbox.create")
    return dict(labels)


def state_filter(state: Optional[SandboxState]) -> Optional[SandboxState]:
    """The wire value for a ``state`` filter. ``running`` and the like are mapped."""
    if state is None:
        return None
    return _FRIENDLY_STATES.get(str(state).lower(), state)


def list_params(
    name: Optional[str],
    labels: Optional[Mapping[str, str]],
    template: Optional[str],
) -> Dict[str, Any]:
    """Query parameters for the list filters the generated operation does not know.

    Labels become repeated ``label=key:value``. Values are quoted here because the
    pipeline adds extra parameters as given.
    """
    params: Dict[str, Any] = {}
    if name is not None:
        if not str(name).strip():
            raise SandboxError("Sandbox.list: `name` must not be empty")
        params["name"] = quote(str(name), safe="")
    if labels:
        pairs: List[str] = []
        for key, value in labels.items():
            _check_label(key, value, "Sandbox.list")
            pairs.append(quote("%s:%s" % (key, value), safe=""))
        params["label"] = pairs
    if template is not None:
        if not str(template).strip():
            raise SandboxError("Sandbox.list: `template` must not be empty")
        params["template"] = quote(str(template), safe="")
    return params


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
