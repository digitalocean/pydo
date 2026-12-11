"""Create an agent sandbox with secrets, an egress allowlist and an image, and see what is refused.

    python examples/agent_sandbox/07_secrets_egress_image.py

You should see an agent sandbox created with `secrets=`, `egress=[hosts]` and `image=Image.coding()`,
the secrets read inside the sandbox, an allowed and a blocked host, `destroyed`, then three
refusals (printed, not hidden): a `Secret` bound to `hosts`, a host allowlist on a bare sandbox,
and a registry image.

`secrets` go to the agent as `agent.secrets`; `Secret(value, url=...)` binds one to a URL, so the
sandbox gets a placeholder and the egress proxy sends the real value only to that URL. `egress`
is a host list (sent as `network.allow_hosts`), `"none"` or `"unrestricted"`. A bare sandbox only
has all or nothing, because it has no host allowlist here. The refusals are raised before any request.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import Agent, Image, Secret, UnsupportedError

agent = Agent("opencode", model="anthropic-claude-sonnet-5.5")

with Sandbox.create(
    agent=agent,
    secrets={
        "API_TOKEN": "demo-value",
        "BOUND": Secret("bound-value", url="https://api.example.com/v1/"),
    },
    egress=["pypi.org", "github.com"],  # or "none", or "unrestricted"
    image=Image.coding(),  # the default environment
) as box:
    print("sandbox :", box.sandbox_id, box.status)
    out = box.exec('echo "API_TOKEN=$API_TOKEN BOUND=${BOUND:+a placeholder}"')
    print(out.stdout.strip())  # the bound secret is a placeholder, never its value
    for host in ("https://pypi.org/", "https://example.com/"):
        code = box.exec(f"curl -s -o /dev/null -w '%{{http_code}}' -m 8 {host} || true")
        print(host, "->", code.stdout.strip())  # 200, then 000: blocked
print("destroyed")

# Refused by the SDK, before any request. Nothing is created.
refused = [
    (
        "secret bound to `hosts`",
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
