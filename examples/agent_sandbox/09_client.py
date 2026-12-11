"""Bind a token and API address once with `SandboxClient`, then use the agent forms through it.

    python examples/agent_sandbox/09_client.py

You should see an agent sandbox created through the client, found again by id, found in the list of
sandboxes, then `destroyed`.

`SandboxClient` fills in `token` and `api_url` for every call, so one program can talk to
more than one account or API. `client.Sandbox` has the same methods as `Sandbox`.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os

from pydo.sandbox import Agent, SandboxClient

client = SandboxClient(
    token=os.environ["DIGITALOCEAN_ACCESS_TOKEN"],
    api_url=os.environ.get("DIGITALOCEAN_API_URL"),
)

box = client.Sandbox.create(
    agent=Agent("opencode", model="anthropic-claude-sonnet-5.5")
)
try:
    print("created :", box.session_id, box.kind)

    same = client.Sandbox.get(
        box.session_id
    )  # a second handle: an AgentSandbox, as it has an agent
    print("found   :", same.session_id, same.status)
    same.close()  # closes its connection only; the sandbox stays

    ids = [s.sandbox_id for s in client.Sandbox.list()]
    print(
        "listed  :",
        box.session_id in ids,
        f"({len(ids)} sandboxes in the account)",
    )
finally:
    box.kill()
    box.close()
print("destroyed")
