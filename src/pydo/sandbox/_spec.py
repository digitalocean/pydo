# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""The helper types the Agent Sandbox spec names, shared by the sync and async SDK.

``Permissions``, ``Bash``, ``Secret``, ``Email``, ``Slack``, ``Image`` and the
egress forms shape what ``Sandbox.create`` takes. The ones that need a backend
that does not exist yet raise :class:`~pydo.sandbox.UnsupportedError` before any
request.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .errors import SandboxError, UnsupportedError

# -- permissions ----------------------------------------------------------


@dataclass(frozen=True)
class Bash:
    """A rule for the ``bash`` tool that matches the command against a glob: ``Bash("git *")``."""

    pattern: str

    def __post_init__(self) -> None:
        if not isinstance(self.pattern, str) or not self.pattern.strip():
            raise SandboxError("Bash: the pattern must not be empty")


#: A tool name such as ``"file.read"``, a :class:`Bash` rule, or a manifest rule such as ``{"tool": "bash"}``.
ToolRule = Union[str, Bash, Mapping[str, Any]]

_ACTIONS = ("allow", "ask", "deny")


@dataclass
class Permissions:
    """What an agent may do: a default, and rules that allow, ask or deny a tool.

    The platform takes the last matching rule, so the rules go out as allow,
    then ask, then deny: a deny always beats an allow.

    .. code-block:: python

        Permissions(default="ask", allow=[Bash("git *"), "file.read"], deny=[Bash("rm -rf *")])
    """

    #: What a call that matches no rule gets. The platform defaults to ``"ask"``.
    default: Optional[str] = None
    allow: Sequence[ToolRule] = ()
    ask: Sequence[ToolRule] = ()
    deny: Sequence[ToolRule] = ()

    def __post_init__(self) -> None:
        if self.default is not None and self.default not in _ACTIONS:
            raise SandboxError(
                'Permissions: `default` must be "allow", "ask" or "deny"'
            )

    def to_manifest(self) -> Dict[str, Any]:
        """The manifest ``permissions`` block."""
        rules: List[Dict[str, Any]] = []
        for action in _ACTIONS:
            for rule in getattr(self, action):
                rules.append({**_rule(rule, action), "action": action})
        out: Dict[str, Any] = {}
        if self.default:
            out["default"] = self.default
        if rules:
            out["rules"] = rules
        return out


def _rule(rule: ToolRule, action: str) -> Dict[str, Any]:
    if isinstance(rule, Bash):
        return {"tool": "bash", "match": {"command": rule.pattern}}
    if isinstance(rule, str):
        rule = {"tool": rule}
    if not isinstance(rule, Mapping) or not str(rule.get("tool") or "").strip():
        raise SandboxError("Permissions: a %s rule needs a tool name" % action)
    return dict(rule)


def permissions_to_manifest(value: Union[Permissions, Mapping[str, Any]]) -> Any:
    """``Permissions``, or a manifest-shaped mapping, as the manifest block."""
    return value.to_manifest() if isinstance(value, Permissions) else dict(value)


# -- secrets and egress ---------------------------------------------------


@dataclass(frozen=True)
class Secret:
    """A credential.

    ``Secret(value)`` is the same as passing the string: it becomes an
    environment variable in the sandbox. ``hosts`` or ``url`` would bind it to
    destinations so the agent never sees it, which this SDK cannot send yet:
    those raise :class:`~pydo.sandbox.UnsupportedError`.
    """

    value: str
    hosts: Optional[Sequence[str]] = None
    url: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not self.value:
            raise SandboxError("Secret: the value must not be empty")


def secrets_to_env(
    secrets: Mapping[str, Union[str, Secret]], where: str
) -> Dict[str, str]:
    """Secrets as plain name/value pairs. A secret bound to hosts is refused."""
    out: Dict[str, str] = {}
    for name, secret in secrets.items():
        if isinstance(secret, Secret):
            if secret.hosts or secret.url:
                raise UnsupportedError(
                    "%s: a secret bound to hosts (`%s`) is not supported by this SDK yet; "
                    "pass its value as a plain secret" % (where, name)
                )
            out[name] = secret.value
        elif isinstance(secret, str):
            out[name] = secret
        else:
            raise SandboxError(
                "%s: secret `%s` must be a string or a Secret" % (where, name)
            )
    return out


#: Where the sandbox may connect: a host list (an empty list blocks everything),
#: ``"none"``, ``"unrestricted"``, or ``{"allow_hosts": [...], "allow_ips": [...]}``.
Egress = Union[Sequence[str], str, Mapping[str, Sequence[str]]]


