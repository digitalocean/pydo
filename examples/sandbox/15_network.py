"""Control outbound network access, and pass secrets as environment variables.

    python examples/sandbox/15_network.py

You should see an outbound request fail in a sandbox created with
`allow_internet_access=False` while `exec` still works, the same request
succeed in a default sandbox, and a secret set with `env_vars` read back
inside the sandbox.

Notes:
- `allow_internet_access=False` limits egress to the platform file-transfer
  host. A bare sandbox accepts only this on/off choice; allow lists of hosts
  are in 19_egress.py. This SDK has no separate `egress` or `secrets` option.
- `env_vars` values are secrets: the API never returns them, so they do not
  show up in `get_info()`.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox

# 1. No internet: outbound fails, exec still works.
with Sandbox.create(allow_internet_access=False) as sbx:
    print("no internet, exec works:", sbx.exec("echo still here").stdout.strip())
    print(
        "no internet, request   :",
        sbx.exec(
            "curl -sf -m 8 -o /dev/null https://example.com && echo reachable || echo blocked"
        ).stdout.strip(),
    )

# 2. Default: outbound works.
with Sandbox.create() as sbx:
    print(
        "default, request       :",
        sbx.exec(
            "curl -sf -m 8 -o /dev/null https://example.com && echo reachable || echo blocked"
        ).stdout.strip(),
    )

# 3. A secret as an environment variable.
with Sandbox.create(env_vars={"API_KEY": "s3cr3t-value"}) as sbx:
    print(
        "inside the sandbox     :", sbx.exec('echo "API_KEY=$API_KEY"').stdout.strip()
    )
    print("in get_info()          :", "API_KEY" in repr(sbx.get_info()))
