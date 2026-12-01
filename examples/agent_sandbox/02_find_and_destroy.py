"""List the team's agent sessions, fetch one by id, and destroy it if you say so.

    python examples/agent_sandbox/02_find_and_destroy.py              # list only
    SESSION_ID=<id> DESTROY=1 python examples/agent_sandbox/02_find_and_destroy.py

You should see one line per live session: its id, status and sandbox id.

`kind` picks the API: `Sandbox.get(id)` and `Sandbox.list()` are the sandbox API and
return bare sandboxes; `kind="session"` is the Hosted Agents API and returns agent sandboxes.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os

from pydo import Sandbox
from pydo.sandbox import NotFoundError

for box in Sandbox.list(kind="session"):
    # sandbox_id raises while a session is still starting, so read it from the record
    print(box.session_id, box.status, (box.agent.info or {}).get("sandbox_id"))

session_id = os.environ.get("SESSION_ID")
if session_id:
    box = Sandbox.get(session_id, kind="session")  # or Sandbox.get_session(session_id)
    print("found", box)
    if os.environ.get("DESTROY") == "1":
        print("killed:", box.kill())  # False when the session is already gone
    box.close()

try:
    Sandbox.get("not-a-session", kind="session")
except NotFoundError as err:
    print("no such session:", err.status)
