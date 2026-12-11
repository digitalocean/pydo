# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""What ``Sandbox.create(agent=...)`` and ``Sandbox.trigger`` send, shared by the sync and async SDK."""

import json
import random
import re
import string
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, NamedTuple, Optional, Union

from pydo.agents.custom_models import HITLOutcome, ResolutionSource
from pydo.agents.session import AgentEvent, AgentEventType, RunResult

from ._spec import (
    Email,
    Permissions,
    Secret,
    Slack,
    UnsupportedOptionError,
    egress_to_internet_access,
    egress_to_manifest,
    permissions_to_manifest,
    resolve_image,
)
from .errors import SandboxError, UnsupportedError
from .types import create_body

#: A manifest as YAML text, or as a mapping (sent as JSON, which is valid YAML).
Manifest = Union[str, bytes, Mapping[str, Any]]

#: Harness kinds that run no agent: those are a bare sandbox, so ``Sandbox.create()`` makes them.
_NO_AGENT = ("sandbox", "none")


@dataclass(frozen=True)
class Agent:
    """The agent to run: ``Sandbox.create(agent=Agent("opencode", model="..."))``.

    .. code-block:: python

        box = Sandbox.create(agent=Agent("opencode", model="anthropic-claude-sonnet-5.5"))
    """

    #: The agent: ``opencode``, ``claude-code``, ``codex``, and so on. ``sandbox`` and ``none`` run no agent and are refused.
    harness: str
    #: The model, set as ``HARNESS_INFERENCE_MODEL`` in the agent's environment.
    model: Optional[str] = None
    #: Environment variables for the agent and its sandbox.
    env: Mapping[str, str] = field(default_factory=dict)
    #: Secrets for the agent, such as a model key. Not logged and not in the saved config.
    secrets: Mapping[str, str] = field(default_factory=dict)
    #: Tool rules: a :class:`Permissions`, or a manifest block such as ``{"default": "allow"}``.
    permissions: Union[Permissions, Mapping[str, Any], None] = None


def manifest_from_agent(
    agent: Union[Agent, Mapping[str, Any]], where: str
) -> Dict[str, Any]:
    """Builds the manifest for ``Sandbox.create(agent=...)``. Nothing is sent for a bad ``agent``."""
    if isinstance(agent, Mapping):
        try:
            agent = Agent(**agent)
        except TypeError as err:
            raise SandboxError(
                "%s: unsupported agent option (%s)" % (where, err)
            ) from err
    if not isinstance(agent, Agent):
        raise SandboxError("%s: `agent` must be an Agent" % where)
    if not isinstance(agent.harness, str) or not agent.harness.strip():
        raise SandboxError(
            "%s: `agent.harness` is required, such as `opencode`" % where
        )
    env = dict(agent.env or {})
    if agent.model is not None:
        if not str(agent.model).strip():
            raise SandboxError("%s: `agent.model` must not be empty" % where)
        if "HARNESS_INFERENCE_MODEL" in env:
            raise SandboxError(
                "%s: pass `agent.model` or `agent.env['HARNESS_INFERENCE_MODEL']`, not both"
                % where
            )
        env["HARNESS_INFERENCE_MODEL"] = agent.model
    manifest: Dict[str, Any] = {"harness": agent.harness}
    if env:
        manifest["env"] = env
    if agent.secrets:
        manifest["secrets"] = dict(agent.secrets)
    if agent.permissions:
        manifest["permissions"] = permissions_to_manifest(agent.permissions)
    return manifest


def manifest_text(manifest: Manifest) -> Union[str, bytes]:
    """The manifest as the YAML document the sessions API takes."""
    if isinstance(manifest, Mapping):
        return json.dumps(manifest)
    return manifest


