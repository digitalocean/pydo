"""Use a SandboxClient: one token and API address for many calls.

    python examples/sandbox/16_client.py

You should see a sandbox created through the client, fetched, found in the
list and deleted, all with the token and API address you gave the client. Then
a call to `Sandbox.get` with a wrong `token=` fails with `AuthenticationError` while the client
itself keeps working.

The client reads nothing from the environment by itself; this script passes
the values in. That is useful when you hold several tokens, or take them from
a secret store instead of the environment.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os

from pydo import Sandbox
from pydo.sandbox import AuthenticationError, NotFoundError, SandboxClient

# 1. Make a client with an explicit token and API address.
client = SandboxClient(
    token=os.environ["DIGITALOCEAN_ACCESS_TOKEN"],
    api_url=os.environ.get("DIGITALOCEAN_API_URL"),  # None means the public API
)

# 2. Create a sandbox through the client.
sbx = client.Sandbox.create()
try:
    print("created :", sbx.sandbox_id)
    print("exec    :", sbx.exec("echo from the client").stdout.strip())
    print("get     :", client.Sandbox.get(sbx.sandbox_id).state)
    print(
        "in list :", any(s.sandbox_id == sbx.sandbox_id for s in client.Sandbox.list())
    )

    # 3. A token passed to one call wins over the environment for that call only.
    #    The client's own methods take no token: use the Sandbox class for that.
    try:
        Sandbox.get(sbx.sandbox_id, token="not-a-real-token")
    except AuthenticationError as err:
        print("bad token:", type(err).__name__, "request_id", err.request_id)
    print("client still works:", client.Sandbox.get(sbx.sandbox_id).state)
finally:
    # 4. Always delete the sandbox, then check it is gone.
    print("deleted :", client.Sandbox.kill(sbx.sandbox_id))
    sbx.close()
    try:
        client.Sandbox.get(sbx.sandbox_id)
    except NotFoundError:
        print("gone    : NotFoundError")
