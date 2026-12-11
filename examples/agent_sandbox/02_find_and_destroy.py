"""List the team's sandboxes, fetch one as an agent sandbox by id, and delete it if you say so.

    python examples/agent_sandbox/02_find_and_destroy.py              # list only
    SESSION_ID=<id> DESTROY=1 python examples/agent_sandbox/02_find_and_destroy.py

You should see one line per sandbox: its id, template, state and kind ("session" for a sandbox
with an agent, "sandbox" for a bare one).

`Sandbox.list()` returns an AgentSandbox for each sandbox that has an agent and a bare Sandbox for
the rest. The session id is the sandbox id, so `Sandbox.get(id)` returns the same two kinds, read
from `GET /v2/sandboxes/{id}`.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os

from pydo import Sandbox
from pydo.sandbox import NotFoundError

for box in Sandbox.list():
    agent = box.info.agent  # None for a bare sandbox
    print(
        box.sandbox_id,
        box.template,
        box.state,
        box.kind,
        agent["harness"] if agent else "-",
    )

session_id = os.environ.get("SESSION_ID")
if session_id:
    box = Sandbox.get(
        session_id
    )  # an AgentSandbox if it has an agent, else a bare Sandbox
    print("found", box)
    if os.environ.get("DESTROY") == "1":
        print("killed:", box.kill())  # False when the session is already gone
    box.close()

try:
    Sandbox.get("not-a-sandbox")
except NotFoundError as err:
    print("no such sandbox:", err.status)
