"""Clone a repo with `box.exec`, then have the agent work on it.

    python examples/agent_sandbox/15_clone_then_run.py

This calls the model, so it spends inference budget. Set MODEL to choose one and REPO
to clone another repository.

`box.exec` runs as root, and the agent does not, so a plain `git clone` would leave
/workspace/app read-only to the agent. The script runs the clone as the agent user with
`runuser -u agent --`, so the agent can write the files it is asked to change.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os

from pydo import Sandbox
from pydo.sandbox import Agent

REPO = os.environ.get("REPO", "https://github.com/octocat/Hello-World")

agent = Agent(
    "opencode",
    model=os.environ.get("MODEL", "anthropic-claude-sonnet-5.5"),
    permissions={"default": "allow"},
)

with Sandbox.create(agent=agent) as box:
    box.exec(f"runuser -u agent -- git clone {REPO} /workspace/app", check=True)
    print(box.exec("ls -ld /workspace/app").stdout.strip())

    result = box.agent.run(
        "Create the file /workspace/app/NOTES.txt with the line `hello`. Reply with one short line.",
        on_text=lambda text: print(text, end="", flush=True),
    )
    print("\nstatus:", result.status)
    print(box.exec("cat /workspace/app/NOTES.txt").stdout.strip())
