"""Create an agent sandbox, read its ids, run a command in it, destroy it.

    python examples/agent_sandbox/01_create_and_kill.py

You should see the session and sandbox ids (the same id), `kind: session`, the output of
`echo`, then `destroyed`. Nothing is left behind.

`Sandbox.create(agent=...)` is `POST /v2/sandboxes` with an `agent` object: an ordinary
sandbox with the agent running in it. Every sandbox call works on it, such as `box.exec`.
This script does not send the agent a prompt, so it spends no model budget.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import Agent

agent = Agent("opencode", model="anthropic-claude-sonnet-5.5")

# The `with` block deletes the sandbox, and with it the agent, when it ends.
with Sandbox.create(agent=agent) as box:
    print("session :", box.session_id)
    print("sandbox :", box.sandbox_id)
    print("kind    :", box.kind)

    # box.exec is the sandbox API; box.agent is the agent.
    print("stdout  :", box.exec("echo hello from the agent sandbox").stdout.strip())
    print("status  :", box.get_info().state)

print("destroyed")
