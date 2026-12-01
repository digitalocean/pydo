"""Pause and resume an agent session through the harness API, reading its status as it goes.

    python examples/agent_sandbox/11_lifecycle.py

You should see the status `SESSION_STATUS_READY`, then `SESSION_STATUS_PAUSED` with
`pause_reason: manual`, then ready again after `wait_until_ready()`, then `destroyed`.

`box.agent.pause()` and `box.agent.resume()` are the harness API, so they work on every
session. (`box.pause()` is the sandbox API, which does not serve agent sessions' sandboxes
on the test API yet.) A paused session keeps its state; a resumed one may take a few seconds
to be ready. `box.status` is the record from the last read: call `box.agent.refresh()` to update it.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import Agent

box = Sandbox.create(agent=Agent("opencode", model="anthropic-claude-sonnet-5.5"))
try:
    print("created :", box.status)

    box.agent.pause()
    info = box.agent.refresh()  # fetches the record again
    print("paused  :", info.status, "| pause_reason:", info.get("pause_reason"))

    box.agent.resume()
    box.agent.wait_until_ready()  # polls until SESSION_STATUS_READY
    print("resumed :", box.status)

    print("exec    :", box.agent.exec("echo", "still here").stdout.strip())
finally:
    box.kill()
    box.close()
print("destroyed")
