"""Snapshot a sandbox, wait for it, fetch it, delete it.

    python examples/sandbox/07_snapshots.py

You should see the snapshot go from creating to complete, a get by id, a note
that listing snapshots is not available yet on the test API, and its deletion.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import time

from pydo import Sandbox
from pydo.sandbox import NotFoundError, Snapshot

# Snapshot names are 1 to 63 lowercase letters, digits and hyphens. Make it unique.
name = f"example-{int(time.time())}"

# 1. Create a sandbox with some state in it.
with Sandbox.create() as sbx:
    sbx.exec("echo saved state > /tmp/state.txt", check=True)

    # 2. Take a snapshot. It starts in the creating state.
    snap = sbx.create_snapshot(name=name, ttl="1h")
    try:
        print("created :", snap.snapshot_id, snap.state)
        # 3. Wait until it is complete.
        snap.wait_until_ready()
        print("ready   :", snap.state)

        # 4. Fetch it again by id.
        again = Snapshot.get(snap.snapshot_id)
        print("get     :", again.name, again.state)
        again.close()

        # 5. List snapshots (the test API may answer 404).
        try:
            names = [s.name for s in Snapshot.list(sandbox_id=sbx.sandbox_id)]
            print("list    :", names)
        except NotFoundError as err:
            # Known on the internal test API: listing answers 404.
            print(
                "list    : snapshot list is not available yet",
                f"(request_id={err.request_id})",
            )
    finally:
        # 6. Always delete the snapshot; it costs storage.
        print("deleted :", snap.delete())
