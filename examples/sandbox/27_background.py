"""A background process: start, detach, look it up, follow its output, kill it.

    python examples/sandbox/27_background.py

With ``background=True`` the call returns a ``Process`` once the command has
started, and the command keeps running. You should see an exec id, the process
listed as running, the output it wrote so far (replayed from the start), then
the exit code of a command that was killed.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox

with Sandbox.create() as sbx:
    # 1. Start a long-running command. This does not wait for it.
    proc = sbx.exec(
        "i=0; while :; do i=$((i+1)); echo tick-$i; sleep 1; done", background=True
    )
    print("started", proc.exec_id, "running:", proc.running)

    # 2. Find it again by id, as another client or a later run would.
    same = sbx.processes.get(proc.exec_id)
    print("listed:", [(p.exec_id, p.state) for p in sbx.processes.list()])

    # 3. Read its output: replayed from the start, then live.
    ticks = 0
    for event in same.events():
        if event.type == "stdout":
            print(event.text, end="")
            ticks += 1
        if ticks >= 3:
            break

    # 4. Kill it and collect the rest of the output and the exit code.
    same.kill()
    result = same.wait(on_stdout=lambda text: print(text, end=""))
    print("exit code", result.exit_code, "| refreshed state:", proc.refresh().state)
