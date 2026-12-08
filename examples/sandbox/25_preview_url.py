"""Open a web server running in a sandbox through an HTTPS preview URL.

    python examples/sandbox/25_preview_url.py

You should see a server start on port 3000, its preview URL, a response read
through that URL, and the sandbox deleted at the end.

A sandbox publishes up to 5 ports, chosen at create time with ingress_ports
(without it: 8642, 8080, 9090, 8000 and 9000). sandbox.expose(port) returns the
URL and waits until it serves requests. The URL is not an anonymous link: send
your DigitalOcean token as a Bearer header. Your server must listen on 0.0.0.0.
Pausing the sandbox suspends the URL.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os
import time

import requests

from pydo import Sandbox

token = os.environ["DIGITALOCEAN_ACCESS_TOKEN"]

# 1. Create a sandbox that publishes port 3000.
sandbox = Sandbox.create(ingress_ports=[3000])
print("1. sandbox", sandbox.sandbox_id)
try:
    # 2. Start a web server on 0.0.0.0:3000.
    sandbox.exec("echo 'hello from the sandbox' > /workspace/index.html", check=True)
    sandbox.commands.start(
        "python3",
        args=["-m", "http.server", "3000", "--bind", "0.0.0.0", "--directory", "/workspace"],
    )
    print("2. web server started on port 3000")

    # 3. Get the preview URL. expose() waits until it serves requests.
    site = sandbox.expose(3000)
    print("3. preview URL", site.url, "(%s)" % site.state)

    # 4. Request it with your token. The server may need a moment after the URL is ready.
    headers = {"Authorization": "Bearer " + token}
    res = requests.get(site.url, headers=headers, timeout=30)
    for _ in range(10):
        if res.ok:
            break
        time.sleep(1)
        res = requests.get(site.url, headers=headers, timeout=30)
    print("4. GET ->", res.status_code, res.text.strip())
    res.raise_for_status()
finally:
    sandbox.kill()
    print("5. sandbox deleted")
