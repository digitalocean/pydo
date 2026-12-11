"""A keep_alive PTY: start, detach, list, reattach, then kill.

    python examples/sandbox/26_keep_alive.py

With ``keep_alive=True`` the guest PTY keeps running after you close the stream,
so you can list it by exec id, attach again for new output, and kill it when
finished. You should see a started exec id, a couple of ``tick-N`` lines, the
same id in ``exec.list()``, more ticks after ``attach``, then an empty list
after ``kill``.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox

with Sandbox.create() as sbx:
    # 1. Start a long-running PTY that survives disconnect.
    session = sbx.exec.start(
        ["bash", "-lc", "i=0; while :; do i=$((i+1)); echo tick-$i; sleep 1; done"],
        pty=True,
        keep_alive=True,
    )
    exec_id = session.exec_id
    print("started keep_alive exec", exec_id)

    # 2. Read a little output, then close the stream. The process keeps running.
    ticks = 0
    for event in session:
        if event.type in ("stdout", "stderr"):
            print(event.text, end="")
            if "tick-" in event.text:
                ticks += 1
            if ticks >= 2:
                break
    session.close()
    print("detached; exec", exec_id, "still running")

    # 3. List keep_alive PTYs and find this one.
    listed = sbx.exec.list()
    print(
        "listed:",
        [{"exec_id": e.exec_id, "argv": e.argv, "workdir": e.workdir} for e in listed],
    )
    if not any(e.exec_id == exec_id for e in listed):
        raise SystemExit("expected %s in exec.list()" % exec_id)

    # 4. Reattach and read more ticks from now on (no scrollback).
    again = sbx.exec.attach(exec_id)
    ticks = 0
    for event in again:
        if event.type in ("stdout", "stderr"):
            print(event.text, end="")
            if "tick-" in event.text:
                ticks += 1
            if ticks >= 2:
                break
    again.close()
    print("reattached and read", ticks, "more ticks")

    # 5. Kill the keep_alive PTY so it does not sit until the sandbox is deleted.
    sbx.exec.kill(exec_id)
    print("killed", exec_id, "; remaining:", sbx.exec.list())
