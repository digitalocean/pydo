"""Open an interactive shell in a sandbox from your terminal.

    python examples/sandbox/17_shell.py

Run it from a real terminal, not a pipe. Try `ls /workspace`, then `exit`.
The script prints the shell's exit code and deletes the sandbox.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox

with Sandbox.create() as sbx:
    print("Opening a shell. Try `ls /workspace`, then `exit`.")
    code = sbx.shell()
    print("shell exited with code", code)
