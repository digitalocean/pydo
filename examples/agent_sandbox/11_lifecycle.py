"""Pause and resume an agent sandbox, reading its state as it goes.

    python examples/agent_sandbox/11_lifecycle.py

You should see the state `SANDBOX_STATE_RUNNING`, then `SANDBOX_STATE_PAUSED`, then running
again, a command that still runs, then `destroyed`.

`box.pause()` and `box.resume()` are the sandbox API (`box.agent.pause()` and `resume()` are the
same calls). A paused sandbox keeps its state and its agent. `box.status` is the record from the
last call: `box.get_info()` reads it again.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import Agent

box = Sandbox.create(agent=Agent("opencode", model="anthropic-claude-sonnet-5.5"))
try:
    print("created :", box.status)

    box.pause()
    print("paused  :", box.get_info().state)  # fetches the record again

    box.resume()
    print("resumed :", box.status)

    print("exec    :", box.exec("echo still here").stdout.strip())
finally:
    box.kill()
    box.close()
print("destroyed")
