"""Provoke and catch the errors of the agent sandbox API.

    python examples/agent_sandbox/08_errors.py

You should see one line per error: its type and message. Most are raised by the SDK before
any request; the `NotFoundError` comes from the API and has a status and a request id.
The only request that creates anything is one bare sandbox, which is deleted.

Every failure is a `SandboxError`. `StateError`, `AuthError` and `NotSupportedError` are
other names for `ConflictError`, `AuthenticationError` and `UnsupportedError`.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import (
    Agent,
    AuthError,
    AuthenticationError,
    ConflictError,
    NotFoundError,
    NotSupportedError,
    SandboxError,
    StateError,
    UnsupportedError,
)

agent = Agent("opencode", model="anthropic-claude-sonnet-5.5")


def show(label, err):
    print(f"{label}: {type(err).__name__}: {err.message}")


# A bare sandbox has no agent: using `.agent` raises UnsupportedError.
with Sandbox.create() as sbx:
    try:
        sbx.agent.run("hello")
    except UnsupportedError as err:
        show("bare sandbox .agent.run", err)

# `kind` is checked before any request.
try:
    Sandbox.get("x", kind="nope")
except SandboxError as err:
    show("bad kind", err)

# No API purges an agent's records, so purge_history is refused before any request.
with Sandbox.create(agent=agent) as box:
    try:
        box.delete(purge_history=True)
    except UnsupportedError as err:
        show("delete(purge_history=True)", err)

# A create option nothing supports yet is refused, not ignored.
try:
    Sandbox.create(agent=agent, timeout=60)
except UnsupportedError as err:
    show("create(timeout=...)", err)

# A manifest key with no place in the create body is refused by name, not dropped.
try:
    Sandbox.create(manifest={"harness": "opencode", "metadata": {"name": "x"}})
except UnsupportedError as err:
    show("manifest key metadata", err)

# `agent` and `manifest` are two ways to say the same thing: pick one.
try:
    Sandbox.create(agent=agent, manifest="harness: opencode")
except SandboxError as err:
    show("agent + manifest", err)

# 404 from the API: no such sandbox. It carries the status and a request id.
try:
    Sandbox.get_session("00000000-0000-0000-0000-000000000000")
except NotFoundError as err:
    print(f"no such sandbox: status={err.status} request_id={err.request_id}")

# Spec names and SDK names are the same classes.
print("StateError is ConflictError:", StateError is ConflictError)
print("AuthError is AuthenticationError:", AuthError is AuthenticationError)
print("NotSupportedError is UnsupportedError:", NotSupportedError is UnsupportedError)
print("isinstance:", isinstance(UnsupportedError("x"), NotSupportedError))