def assert_agent_manifest(manifest: Manifest, where: str) -> None:
    """Refuses a manifest that names no agent, before any request.

    Reads a top-level ``harness:`` line from YAML text, as the dots SDK does.
    """
    if isinstance(manifest, bytes):
        manifest = manifest.decode("utf-8", "replace")
    if isinstance(manifest, str):
        if re.search(r"^apiVersion:", manifest, re.M):
            return  # the legacy envelope: the API reads the agent
        found = re.search(r"""^harness:\s*["']?([\w-]+)""", manifest, re.M)
        harness = found.group(1) if found else None
    else:
        harness = manifest.get("harness")
    if harness is None or str(harness) in _NO_AGENT:
        raise SandboxError(
            "%s creates an agent session, so the manifest must name an agent, such as "
            "`harness: opencode`. For a bare sandbox call Sandbox.create() with no manifest."
            % where
        )


# -- the create body ------------------------------------------------------

#: Manifest keys that are fields of the create request's ``agent`` object.
_AGENT_KEYS = (
    "harness",
    "model",
    "permissions",
    "secrets",
    "framework",
    "inputs",
    "runtime_config",
    "openai_session_id",
    "system_prompt",
    "skills",
    "tools",
)

#: Manifest keys that are fields of the create request itself.
_CREATE_KEYS = (
    "template",
    "size_slug",
    "allow_internet_access",
    "network",
    "workspace_id",
    "ingress_ports",
)

#: Where an older manifest set the model: now ``agent.model``.
_MODEL_ENV = "HARNESS_INFERENCE_MODEL"


def agent_template(harness: str) -> str:
    """The template that carries a harness, such as ``coding-claude-code``."""
    return "coding-%s" % harness


def secret_to_agent(name: str, secret: Any, where: str) -> Dict[str, Any]:
    """One ``agent.secrets`` entry from a string, a :class:`Secret` or a ready-made mapping."""
    if isinstance(secret, Secret):
        if secret.hosts:
            raise UnsupportedError(
                "%s: a secret bound to `hosts` (`%s`) has no place in the create body: "
                "bind it with `Secret(value, url=...)`" % (where, name)
            )
        out: Dict[str, Any] = {"value": secret.value}
        if secret.url:
            out["url"] = secret.url
        return out
    if isinstance(secret, str):
        return {"value": secret}
    if isinstance(secret, Mapping):
        return dict(secret)
    raise SandboxError("%s: secret `%s` must be a string or a Secret" % (where, name))


def parse_manifest(manifest: Manifest, where: str) -> Dict[str, Any]:
    """The manifest as a mapping, checked for an agent. YAML text needs PyYAML; JSON text does not."""
    if isinstance(manifest, Mapping):
        spec: Any = dict(manifest)
    else:
        text = (
            manifest.decode("utf-8", "replace")
            if isinstance(manifest, bytes)
            else manifest
        )
        try:
            spec = json.loads(text)
        except ValueError:
            try:
                import yaml  # pylint: disable=import-outside-toplevel
            except ImportError as err:
                raise SandboxError(
                    "%s: a YAML manifest needs PyYAML (pip install pyyaml); "
                    "or pass the manifest as a mapping" % where
                ) from err
            try:
                spec = yaml.safe_load(text)
            except yaml.YAMLError as err:
                raise SandboxError(
                    "%s: the manifest is not valid YAML (%s)" % (where, err)
                ) from err
    if not isinstance(spec, Mapping):
        raise SandboxError("%s: the manifest must be a mapping of keys" % where)
    if "apiVersion" in spec:
        raise UnsupportedOptionError(
            "%s: manifest key `apiVersion`: the legacy manifest envelope has no place "
            "in the create body; use the flat keys (`harness`, `model`, ...)" % where
        )
    harness = spec.get("harness")
    if harness is None or str(harness) in _NO_AGENT:
        raise SandboxError(
            "%s creates an agent sandbox, so the manifest must name an agent, such as "
            "`harness: opencode`. For a bare sandbox call Sandbox.create() with no manifest."
            % where
        )
    return dict(spec)


