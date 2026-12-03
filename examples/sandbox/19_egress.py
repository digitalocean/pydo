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


def probe(url: str) -> str:
    return f"curl -sS -m 10 -o /dev/null -w 'HTTP %{{http_code}}' {url}"


with Sandbox.create(network={"allow_hosts": ["api.github.com"]}) as sbx:
    ok = sbx.exec(probe("https://api.github.com"))
    print(
        "allowed  : api.github.com",
        ok.exit_code,
        ok.stdout.strip() or ok.stderr.strip(),
    )
    no = sbx.exec(probe("https://example.com"))
    print(
        "denied   : example.com    ",
        no.exit_code,
        no.stdout.strip() or no.stderr.strip(),
    )

# Bad combinations are refused before a request is sent.
try:
    Sandbox.create(
        network={"allow_hosts": ["a.example.com"]}, allow_internet_access=False
    )
except SandboxError as err:
    print("refused  :", err)
