"""Build a permission policy, look at the `agent.permissions` block it makes, and create a sandbox with it.

    python examples/agent_sandbox/06_permissions.py

You should see the `permissions` block as JSON (a default plus one rule per line, allow rules
first and deny rules last), then the sandbox id, then `destroyed`. No prompt is sent.

The platform takes the last matching rule, so `Permissions` orders the rules allow, ask,
deny: a deny always beats an allow. A string rule names a tool (`"file.read"`); `Bash("git *")`
matches the bash tool by command glob. The API does not echo the policy back, so this
script shows the block the SDK sends as `agent.permissions` in `POST /v2/sandboxes`.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import json

from pydo import Sandbox
from pydo.sandbox import Agent, Bash, Permissions

permissions = Permissions(
    default="ask",
    allow=[Bash("git *"), "file.read"],
    deny=[Bash("rm -rf *")],
)
print(json.dumps(permissions.to_manifest(), indent=2))

agent = Agent("opencode", model="anthropic-claude-sonnet-5.5", permissions=permissions)
with Sandbox.create(agent=agent) as box:
    print("session :", box.session_id, box.status)

print("destroyed")