def egress_fields(egress: Any, where: str) -> Dict[str, Any]:
    """``egress`` as the create fields it sets: ``allow_internet_access``, or a ``network`` allowlist."""
    if egress in ("none", "unrestricted") or (
        isinstance(egress, (list, tuple)) and not egress
    ):
        return {"allow_internet_access": egress_to_internet_access(egress, where)}
    allow = egress_to_manifest(egress, where)
    return {"network": {"allow_hosts": allow} if isinstance(allow, list) else allow}


def split_manifest(spec: Mapping[str, Any], where: str) -> Any:
    """Splits a manifest into the create request's ``agent`` and its other fields.

    Returns ``(agent, fields)``. A key with no place in the create body raises
    :class:`~pydo.sandbox._spec.UnsupportedOptionError` naming it.
    """
    agent: Dict[str, Any] = {}
    fields: Dict[str, Any] = {}
    env: Dict[str, Any] = {}
    for key, value in spec.items():
        if key in _AGENT_KEYS:
            agent[key] = value
        elif key in _CREATE_KEYS:
            fields[key] = value
        elif key == "size":
            fields["size_slug"] = value
        elif key == "egress":
            clash = [k for k in egress_fields(value, where) if k in spec]
            if clash:
                raise SandboxError(
                    "%s: manifest `egress` and `%s` cannot both be set"
                    % (where, clash[0])
                )
            fields.update(egress_fields(value, where))
        elif key in ("env", "env_vars"):
            if value is not None and not isinstance(value, Mapping):
                raise SandboxError("%s: manifest `%s` must be a mapping" % (where, key))
            overlap = [k for k in (value or {}) if k in env]
            if overlap:
                raise SandboxError(
                    "%s: %s is in both manifest `env` and `env_vars`"
                    % (where, overlap[0])
                )
            env.update(value or {})
        else:
            raise UnsupportedOptionError(
                "%s: manifest key `%s` has no place in the create body "
                "(it takes %s)"
                % (
                    where,
                    key,
                    ", ".join(_AGENT_KEYS + _CREATE_KEYS + ("env", "egress")),
                )
            )
    if "model" not in agent and _MODEL_ENV in env:
        agent["model"] = env.pop(_MODEL_ENV)
    if "secrets" in agent:
        if not isinstance(agent["secrets"], Mapping):
            raise SandboxError("%s: `secrets` must be a mapping" % where)
        agent["secrets"] = {
            k: secret_to_agent(k, v, where) for k, v in agent["secrets"].items()
        }
    if env:
        fields["env_vars"] = env
    return agent, fields


