"""Create an agent sandbox, read its ids, run a command through the harness, destroy it.

    python examples/agent_sandbox/01_create_and_kill.py

You should see the session and sandbox ids, `kind: session`, the output of `echo`,
then `destroyed`. Nothing is left behind.

`Sandbox.create(agent=...)` starts a Hosted Agents session instead of a bare sandbox.
This script does not send the agent a prompt, so it spends no model budget.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import Agent

agent = Agent("opencode", model="anthropic-claude-sonnet-5.5")

# The `with` block destroys the session, its sandbox and its saved config when it ends.
with Sandbox.create(agent=agent) as box:
    print("session :", box.session_id)
    print("sandbox :", box.sandbox_id)
    print("kind    :", box.kind)

    # box.agent is the Hosted Agents API: exec runs in the session's sandbox.
    print(
        "stdout  :",
        box.agent.exec("echo", "hello from the agent sandbox").stdout.strip(),
    )
    print("status  :", box.agent.refresh().status)

print("destroyed")
