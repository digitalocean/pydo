"""Run background commands: start, list, attach, signal, wait.

    python examples/sandbox/12_commands.py

You should see a long-running command start with a pid, show up in the list,
print some output when you attach to it, stop after a signal, and a short
command (`sleep 2`) that you wait for with its exit code.

Known limits of the commands API: output can only be read while a command
runs, so `commands.run` on a command that exits at once can fail with a 404
(use `sbx.exec` for those); and stdin on commands answers 404 (use
`sbx.exec.start` for stdin, see example 4). That is why the commands below are
long-running or begin with a `sleep`.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import time

from pydo import Sandbox
from pydo.sandbox import SandboxError

with Sandbox.create() as sbx:
    # 1. Start a command that keeps running. start() returns as soon as it has a pid.
    server = sbx.commands.start(
        "bash", args=["-lc", "while true; do echo tick; sleep 1; done"]
    )
    print("started pid:", server.pid)

    try:
        # 2. List what is running.
        for c in sbx.commands.list():
            print("running    :", c.pid, c.cmd)

        # 3. Attach by pid (a new handle, no request) and read a little output.
        #    Leaving the loop disconnects; the command keeps running.
        handle = sbx.commands.connect(server.pid)
        seen = 0
        for event in handle.stream():
            if event.type == "stdout":
                print("output     :", event.text.strip())
                seen += 1
            if seen == 2:
                break

        # 4. Stop it. SIGTERM is the default; SIGKILL is the other choice.
        handle.kill("SIGTERM")
        time.sleep(1)
        left = [c.pid for c in sbx.commands.list()]
        print("still there:", server.pid in left)
    finally:
        # Make sure it is gone, whatever happened above.
        try:
            server.kill("SIGKILL")
        except SandboxError:
            pass

    # 5. Wait for a command that finishes. The sleep keeps it alive long
    #    enough for the stream to attach.
    short = sbx.commands.start("bash", args=["-lc", "sleep 2; echo done; exit 3"])
    result = short.wait()
    print("waited     :", repr(result.stdout.strip()), "exit code", result.exit_code)