def agent_create_body(
    agent: Any,
    manifest: Optional[Manifest],
    *,
    template: Optional[str],
    size: Optional[str],
    allow_internet_access: Optional[bool],
    env_vars: Optional[Mapping[str, str]],
    image: Any,
    environment: Optional[str],
    egress: Any,
    secrets: Optional[Mapping[str, Any]],
    network: Optional[Mapping[str, Any]],
    workspace_id: Optional[str],
    ingress_ports: Any,
    max_timeout_seconds: Optional[int] = None,
    where: str = "Sandbox.create",
) -> Dict[str, Any]:
    """The ``POST /v2/sandboxes`` body for ``Sandbox.create(agent=...)`` or ``manifest=``.

    A manifest is split into the ``agent`` object and the create fields; an
    :class:`Agent` is turned into a manifest first, so both take one path. Nothing
    is sent when it raises.
    """
    if agent is not None and manifest is not None:
        raise SandboxError("%s: pass `agent` or `manifest`, not both" % where)
    own = {
        "template": template,
        "size": size,
        "allow_internet_access": allow_internet_access,
        "env_vars": env_vars,
        "network": network,
        "workspace_id": workspace_id,
        "ingress_ports": ingress_ports,
        "max_timeout_seconds": max_timeout_seconds,
        "image": image,
        "environment": environment,
        "egress": egress,
        "secrets": secrets,
    }
    given = [k for k, v in own.items() if v is not None]
    if manifest is not None:
        if given:
            raise SandboxError(
                "%s: a `manifest` holds the whole spec, so put %s in it, or use `agent`"
                % (where, ", ".join(given))
            )
        spec = parse_manifest(manifest, where)
    else:
        spec = manifest_from_agent(agent, where)
    body_agent, fields = split_manifest(spec, where)
    if manifest is None:
        resolved = resolve_image(image, environment, where)
        if resolved is not None and template is not None:
            raise SandboxError("%s: pass `image` or `template`, not both" % where)
        template = resolved if resolved is not None else template
        if egress is not None:
            if allow_internet_access is not None or network is not None:
                raise SandboxError(
                    "%s: pass `egress`, or `allow_internet_access` and `network`, not both"
                    % where
                )
            fields.update(egress_fields(egress, where))
        fields_env = dict(fields.get("env_vars") or {})
        dup = [k for k in (env_vars or {}) if k in fields_env]
        if dup:
            raise SandboxError(
                "%s: %s is in both `env_vars` and `agent.env`" % (where, dup[0])
            )
        fields_env.update(env_vars or {})
        if secrets:
            own_secrets = body_agent.get("secrets") or {}
            dup = [k for k in secrets if k in own_secrets]
            if dup:
                raise SandboxError(
                    "%s: %s is in both `secrets` and `agent.secrets`"
                    % (where, ", ".join(dup))
                )
            body_agent["secrets"] = {
                **own_secrets,
                **{k: secret_to_agent(k, v, where) for k, v in secrets.items()},
            }
        for key, value in (
            ("allow_internet_access", allow_internet_access),
            ("network", network),
            ("workspace_id", workspace_id),
            ("ingress_ports", ingress_ports),
            ("max_timeout_seconds", max_timeout_seconds),
        ):
            if value is not None:
                fields[key] = value
        if fields_env:
            fields["env_vars"] = fields_env
    clash = [
        k
        for k in (body_agent.get("secrets") or {})
        if k in (fields.get("env_vars") or {})
    ]
    if clash:
        raise SandboxError(
            "%s: %s is in both `secrets` and `env_vars`" % (where, clash[0])
        )
    body = create_body(
        template or fields.get("template") or agent_template(body_agent["harness"]),
        size or fields.get("size_slug"),
        fields.get("allow_internet_access"),
        fields.get("env_vars"),
        None,
        fields.get("network"),
        None,
        fields.get("workspace_id"),
        fields.get("ingress_ports"),
        fields.get("max_timeout_seconds"),
    )
    body["agent"] = body_agent
    return body


# -- triggers -------------------------------------------------------------

_WEBHOOKS = ("github", "gitlab", "custom")


def check_trigger_request(
    name: Any, prompt: Any, cron: Any, webhook: Any, where: str
) -> None:
    """Checks a trigger request before anything is sent."""
    if not isinstance(name, str) or not name.strip():
        raise SandboxError("%s: `name` is required" % where)
    if not isinstance(prompt, str) or not prompt.strip():
        raise SandboxError("%s: `prompt` is required" % where)
    if (cron is None) == (webhook is None):
        raise SandboxError(
            "%s: pass `cron` (a schedule) or `webhook` (github, gitlab or custom), "
            "not both or neither" % where
        )
    if cron is not None and not str(cron).strip():
        raise SandboxError("%s: `cron` must not be empty" % where)
    if webhook is not None and webhook not in _WEBHOOKS:
        raise SandboxError(
            '%s: `webhook` must be "github", "gitlab" or "custom"' % where
        )


def generated_trigger_name() -> str:
    """A unique name for a cron trigger the caller did not name."""
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
    return "cron-%x-%s" % (int(time.time() * 1000), suffix)


def check_trigger_options(opts: Mapping[str, Any]) -> None:
    """Refuses a ``Trigger.create`` option that is not built, or not known."""
    for key in ("profile", "follow_latest"):
        if opts.get(key) is not None:
            raise UnsupportedError(
                "Trigger.create: `%s` is not supported yet: profiles are not built"
                % key
            )
    if opts:
        raise TypeError(
            "Trigger.create() got an unexpected keyword argument '%s'"
            % next(iter(opts))
        )


