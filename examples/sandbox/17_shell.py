"""Open an interactive shell in a sandbox from your terminal.

    python examples/sandbox/17_shell.py

Run it from a real terminal, not a pipe. Try `ls /workspace`, then `exit`.
The script prints the shell's exit code and deletes the sandbox.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox

# 1. Create a sandbox. The `with` block deletes it at the end.
with Sandbox.create() as sbx:
    # 2. Open a shell on your terminal. It returns the shell's exit code.
    print("Opening a shell. Try `ls /workspace`, then `exit`.")
    code = sbx.shell()
    print("shell exited with code", code)
