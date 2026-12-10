"""Create a sandbox, run a command in it, print the result, delete the sandbox.

    python examples/sandbox/01_hello.py

You should see the sandbox id, the output of `echo` and `uname -a`, exit code 0
and ok True, then a line saying the sandbox was deleted.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox

# 1. Create a sandbox. The `with` block deletes it at the end, even on an error or Ctrl-C.
with Sandbox.create() as sbx:
    print(f"sandbox {sbx.sandbox_id} is {sbx.state}")

    # 2. Run a command and wait for it.
    result = sbx.exec("echo hello from the sandbox; uname -a")
    # 3. Print what came back.
    print("stdout   :", result.stdout.strip())
    print("exit code:", result.exit_code)
    print("ok       :", result.ok)

# 4. The sandbox is gone once the `with` block ends.
print("sandbox deleted")
