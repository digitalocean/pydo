"""Publish an HTTPS preview URL for a port inside the sandbox.

    python examples/sandbox/25_preview_url.py

You should see a READY preview URL for port 8080, and a second call for the
same port return the same hostname. Requests to the URL need your DigitalOcean
token as a Bearer header; it is not an anonymous link.

The sandbox listens on the default preview ports when create omits
`ingress_ports` (8642, 8080, 9090, 8000, 9000). Pass `ingress_ports=[...]` to
replace that list (at most 5). Bind your app to 0.0.0.0 on the chosen port.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os
import time

import requests

from pydo import Sandbox
from pydo.sandbox import SandboxError

PORT = 8080
TOKEN = os.environ["DIGITALOCEAN_ACCESS_TOKEN"]

with Sandbox.create(ingress_ports=[PORT]) as sbx:
    # 1. Start a tiny HTTP server in the sandbox.
    server = sbx.commands.start(
        "python3",
        args=[
            "-c",
            (
                "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
                "class H(BaseHTTPRequestHandler):\n"
                "    def do_GET(self):\n"
                "        self.send_response(200)\n"
                "        self.end_headers()\n"
                "        self.wfile.write(b'hello from the sandbox')\n"
                "    def log_message(self, *a): pass\n"
                "HTTPServer(('0.0.0.0', %d), H).serve_forever()\n" % PORT
            ),
        ],
    )
    try:
        time.sleep(1)

        # 2. Publish the preview URL and wait until it is ready.
        preview = sbx.get_preview_url(PORT)
        print("preview:", preview.url, preview.state)

        # 3. The same port keeps the same hostname.
        again = sbx.get_preview_url(PORT, wait=False)
        print("same   :", again.url == preview.url)

        # 4. Hit the URL with the team token.
        response = requests.get(
            preview.url,
            headers={"Authorization": "Bearer %s" % TOKEN},
            timeout=30,
        )
        print("fetch  :", response.status_code, response.text)
    finally:
        try:
            server.kill("SIGKILL")
        except SandboxError:
            pass
