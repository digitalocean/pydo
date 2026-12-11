"""Send the agent a prompt, stream its answer and answer its tool approvals.

    python examples/agent_sandbox/03_run_with_approvals.py

This calls the model, so it spends inference budget. Set MODEL to choose one. Set
REJECT=1 to reject every request, to see the agent cope with a refusal.

The permissions say what needs a person: `git` commands are allowed, `rm -rf` is denied,
and anything else asks. `on_approval` gets each request; a request you leave unanswered
stays pending, and `box.agent.approve(request_id)` answers it later from any process.
`run` sends the prompt (`POST agent/runs`), reads the events of that run (`GET agent/events`) and
answers approvals (`POST agent/approvals/{id}`).

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os

from pydo import Sandbox
from pydo.sandbox import Agent, Bash, Permissions

agent = Agent(
    "opencode",
    model=os.environ.get("MODEL", "anthropic-claude-sonnet-5.5"),
    permissions=Permissions(
        default="ask",
        allow=[Bash("git *"), "file.read"],
        deny=[Bash("rm -rf *")],
    ),
)


def on_approval(request):
    print(f"\n[approval] {request.tool}: {request.command}")
    if request.tool == "bash" and os.environ.get("REJECT") != "1":
        request.approve()
    else:
        request.reject("not allowed here")


with Sandbox.create(agent=agent) as box:
    result = box.agent.run(
        "Use the shell: run `mkdir /workspace/demo`, then `ls /workspace`. Reply with one short line.",
        on_text=lambda text: print(text, end="", flush=True),
        on_approval=on_approval,
    )
    print("\nstatus:", result.status, "| usage:", result.usage)