def trigger_body(
    name: str,
    prompt: str,
    cron: Optional[str],
    webhook: Optional[str],
    timezone: Optional[str],
    output: Union[Email, Slack, None],
    *,
    manifest: Optional[Manifest] = None,
    session_id: Optional[str] = None,
) -> Dict[str, Any]:
    """The ``POST /v2/agents/triggers`` body. A manifest starts a fresh session per run; a session id reuses that session."""
    if isinstance(output, Slack):
        out: Dict[str, Any] = {
            "mode": "slack",
            "slack": {"webhook_url": output.webhook_url},
        }
    elif isinstance(output, Email):
        out = {"mode": "email", "email": output.address}
    elif output is None:
        out = {"mode": "none"}
    else:
        raise SandboxError("trigger: `output` must be Email(...) or Slack(...)")
    body: Dict[str, Any] = {"name": name, "prompt_template": prompt, "output": out}
    if manifest is not None:
        body["session_mode"] = "fresh"
        text = manifest_text(manifest)
        body["session_template"] = text.decode() if isinstance(text, bytes) else text
    else:
        body["session_mode"] = "reuse"
        body["bound_session_id"] = session_id
    if webhook is not None:
        body.update(kind="webhook", webhook={"provider": webhook})
    else:
        body.update(
            kind="cron", cron={"cron_expr": cron, "timezone": timezone or "UTC"}
        )
    return body


class WebhookSetup(NamedTuple):
    """The steps to wire a webhook trigger. The ``secret`` is shown only once."""

    url: str
    secret: str
    provider: str
    text: str


class WebhookTrigger(NamedTuple):
    """What a webhook trigger returns: the trigger record, and its setup steps."""

    trigger: Any
    setup: WebhookSetup


def webhook_setup(
    created: Any, provider_key: str, providers: Any = None
) -> WebhookTrigger:
    """Reads the trigger and the one-time secret from the create response."""
    trigger = created.get("trigger")
    url = ((trigger or {}).get("webhook") or {}).get("webhook_url")
    secret = created.get("webhook_secret")
    if not trigger or not url or not secret:
        raise SandboxError("the API response did not include the webhook trigger")
    info = (
        next((p for p in providers or [] if p.get("key") == provider_key), None) or {}
    )
    name = info.get("display_name") or provider_key
    lines = [
        "Configure a %s webhook:" % name,
        "  Payload URL: %s" % url,
        "  Secret:      %s   (shown only now; rotate it if lost)" % secret,
    ]
    if info.get("paste_hint"):
        lines.append("  %s" % info["paste_hint"])
    return WebhookTrigger(trigger, WebhookSetup(url, secret, name, "\n".join(lines)))


# -- approvals ------------------------------------------------------------


class ApprovalRequest:
    """A tool call the agent wants approval for. Answer it in the handler: ``approve()``, ``reject(reason)`` or ``defer()``.

    A request the handler leaves unanswered stays pending, for a person to
    answer with ``box.agent.approve(request.id)``.
    """

    def __init__(self, event: Any) -> None:
        self.event = event
        self.id: Optional[str] = event.request_id
        data = event.data if isinstance(event.data, Mapping) else {}
        payload = data.get("payload")
        #: What the agent asks for, as the API sent it (``permission``, ``metadata``, ``patterns``).
        self.payload: Mapping[str, Any] = (
            payload if isinstance(payload, Mapping) else {}
        )
        #: The tool the agent wants to use, such as ``"bash"``.
        self.tool: Optional[str] = (
            data.get("tool_name")
            or data.get("name")
            or self.payload.get("permission")
            or (data.get("tool") if isinstance(data.get("tool"), str) else None)
        )
        #: The shell command, when the tool is ``bash``.
        metadata = self.payload.get("metadata")
        self.command: Optional[str] = (
            metadata.get("command") if isinstance(metadata, Mapping) else None
        )
        self.outcome: Optional[str] = None
        self.reason: Optional[str] = None

    def approve(self, reason: Optional[str] = None) -> None:
        self._answer("approve", reason)

    def reject(self, reason: Optional[str] = None) -> None:
        self._answer("reject", reason)

    def defer(self, reason: Optional[str] = None) -> None:
        self._answer("defer", reason)

    def _answer(self, outcome: str, reason: Optional[str]) -> None:
        self.outcome, self.reason = outcome, reason

    def __repr__(self) -> str:
        return "ApprovalRequest(id=%r, tool=%r, command=%r)" % (
            self.id,
            self.tool,
            self.command,
        )


