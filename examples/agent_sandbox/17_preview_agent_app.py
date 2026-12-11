"""Open a web app that the agent built, through an HTTPS preview URL.

    python examples/agent_sandbox/17_preview_agent_app.py

This calls the model, so it spends inference budget. Set MODEL to choose one.

You should see the agent write a small server, the server start, the preview URL, and a response
read through that URL. The sandbox is deleted at the end.

A sandbox publishes ports 8642, 8080, 9090, 8000 and 9000 by default, and the API refuses
`ingress_ports` on an agent sandbox, so the app uses 8080. The agent writes the app; the script starts it with `box.commands.start` so it keeps
running after the turn, bound to 0.0.0.0. `box.expose(8080)` returns the URL and waits until
it serves requests. The URL is not an anonymous link: send your DigitalOcean token as a Bearer
header. The sandbox API creates the agent's model key itself, so the script passes none.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os
import time

import requests

from pydo.sandbox import Agent, Permissions, Sandbox

agent = Agent(
    "opencode",
    model=os.environ.get("MODEL", "anthropic-claude-sonnet-5.5"),
    permissions=Permissions(default="allow"),
)
token = os.environ["DIGITALOCEAN_ACCESS_TOKEN"]

with Sandbox.create(
    agent=agent,
) as box:
    # 1. The agent writes the server.
    box.agent.run(
        "Write /workspace/app.py: a Python http.server that answers every GET with the text "
        "'hello from the agent', listening on 0.0.0.0:8080. Only write the file. Reply with one short line.",
        on_text=lambda text: print(text, end="", flush=True),
    )
    print(
        "\napp.py :",
        box.exec("head -c 200 /workspace/app.py").stdout.strip().splitlines()[0],
    )

    # 2. Start it so it outlives the turn, then get its preview URL.
    box.commands.start("python3", args=["/workspace/app.py"])
    site = box.expose(8080)
    print("preview:", site.url, f"({site.state})")

    # 3. Request it with your token. The server may need a moment after the URL is ready.
    headers = {"Authorization": "Bearer " + token}
    res = requests.get(site.url, headers=headers, timeout=30)
    for _ in range(10):
        if res.ok:
            break
        time.sleep(1)
        res = requests.get(site.url, headers=headers, timeout=30)
    print("GET ->", res.status_code, res.text.strip())
