"""One agent sandbox, two halves: `box.exec` and the rest of the sandbox API, and `box.agent`.

    python examples/agent_sandbox/05_two_apis.py

You should see the ids and `kind: session`, the output of `box.exec` (with env and stdin, which
the old harness exec could not take), a file written and listed through `box.files`, a paused and
resumed sandbox, the status before and after `kill()`. Nothing is left behind.

An agent sandbox is a bare sandbox plus an agent. `box.exec`, `box.files`, `box.commands`,
`box.pause()`, `box.create_snapshot()`, `box.fork()` and the rest are the sandbox API
(`/v2/sandboxes/{id}/...`). `box.agent.run`, `send`, `events`, `history`, `approve` and `cancel`
are the agent's routes (`/v2/sandboxes/{id}/agent/...`). `box.exec` runs as root: to run as
the agent user, so that the agent can edit what the command creates, wrap it in
`runuser -u agent --`. `kill()` deletes the sandbox.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import Agent

box = Sandbox.create(agent=Agent("opencode", model="anthropic-claude-sonnet-5.5"))
try:
    print("kind    :", box.kind)
    print("session :", box.session_id)
    print("sandbox :", box.sandbox_id, "(the same id)")
    print("status  :", box.status)

    # The sandbox API: env, stdin and streaming all work.
    result = box.exec("echo $GREETING; cat", env={"GREETING": "hi"}, stdin="from stdin")
    print("box.exec:", result.stdout.replace("\n", " | "), "exit", result.exit_code)
    print("whoami  :", box.exec("id -un").stdout.strip())

    box.files.upload("/workspace/note.txt", b"written through box.files\n")
    print("files   :", [f.name for f in box.files.list("/workspace")][:5])

    box.pause()
    print("paused  :", box.status)
    box.resume()
    print("resumed :", box.status)

    # The agent: no prompt is sent here, so no model budget is spent.
    print(
        "agent.cancel:", box.agent.cancel()
    )  # {'outcome': 'no_turn'}: nothing was running

    print("kill       :", box.kill())
    print("kill again :", box.kill())  # False: it is already gone
finally:
    box.kill()  # does nothing when the sandbox is already deleted
    box.close()