def egress_to_manifest(egress: Egress, where: str) -> Any:
    """The manifest ``egress`` value."""
    if isinstance(egress, str):
        if egress in ("none", "unrestricted"):
            return egress
    elif isinstance(egress, Mapping):
        hosts, ips = _hosts_and_ips(egress, where)
        out: Dict[str, Any] = {}
        if hosts is not None:
            out["allow_hosts"] = _check_hosts(hosts, where)
        if ips is not None:
            out["allow_ips"] = _check_hosts(ips, where)
        return out
    elif isinstance(egress, (list, tuple)):
        return _check_hosts(egress, where)
    raise SandboxError(
        '%s: egress must be a host list, "none", "unrestricted" or '
        '{"allow_hosts": [...], "allow_ips": [...]}' % where
    )


def _hosts_and_ips(egress: Mapping[str, Any], where: str) -> Tuple[Any, Any]:
    if "allow" in egress and "allow_hosts" in egress:
        raise SandboxError(
            "%s: egress takes `allow` or `allow_hosts`, not both" % where
        )
    hosts = egress.get("allow_hosts", egress.get("allow"))
    ips = egress.get("allow_ips")
    if hosts is None and ips is None:
        raise SandboxError("%s: egress needs `allow_hosts` or `allow_ips`" % where)
    return hosts, ips


def egress_to_internet_access(egress: Egress, where: str) -> bool:
    """A bare sandbox only has all-or-nothing egress: resolves ``allow_internet_access``."""
    if egress == "none" or (isinstance(egress, (list, tuple)) and not egress):
        return False
    if egress == "unrestricted":
        return True
    raise UnsupportedError(
        '%s: a bare sandbox supports egress "none", "unrestricted" or an empty list only, '
        "because the sandbox API has no host allowlist. "
        "Create it with an agent for host allowlists." % where
    )


def _check_hosts(items: Sequence[Any], where: str) -> List[str]:
    if isinstance(items, str) or any(
        not isinstance(h, str) or not h.strip() for h in items
    ):
        raise SandboxError("%s: egress hosts must be non-empty strings" % where)
    return list(items)


# -- trigger outputs ------------------------------------------------------


@dataclass(frozen=True)
class Email:
    """Deliver a trigger's result by email: ``output=Email("me@example.com")``."""

    address: str

    def __post_init__(self) -> None:
        if not isinstance(self.address, str) or not self.address.strip():
            raise SandboxError("Email: the address must not be empty")


@dataclass(frozen=True)
class Slack:
    """Deliver a trigger's result to Slack through an incoming webhook URL: ``output=Slack(url)``."""

    webhook_url: str

    def __post_init__(self) -> None:
        if not isinstance(self.webhook_url, str) or not self.webhook_url.strip():
            raise SandboxError("Slack: the webhook URL must not be empty")


# -- images ---------------------------------------------------------------

_ENVIRONMENTS = ("coding", "interpreter", "browser", "app-builder", "desktop")


