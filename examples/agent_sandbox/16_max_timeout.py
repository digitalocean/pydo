"""Create an agent sandbox with a max lifetime and extend it with update (PATCH).

    python examples/agent_sandbox/16_max_timeout.py

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import Agent

box = Sandbox.create(
    agent=Agent("opencode", model="anthropic-claude-sonnet-5.5"),
    max_timeout_seconds=600,
)
try:
    info = box.get_info()
    print(
        "created :",
        f"max_timeout_seconds={info.max_timeout_seconds}",
        f"expires_at={info.expires_at}",
    )

    updated = box.update(max_timeout_seconds=3600)
    print(
        "updated :",
        f"max_timeout_seconds={updated.max_timeout_seconds}",
        f"expires_at={updated.expires_at}",
    )
finally:
    box.kill()
    box.close()
print("destroyed")
