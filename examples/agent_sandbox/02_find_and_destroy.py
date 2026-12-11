"""List the team's agent sandboxes, fetch one by id, and delete it if you say so.

    python examples/agent_sandbox/02_find_and_destroy.py              # list only
    SESSION_ID=<id> DESTROY=1 python examples/agent_sandbox/02_find_and_destroy.py

You should see one line per live agent sandbox: its id and its state.

`Sandbox.list()` lists every sandbox and returns bare sandboxes. `kind="session"` lists only
the ones with an agent (through the Hosted Agents session list, the only call that can tell
them apart) and returns agent sandboxes. The session id is the sandbox id, so
`Sandbox.get(id, kind="session")` and `Sandbox.get_session(id)` read `GET /v2/sandboxes/{id}`.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os

from pydo import Sandbox
from pydo.sandbox import NotFoundError

for box in Sandbox.list(kind="session"):
    print(box.session_id, box.status)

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
    print("no such sandbox:", err.status)
