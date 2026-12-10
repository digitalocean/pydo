"""Start a new sandbox from a snapshot: the memory and disk come back as they were.

    python examples/sandbox/18_restore.py

You should see a file written in the first sandbox, a snapshot taken, and a
second sandbox that already has the file when it starts.

Pass restore_from_snapshot_id to start from a snapshot. size must match the
source sandbox (pass it if the source did not use the default). env_vars must be
empty: the snapshot keeps its environment.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import time

from pydo import Sandbox

name = f"example-{int(time.time())}"

# 1. Create the first sandbox and write a file in it.
with Sandbox.create() as source:
    source.exec("echo 'from the first sandbox' > /workspace/note.txt", check=True)
    print("source   :", source.sandbox_id)

    # 2. Snapshot it and wait until the snapshot is ready.
    snap = source.create_snapshot(name=name, ttl="1h")
    try:
        snap.wait_until_ready()
        print("snapshot :", snap.snapshot_id, snap.state)

        # 3. Start a new sandbox from the snapshot and read the file.
        with Sandbox.create(restore_from_snapshot_id=snap.snapshot_id) as copy:
            print("restored :", copy.sandbox_id)
            note = copy.exec("cat /workspace/note.txt", check=True)
            print("file     :", note.stdout.strip())
    finally:
        # 4. Always delete the snapshot; it costs storage.
        print("deleted  :", snap.delete())
