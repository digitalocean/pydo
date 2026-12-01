"""One agent sandbox, two APIs: the sandbox API (`box.exec`) and the harness API (`box.agent.exec`).

    python examples/agent_sandbox/05_two_apis.py

You should see the ids and `kind: session`, the output of `box.agent.exec`, the status before
and after `kill()`, and one line about the sandbox API (see below). Nothing is left behind.

`box.<call>` is the sandbox API on the session's sandbox; `box.agent.<call>` is the harness
API on the session. `kill()` is the one call that goes to the harness: it destroys the whole session.
The sandbox API does not serve agent sessions' sandboxes on the test API yet, so `box.exec`
raises NotFoundError there. This script says so and carries on.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import Agent, NotFoundError

box = Sandbox.create(agent=Agent("opencode", model="anthropic-claude-sonnet-5.5"))
try:
    print("kind    :", box.kind)
    print("session :", box.session_id)
    print("sandbox :", box.sandbox_id)
    print("status  :", box.status)

    # Harness API: works on every session.
    print("agent.exec :", box.agent.exec("echo", "via the harness").stdout.strip())

    # Sandbox API: the same code a bare sandbox runs, aimed at the session's sandbox.
    try:
        print("box.exec   :", box.exec("echo via the sandbox API").stdout.strip())
    except NotFoundError:
        print(
            "box.exec   : the sandbox API does not serve agent sessions' sandboxes "
            "on this API yet; use box.agent.exec"
        )

    # kill() destroys the session, its sandbox and its saved config.
    print("kill       :", box.kill(), "->", box.agent.refresh().status)
    print("kill again :", box.kill())  # False: it is already gone
finally:
    box.kill()  # does nothing when the session is already destroyed
    box.close()
