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

from ._spec import (
    Email,
    Permissions,
    Secret,
    Slack,
    egress_to_manifest,
    permissions_to_manifest,
    resolve_image,
    secrets_to_env,
)
from .errors import SandboxError, UnsupportedError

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


def apply_sandbox_layer(
    manifest: Dict[str, Any],
    image: Any,
    environment: Optional[str],
    egress: Any,
    secrets: Optional[Mapping[str, Union[str, Secret]]],
    where: str,
) -> None:
    """Puts ``image``, ``egress`` and ``secrets`` on an agent's manifest.

    A name goes in as ``template`` and a host list as ``egress``, the flat
    manifest keys; secrets join the agent's own.
    """
    template = resolve_image(image, environment, where)
    if template is not None:
        manifest["template"] = template
    if egress is not None:
        manifest["egress"] = egress_to_manifest(egress, where)
    if secrets is not None:
        plain = secrets_to_env(secrets, where)
        existing = manifest.get("secrets") or {}
        dup = [k for k in plain if k in existing]
        if dup:
            raise SandboxError(
                "%s: %s is in both `secrets` and `agent.secrets`"
                % (where, ", ".join(dup))
            )
        manifest["secrets"] = {**existing, **plain}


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
