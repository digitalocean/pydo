"""One agent sandbox, one API: `box.exec` runs through the harness, and the rest of the sandbox API is refused.

    python examples/agent_sandbox/05_two_apis.py

You should see the ids and `kind: session`, the output of `box.agent.exec` and of `box.exec`
(the same harness call, with a shell string and a result like a sandbox exec), a refused
`box.files`, the status before and after `kill()`. Nothing is left behind.

The sandbox API does not serve a session's sandbox, so `box.commands`, `box.files`, `box.spawn`
and the like raise UnsupportedError. `kill()` destroys the whole session.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import Agent, UnsupportedError

box = Sandbox.create(agent=Agent("opencode", model="anthropic-claude-sonnet-5.5"))
try:
    print("kind    :", box.kind)
    print("session :", box.session_id)
    print("sandbox :", box.sandbox_id)
    print("status  :", box.status)

    # Harness API: works on every session.
    print("agent.exec :", box.agent.exec("echo", "via the harness").stdout.strip())

    # box.exec is the same harness exec, with a shell string and an ExecResult.
    result = box.exec("echo via box.exec; exit 3", check=False)
    print("box.exec   :", result.stdout.strip(), "exit", result.exit_code)

    # It runs as the agent user by default; user="root" runs it as the harness does.
    print(
        "whoami     :",
        box.exec("id -un").stdout.strip(),
        "/",
        box.exec("id -un", user="root").stdout.strip(),
    )

    # The rest of the sandbox API is refused, with no request.
    try:
        box.files  # pylint: disable=pointless-statement
    except UnsupportedError as err:
        print("box.files  :", err)

    # kill() destroys the session, its sandbox and its saved config.
    print("kill       :", box.kill(), "->", box.agent.refresh().status)
    print("kill again :", box.kill())  # False: it is already gone
finally:
    box.kill()  # does nothing when the session is already destroyed
    box.close()
