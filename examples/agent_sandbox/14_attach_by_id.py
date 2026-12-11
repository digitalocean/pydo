"""Find an agent sandbox by id from a second handle, and delete it from there.

    python examples/agent_sandbox/14_attach_by_id.py

You should see the same sandbox through two handles, `True` when the second handle deletes it,
then `False` when the first handle tries to delete it again.

`Sandbox.get(id)` makes a new handle on a sandbox, from any process that has the id and a token (it
is `GET /v2/sandboxes/{id}`; the session id is the sandbox id). Because the record carries the
agent, it returns an AgentSandbox here (a bare Sandbox for a sandbox created without one). Deleting is shared:
after one handle kills the sandbox, the other one gets `False`.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import Agent

first = Sandbox.create(agent=Agent("opencode", model="anthropic-claude-sonnet-5.5"))
second = None
try:
    print("first  :", first.session_id, first.status)
    second = Sandbox.get(first.session_id)  # an AgentSandbox: the record has the agent
    print("second :", second.kind, second.session_id, second.status)

    print("second kills it:", second.kill())
    print("first kills it :", first.kill())  # False: already gone
finally:
    first.kill()
    first.close()
    if second:
        second.close()
