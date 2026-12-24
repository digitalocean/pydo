"""Background exec: start, disconnect, list, get, attach, kill.

    python examples/sandbox/29_background_exec.py

Prefer this over ``commands.start`` (deprecated). You should see an exec id,
the exec in the list while running, its state from get, replayed/live output
on attach, then a kill.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import time

from pydo import Sandbox
from pydo.sandbox import SandboxError

with Sandbox.create() as sbx:
    # 1. Start in the background. The stream begins with `started` (exec_id);
    #    closing the session leaves the process running.
    session = sbx.exec.start(
        "bash -lc 'for i in 1 2 3 4 5 6 7 8 9 10; do echo tick $i; sleep 1; done; sleep 300'",
        background=True,
    )
    exec_id = session.exec_id
    print("started exec:", exec_id)
    session.close()

    try:
        # 2. List background (and keep-alive) execs.
        for info in sbx.exec.list():
            print("list       :", info.exec_id, info.state, info.background)

        # 3. Get one by id: state while running, exit_code once exited.
        got = sbx.exec.get(exec_id)
        print("get        :", got.state, "background=", got.background)

        # 4. Attach: for a background exec, retained output is replayed first.
        attached = sbx.exec.attach(exec_id)
        seen = 0
        for event in attached.events():
            if event.type == "truncated":
                print("truncated : dropped", event.dropped_bytes, "bytes")
            elif event.type == "stdout":
                print("output     :", event.text.strip())
                seen += 1
            if seen == 2:
                break
        attached.close()

        # 5. Kill it.
        sbx.exec.kill(exec_id)
        time.sleep(1)
        after = sbx.exec.get(exec_id)
        print("after kill :", after.state, "exit_code=", after.exit_code)
    finally:
        try:
            sbx.exec.kill(exec_id)
        except SandboxError:
            pass
