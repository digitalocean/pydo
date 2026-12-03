"""Roll a sandbox back to one of its own snapshots, keeping the same sandbox id.

    python examples/sandbox/20_rollback.py

You should see eight steps: create a sandbox, snapshot it, change files, check
the changes are there, roll back, check the changes are gone, then delete the
snapshot and the sandbox.

rollback restores the boot disk and memory from the snapshot and returns once
the sandbox is running again. Running commands end and in-flight file transfers
are cancelled. The snapshot must be a COMPLETE snapshot of this same sandbox. A
sandbox with a workspace cannot be rolled back.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import time

from pydo import Sandbox

# Shows the three files this example plays with, on one line.
SHOW = (
    'for f in keep.txt remove-me.txt new.txt; do printf "%s=%s  " "$f" '
    '"$(cat /workspace/$f 2>/dev/null || echo "(missing)")"; done'
)


def files(sbx):
    return sbx.exec(SHOW, check=True).stdout.strip()


def expect(label, got, wanted):
    if got != wanted:
        raise SystemExit(f'{label}: expected "{wanted}" but got "{got}"')


# 1. Create the sandbox. The with block deletes it at the end, also on errors (8).
print("1. create a sandbox")
with Sandbox.create() as sbx:
    print("   sandbox", sbx.sandbox_id)
    sbx.exec(
        "echo original > /workspace/keep.txt && echo doomed > /workspace/remove-me.txt",
        check=True,
    )
    before = files(sbx)
    print("   state   ", before)

    # 2. Snapshot it. The snapshot is what we will roll back to.
    print("2. create a snapshot and wait until it is ready")
    snap = sbx.create_snapshot(name=f"example-{int(time.time())}", ttl="1h")
    try:
        snap.wait_until_ready()
        print("   snapshot", snap.snapshot_id, snap.state)

        # 3. Change things: edit one file, delete another, add a new one.
        print("3. make changes")
        sbx.exec(
            "echo changed > /workspace/keep.txt && rm /workspace/remove-me.txt "
            "&& echo added > /workspace/new.txt",
            check=True,
        )

        # 4. The changes are there.
        print("4. verify the changes are there")
        changed = files(sbx)
        print("   state   ", changed)
        expect(
            "after the changes",
            changed,
            "keep.txt=changed  remove-me.txt=(missing)  new.txt=added",
        )

        # 5. Roll back. The sandbox keeps its id.
        print("5. roll back to the snapshot")
        info = sbx.rollback(snap.snapshot_id)
        print(
            "   same id",
            info.sandbox_id == sbx.sandbox_id,
            f"state {info.state}, restored from {info.restored_from_snapshot_id}",
        )

        # 6. The changes are gone: the files are as they were at the snapshot.
        print("6. verify the changes are gone")
        restored = files(sbx)
        print("   state   ", restored)
        expect("after the rollback", restored, before)
        print("   ok: the sandbox is back to its snapshot state")
    finally:
        # 7. The snapshot costs storage, so it is always deleted.
        print("7. delete the snapshot:", snap.delete())
print("8. the sandbox is deleted")