# -- the agent calls ------------------------------------------------------

_OUTCOMES = {
    "approve": HITLOutcome.APPROVE,
    "reject": HITLOutcome.REJECT,
    "defer": HITLOutcome.DEFER,
}


def approval_body(outcome: str, reason: Optional[str]) -> Dict[str, Any]:
    """The ``agent/approvals/{request_id}`` body for ``approve``, ``reject`` or ``defer``."""
    if outcome not in _OUTCOMES:
        raise SandboxError('outcome must be "approve", "reject" or "defer"')
    body: Dict[str, Any] = {
        "outcome": _OUTCOMES[outcome],
        "source": ResolutionSource.OUT_OF_BAND,
    }
    if reason is not None:
        body["reason"] = reason
    return body


def event_params(
    replay_only: bool = False,
    replay_from: Optional[str] = None,
    cursor: Optional[str] = None,
    last_event_id: Optional[str] = None,
    device_id: Optional[str] = None,
) -> Dict[str, Any]:
    """The query and header options of ``agent/events``. Only the ones set are sent."""
    params: Dict[str, Any] = {}
    if replay_only:
        params["replay_only"] = True
    for key, value in (
        ("replay_from", replay_from),
        ("cursor", cursor),
        ("last_event_id", last_event_id),
        ("device_id", device_id),
    ):
        if value:
            params[key] = value
    return params


class AgentHistory(NamedTuple):
    """What ``box.agent.history`` returns: a slice of the transcript, oldest first."""

    events: list
    #: ``True`` when events remain after this slice, ``None`` when the server did not say.
    has_more: Optional[bool]
    #: Pass this as ``after`` to read the events that follow, or ``None`` for an empty slice.
    next_after: Optional[str]


def history_slice(
    events: Any, has_more: Optional[bool], limit: Optional[int]
) -> AgentHistory:
    """Clips a replayed transcript to ``limit`` events and names where to read on."""
    events = list(events)
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise SandboxError("agent.history: `limit` must be a positive whole number")
        if len(events) > limit:
            events, has_more = events[:limit], True
    last = next(
        (e.get("event_id") for e in reversed(events) if e.get("event_id")), None
    )
    return AgentHistory(events, has_more, last)


class RunCollector:
    """Builds the result of one run from the agent's event feed, ignoring other runs' events."""

    def __init__(self, run_id: Optional[str]) -> None:
        self.run_id = run_id
        self.events: list = []
        self.status = "running"
        self.usage: Dict[str, Any] = {}
        self.error: Optional[Dict[str, Any]] = None
        self._chunks: list = []

    def feed(self, raw: Any) -> Optional[AgentEvent]:
        """Takes one raw event. Returns it as an :class:`AgentEvent`, or ``None`` for another run's."""
        event = AgentEvent(raw)
        if self.run_id and event.run_id and event.run_id != self.run_id:
            return None
        self.events.append(event)
        if event.type == AgentEventType.TOKEN:
            self._chunks.append(event.text)
        return event

    def done(self, event: AgentEvent) -> bool:
        """True when ``event`` ends the run."""
        if event.type == AgentEventType.COMPLETED:
            self.usage, self.status = event.usage, "completed"
            return True
        if event.type == AgentEventType.FAILED:
            self.error, self.status = event.error, "failed"
            return True
        return False

    def result(self) -> RunResult:
        return RunResult(
            run_id=self.run_id,
            final_output="".join(self._chunks).strip(),
            events=self.events,
            usage=self.usage,
            status=self.status,
            error=self.error,
        )
