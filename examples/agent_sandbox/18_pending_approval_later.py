"""Leave an approval unanswered so an outside reviewer answers it later, from another process.

    python examples/agent_sandbox/18_defer_approval.py

This calls the model, so it spends inference budget. Set MODEL to choose one.

You should see the agent ask for approval, the script note the request and leave it, the run give up
waiting, then a second handle (as another process would have) approve the request by its id, and the
agent finish.

`on_approval` runs inside `run`. A handler that returns without calling `approve`, `reject` or `defer`
leaves the request pending: the agent waits for a person. Do not call `request.defer()` for this: on
the live API it counts as an answer and the agent treats the tool call as rejected. `run` waits for
ever unless you pass `timeout`, so the script gives it 30 seconds and keeps the request ids it saw. Anything that has the sandbox id can answer later: `Sandbox.get(id)`
returns the agent sandbox and `box.agent.approve(request_id)` or `box.agent.reject(request_id,
reason)` answers the request. A real application would send `request.id`, `request.tool` and
`request.command` to Slack or a web UI at the point where this script prints them.
The sandbox API creates the agent's model key itself, so the script passes none.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os
import time

from pydo.sandbox import Agent, Permissions, Sandbox

agent = Agent(
    "opencode",
    model=os.environ.get("MODEL", "anthropic-claude-sonnet-5.5"),
    permissions=Permissions(default="ask"),
)

pending = []


def notify_and_leave_pending(request):
    # Send request.id, request.tool and request.command to your UI or Slack channel.
    print(f"\n[pending] {request.id}  {request.tool}: {request.command or ''}")
    pending.append(request.id)  # no approve, reject or defer: the request stays pending


box = Sandbox.create(agent=agent)
try:
    # 1. Run the prompt. Every approval is deferred, so the run waits, then gives up after 30 s.
    result = box.agent.run(
        "Run `echo deferred ok` in the shell and tell me its output in one short line.",
        on_approval=notify_and_leave_pending,
        timeout=30,
    )
    print("\nrun status after 30 s:", result.status, "| pending:", pending)

    # 2. Later, from your webhook handler or another process: only the sandbox id is needed.
    reviewer = Sandbox.get(box.sandbox_id)
    for request_id in pending:
        reviewer.agent.approve(request_id)
        print("approved", request_id)

    # 3. The agent carries on; its transcript shows the end of the run.
    for _ in range(30):
        events, _more, _next = box.agent.history()
        types = [e["type"] for e in events]
        if "run.completed" in types or "run.failed" in types:
            break
        time.sleep(2)
    print(
        "run events:",
        [
            t
            for t in types
            if t.startswith("run.") and t not in ("run.token_delta", "run.log")
        ][-5:],
    )
    reviewer.close()
finally:
    box.kill()
    box.close()
