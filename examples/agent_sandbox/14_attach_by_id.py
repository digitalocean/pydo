"""Find a session by id from a second handle, and destroy it from there.

    python examples/agent_sandbox/14_attach_by_id.py

You should see the same session through two handles, `True` when the second handle destroys it,
then `False` when the first handle tries to destroy it again.

`Sandbox.get_session(id)` makes a new handle on a session, from any process that has the id
and a token. Destroying is shared: after one handle kills the session, the other one gets `False`.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import Agent

first = Sandbox.create(agent=Agent("opencode", model="anthropic-claude-sonnet-5.5"))
second = None
try:
    print("first  :", first.session_id, first.status)
    second = Sandbox.get_session(first.session_id)
    print("second :", second.session_id, second.status)

    print("second kills it:", second.kill())
    print("first kills it :", first.kill())  # False: already gone
finally:
    first.kill()
    first.close()
    if second:
        second.close()
