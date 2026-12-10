"""Egress allow lists: a sandbox that can reach only the hosts you name.

    python examples/sandbox/19_egress.py

You should see a request to an allowed host succeed and a request to any other
host fail.

network is set when the sandbox is created and cannot change afterward. It is
not returned when you get the sandbox. A non-empty allow_hosts or allow_ips
turns on a default-deny proxy; the platform file-transfer host stays reachable.
allow_hosts takes domains (api.github.com, *.example.com), allow_ips takes exact
addresses. vpc_uuid (and subnet_uuid) route egress through one of your VPCs. Do
not combine network with allow_internet_access=False.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import SandboxError

# 1. Create a sandbox that may reach only api.github.com.
with Sandbox.create(network={"allow_hosts": ["api.github.com"]}) as sbx:
    # 2. An allowed host: expect HTTP 200 and exit code 0.
    allowed = sbx.exec(
        "curl -sS -m 10 -o /dev/null -w 'HTTP %{http_code}' https://api.github.com"
    )
    print(
        "allowed:", allowed.exit_code, allowed.stdout.strip() or allowed.stderr.strip()
    )

    # 3. Any other host: expect curl to fail.
    denied = sbx.exec(
        "curl -sS -m 10 -o /dev/null -w 'HTTP %{http_code}' https://example.com"
    )
    print("denied :", denied.exit_code, denied.stdout.strip() or denied.stderr.strip())
    if allowed.exit_code != 0:
        raise SystemExit("the allowed host could not be reached")
    if denied.exit_code == 0:
        raise SystemExit("example.com was reachable, but it should be blocked")

# 4. Bad combinations are refused before any request is sent.
try:
    Sandbox.create(
        network={"allow_hosts": ["a.example.com"]}, allow_internet_access=False
    )
except SandboxError as err:
    print("refused:", err)
