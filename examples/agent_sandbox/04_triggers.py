"""Run an agent on a schedule with a trigger, then delete the trigger.

    python examples/agent_sandbox/04_triggers.py

You should see the trigger id and its next run, then `paused`, `active` and `deleted`.

`Trigger.create` (the same call as `Sandbox.trigger`) starts a fresh session for each run
and returns a handle: `t.pause()`, `t.resume()`, `t.delete()`, `t.executions.list()`, and for a
webhook `t.url`, `t.secret` and `t.rotate_secret()`. A trigger's sessions get no managed
inference key, so the agent brings its own: set MODEL_ACCESS_KEY. A run has no person to ask,
so the agent needs `permissions` that never ask (the API refuses a fresh trigger without them).
Triggers are the Hosted Agents triggers API: the sandbox API has none. To run an existing
agent sandbox on a schedule instead, call `box.trigger(...)`; to be told when a run finishes,
pass `output=Email("you@example.com")` or `output=Slack(webhook_url)`.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os

from pydo.sandbox import Agent, Bash, Permissions, Trigger

agent = Agent(
    "opencode",
    model="anthropic-claude-sonnet-5.5",
    secrets={"MODEL_ACCESS_KEY": os.environ.get("MODEL_ACCESS_KEY", "unset")},
    permissions=Permissions(default="allow", deny=[Bash("rm -rf *")]),
)

trigger = Trigger.create(
    name="weekday-standup",
    prompt="Write a short status note for the team.",
    agent=agent,
    cron="0 9 * * 1-5",
    timezone="Europe/Paris",
)
print(
    "trigger:", trigger.id, "next run:", (trigger.get("cron") or {}).get("next_run_at")
)

print(trigger.pause().status)  # paused
print(trigger.resume().status)  # active
print("runs so far:", len(list(trigger.executions.list())))
trigger.delete()
trigger.close()
print("deleted")
