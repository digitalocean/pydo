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

# 1. Create the sandbox and three small files. The with block deletes the
#    sandbox at the end, also on errors.
print("1. create a sandbox")
with Sandbox.create() as sbx:
    print("   sandbox", sbx.sandbox_id)
    sbx.exec(
        "echo original > /workspace/keep.txt && echo doomed > /workspace/remove-me.txt",
        check=True,
    )
    before = sbx.exec(
        "for f in keep.txt remove-me.txt new.txt; do "
        'echo "$f=$(cat /workspace/$f 2>/dev/null || echo missing)"; done',
        check=True,
    ).stdout.split()
    print("   state   ", before)

    # 2. Snapshot it. This is the state we will roll back to.
    print("2. create a snapshot and wait until it is ready")
    snap = sbx.create_snapshot(name=f"example-{int(time.time())}", ttl="1h")
    try:
        snap.wait_until_ready()
        print("   snapshot", snap.snapshot_id, snap.state)

        # 3. Make changes: edit one file, delete another, add a new one.
        print("3. make changes")
        sbx.exec(
            "echo changed > /workspace/keep.txt && rm /workspace/remove-me.txt "
            "&& echo added > /workspace/new.txt",
            check=True,
        )

        # 4. Check the changes are there.
        print("4. check the changes are there")
        changed = sbx.exec(
            "for f in keep.txt remove-me.txt new.txt; do "
            'echo "$f=$(cat /workspace/$f 2>/dev/null || echo missing)"; done',
            check=True,
        ).stdout.split()
        print("   state   ", changed)
        if changed != ["keep.txt=changed", "remove-me.txt=missing", "new.txt=added"]:
            raise SystemExit("the changes are not there: " + str(changed))

        # 5. Roll back. The sandbox keeps its id.
        print("5. roll back to the snapshot")
        info = sbx.rollback(snap.snapshot_id)
        print("   same id:", info.sandbox_id == sbx.sandbox_id, "state", info.state)

        # 6. Check the changes are gone: files are as they were at the snapshot.
        print("6. check the changes are gone")
        restored = sbx.exec(
            "for f in keep.txt remove-me.txt new.txt; do "
            'echo "$f=$(cat /workspace/$f 2>/dev/null || echo missing)"; done',
            check=True,
        ).stdout.split()
        print("   state   ", restored)
        if restored != before:
            raise SystemExit("the rollback did not restore the files: " + str(restored))
        print("   ok: the sandbox is back to its snapshot state")
    finally:
        # 7. The snapshot costs storage, so it is always deleted.
        print("7. delete the snapshot:", snap.delete())
print("8. the sandbox is deleted")
