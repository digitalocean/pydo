"""Run an agent on a schedule with a trigger, then delete the trigger.

    python examples/agent_sandbox/04_triggers.py

You should see the trigger id and its next run, then `deleted`.

`Sandbox.trigger` starts a fresh session for each run. A trigger's sessions get no managed
inference key, so the agent brings its own: set MODEL_ACCESS_KEY. A run has no person to ask,
so the agent needs `permissions` that never ask (the API refuses a fresh trigger without them). To run an existing
session on a schedule instead, call `box.trigger(...)`; to be told when a run finishes,
pass `output=Email("you@example.com")` or `output=Slack(webhook_url)`.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os

from pydo import Client
from pydo.sandbox import Agent, Bash, Permissions, Sandbox

agent = Agent(
    "opencode",
    model="anthropic-claude-sonnet-5.5",
    secrets={"MODEL_ACCESS_KEY": os.environ.get("MODEL_ACCESS_KEY", "unset")},
    permissions=Permissions(default="allow", deny=[Bash("rm -rf *")]),
)

trigger = Sandbox.trigger(
    "weekday-standup",
    "Write a short status note for the team.",
    agent=agent,
    cron="0 9 * * 1-5",
    timezone="Europe/Paris",
)
print(
    "trigger:",
    trigger.trigger_id,
    "next run:",
    (trigger.get("cron") or {}).get("next_run_at"),
)

# The SDK's Hosted Agents client manages the trigger from here on.
client = Client(
    os.environ["DIGITALOCEAN_ACCESS_TOKEN"],
    agents_endpoint=os.environ.get("DIGITALOCEAN_API_URL"),
)
client.agents.triggers.delete(trigger.trigger_id)
print("deleted")