@dataclass(frozen=True)
class ImageBase:
    """What a sandbox boots from. ``Image`` in :mod:`pydo.sandbox` and :mod:`pydo.aio.sandbox` adds ``build`` and ``list``.

    ``Image.coding()`` is the default ready-made environment, ``Image.from_registry(ref)``
    a registry image you can ``build(name)`` into a named template, and a name is
    ``Sandbox.create(image="acme/tools")``.

    Only those two work today. The builder calls (``apt_install``, ``pip_install``,
    ``run``, ``with_harness``) and the ``ubuntu``, ``from_dockerfile`` and other
    ready-made sources describe an image that nothing can build yet: they are
    accepted so the code reads the same, and creating or building with them raises
    :class:`~pydo.sandbox.UnsupportedError`.
    """

    #: ``environment``, ``named``, ``registry``, ``ubuntu`` or ``dockerfile``.
    kind: str
    #: The environment, template name, registry reference, Ubuntu version or Dockerfile path.
    ref: str
    #: The builder steps, in order, such as ``apt-install ffmpeg``.
    steps: Tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def coding(cls):
        """The default environment, with the coding toolchain."""
        return cls("environment", "coding")

    @classmethod
    def interpreter(cls):
        return cls("environment", "interpreter")

    @classmethod
    def browser(cls):
        return cls("environment", "browser")

    @classmethod
    def app_builder(cls):
        return cls("environment", "app-builder")

    @classmethod
    def desktop(cls):
        return cls("environment", "desktop")

    @classmethod
    def from_environment(cls, name: str):
        if name not in _ENVIRONMENTS:
            raise SandboxError(
                'Image.from_environment: unknown environment "%s" (%s)'
                % (name, ", ".join(_ENVIRONMENTS))
            )
        return cls("environment", name)

    @classmethod
    def ubuntu(cls, version: str):
        return cls("ubuntu", version)

    @classmethod
    def from_registry(cls, ref: str):
        """An OCI image in a public registry or DigitalOcean Container Registry. Pin the digest."""
        if not ref or not str(ref).strip():
            raise SandboxError("Image.from_registry: the reference must not be empty")
        return cls("registry", ref)

    @classmethod
    def from_dockerfile(cls, path: str):
        return cls("dockerfile", path)

    @classmethod
    def named(cls, name: str):
        """An image you already saved under a name. The same as passing the name string."""
        if not name or not str(name).strip():
            raise SandboxError("Image.named: the name must not be empty")
        return cls("named", name)

    def apt_install(self, *packages: str):
        return self._step("apt-install", packages)

    def pip_install(self, *packages: str):
        return self._step("pip-install", packages)

    def run(self, command: str):
        return self._step("run", (command,))

    def with_harness(self, harness: str):
        return self._step("with-harness", (harness,))

    def _step(self, name: str, args: Sequence[str]):
        if not args or any(not a or not str(a).strip() for a in args):
            raise SandboxError(
                "Image.%s: pass at least one non-empty argument"
                % name.replace("-", "_")
            )
        step = "%s %s" % (name, " ".join(args))
        return type(self)(self.kind, self.ref, (*self.steps, step))

    def resolve(self, where: str) -> Optional[str]:
        """The template name to create from. ``None`` means the default (coding) template."""
        if self.steps:
            raise UnsupportedError(
                "%s: an image with builder steps (%s) needs the image builder, which is not built yet"
                % (where, self.steps[0])
            )
        if self.kind == "named":
            return self.ref
        if self.kind == "environment":
            if self.ref == "coding":
                return None
            raise UnsupportedError(
                '%s: the "%s" environment does not exist yet. Only "coding" does'
                % (where, self.ref)
            )
        if self.kind == "registry":
            raise UnsupportedError(
                '%s: a registry image has to be built first: `image.build("name")`, '
                "then pass the name as `image`" % where
            )
        raise UnsupportedError(
            "%s: Image.%s needs the image builder, which is not built yet"
            % (where, "ubuntu" if self.kind == "ubuntu" else "from_dockerfile")
        )

    def check_buildable(self) -> None:
        """Raises unless this is ``Image.from_registry(ref)`` with no builder steps."""
        if self.kind != "registry" or self.steps:
            raise UnsupportedError(
                "Image.build: only Image.from_registry(ref) with no builder steps can build today"
            )


def resolve_image(
    image: Union[str, ImageBase, None], environment: Optional[str], where: str
) -> Optional[str]:
    """``image`` (a name or an ``Image``) or ``environment`` as a template name. ``None`` means the default template."""
    if image is not None and environment is not None:
        raise SandboxError("%s: pass `image` or `environment`, not both" % where)
    if environment is not None:
        return ImageBase.from_environment(environment).resolve(where)
    if image is None:
        return None
    if isinstance(image, ImageBase):
        return image.resolve(where)
    if not isinstance(image, str) or not image.strip():
        raise SandboxError("%s: `image` must be an Image or a non-empty name" % where)
    return image


# -- streamed exec --------------------------------------------------------


@dataclass(frozen=True)
class StreamChunk:
    """One piece of output from a streamed command."""

    #: ``"stdout"`` or ``"stderr"``.
    stream: str
    text: str


# -- create options -------------------------------------------------------

#: The create options the spec names that no API takes yet. Passing one raises
#: :class:`~pydo.sandbox.UnsupportedError` before any request, so a call never
#: quietly ignores a setting.
NOT_BUILT = {
    "cpu": "custom sizes are not built (use `size`)",
    "memory_gb": "custom sizes are not built (use `size`)",
    "timeout": "a maximum lifetime is not built",
    "idle_timeout": "an idle timeout cannot be set at create",
    "on_idle": "an idle action cannot be set at create",
    "metadata": "metadata is not built",
    "labels": "labels are not built",
    "workspace": "workspaces are not built into Sandbox.create",
    "profile": "profiles are not built",
    "signals": "Signals are not built",
    "mounts": "bucket mounts are not built",
    "gpu": "GPU sandboxes are not built",
    "managed": "there is no managed flag: pass `agent` to run a managed agent",
}


class UnsupportedOptionError(UnsupportedError, TypeError):
    """An option nothing can honor yet. Also a ``TypeError``, as an unknown keyword was before the spec named it."""


def refuse_not_built(opts: Mapping[str, Any], where: str) -> None:
    """Raises for any create option the spec names that nothing can honor yet."""
    for key, why in NOT_BUILT.items():
        if opts.get(key) is not None:
            raise UnsupportedOptionError(
                "%s: `%s` is not supported yet: %s" % (where, key, why)
            )


def refuse_unknown(opts: Mapping[str, Any], where: str) -> None:
    """Raises :class:`UnsupportedOptionError` for a spec option, else ``TypeError`` for any other keyword."""
    refuse_not_built(opts, where)
    if opts:
        raise TypeError(
            "%s() got an unexpected keyword argument '%s'" % (where, next(iter(opts)))
        )
