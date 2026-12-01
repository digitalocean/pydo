"""Create an agent sandbox with secrets, an egress allowlist and an image, and see what is refused.

    python examples/agent_sandbox/07_secrets_egress_image.py

You should see a session created with `secrets=`, `egress=[hosts]` and `image=Image.coding()`,
its `env` read inside the sandbox, `destroyed`, then three refusals (printed, not hidden):
a `Secret` bound to hosts, a host allowlist on a bare sandbox, and a registry image.

`egress` is a host list, `"none"` or `"unrestricted"`. A bare sandbox only has all or nothing,
because the sandbox API has no host allowlist. A secret bound to hosts is not supported
yet, so a `Secret` is just its value. The refusals are raised before any request.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import Agent, Image, Secret, UnsupportedError

agent = Agent("opencode", model="anthropic-claude-sonnet-5.5")

with Sandbox.create(
    agent=agent,
    secrets={"API_TOKEN": "demo-value", "OTHER": Secret("also-a-plain-value")},
    egress=["pypi.org", "github.com"],  # or "none", or "unrestricted"
    image=Image.coding(),  # the default environment
) as box:
    print("session :", box.session_id, box.status)
    out = box.agent.exec("sh", "-c", 'echo "API_TOKEN is set: ${API_TOKEN:+yes}"')
    print(out.stdout.strip())
print("destroyed")

# Refused by the SDK, before any request. Nothing is created.
refused = [
    (
        "secret bound to hosts",
        lambda: Sandbox.create(
            agent=agent, secrets={"K": Secret("v", hosts=["api.example.com"])}
        ),
    ),
    (
        "host list, bare sandbox",
        lambda: Sandbox.create(egress=["pypi.org"]),
    ),
    (
        "registry image",
        lambda: Sandbox.create(agent=agent, image=Image.from_registry("repo/img:1")),
    ),
]
for label, attempt in refused:
    try:
        attempt()
    except UnsupportedError as err:
        print(f"{label}: {type(err).__name__}: {err.message}")
