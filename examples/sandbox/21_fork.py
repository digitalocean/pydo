"""Fork a sandbox: start copies of its current state.

    python examples/sandbox/21_fork.py

You should see two forks start, each already holding the file written before the
fork, and the one snapshot they share.

fork(count) takes 1 to 4. Every fork starts from one snapshot that you own: it
counts against your snapshot quota until you delete it, and deleting it does not
affect the forks. A fork that cannot start comes back as an error in its place
while the others start, so check each result. The source must be running or
paused and have no workspace. A retry creates new forks.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import Snapshot

# 1. Create a sandbox and write a file in it.
with Sandbox.create() as source:
    source.exec("echo 'written before the fork' > /workspace/note.txt", check=True)

    # 2. Fork it twice. Each fork starts from the same snapshot.
    forks = source.fork(2)
    started = [f.sandbox for f in forks if f.sandbox]
    snapshot_id = next((f.snapshot_id for f in forks if f.snapshot_id), None)
    try:
        # 3. Read the file in each fork. A fork that failed has an error instead.
        for i, f in enumerate(forks):
            if f.error:
                print(f"fork {i}   : did not start: {f.error.id}: {f.error.message}")
                continue
            note = f.sandbox.exec("cat /workspace/note.txt", check=True)
            print(f"fork {i}   : {f.sandbox.sandbox_id}  note: {note.stdout.strip()}")
        print("snapshot :", snapshot_id, "(shared by the forks)")
    finally:
        # 4. Delete the forks and the shared snapshot.
        for sbx in started:
            sbx.kill()
            sbx.close()
        if snapshot_id:
            print("deleted  : snapshot", Snapshot.delete(snapshot_id))
