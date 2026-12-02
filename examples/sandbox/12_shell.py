"""Interactive shell into a DigitalOcean Sandbox (MSANDBOX-777).

    export DIGITALOCEAN_ACCESS_TOKEN=...
    # optional: export DIGITALOCEAN_API_URL=...
    python examples/sandbox/12_shell.py [sandbox-id]

With no sandbox-id, creates a temporary coding-base sandbox, opens a shell,
then deletes it on exit.
"""

import sys

from pydo.sandbox import Sandbox


def main() -> None:
    sandbox_id = sys.argv[1] if len(sys.argv) > 1 else None
    if sandbox_id:
        sbx = Sandbox.get(sandbox_id)
        try:
            sbx.shell()
        finally:
            sbx.close()
        return

    with Sandbox.create() as sbx:
        print(
            f"sandbox {sbx.sandbox_id} ready — type to interact, Ctrl-D or exit to leave",
            file=sys.stderr,
        )
        sbx.shell()


if __name__ == "__main__":
    main()
