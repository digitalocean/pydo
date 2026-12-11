"""Make a retried create safe with an idempotency key.

    python examples/sandbox/26_idempotency.py

You should see two creates with the same key return the same sandbox, a create with a
different body and the same key fail with a 422, and two forks with one key return the
same forks.

Sandbox.create and Workspace.create send a new random key on every call by default, so
a retry inside one call is safe without any work. To make a retry safe across calls or
processes, pass your own idempotency_key. Within 24 hours the same key and arguments
return the first result; the same key with different arguments raises
InvalidRequestError (422). fork and rollback send no key unless you pass one, because a
replayed fork returns the earlier forks instead of starting new ones.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import uuid

from pydo import Sandbox
from pydo.sandbox import InvalidRequestError, Snapshot

key = str(uuid.uuid4())
created = []
snapshot_ids = set()
try:
    # 1. Create twice with the same key. The second call returns the first sandbox.
    first = Sandbox.create(idempotency_key=key)
    created.append(first)
    second = Sandbox.create(idempotency_key=key)
    created.append(second)
    print("same key  :", first.sandbox_id == second.sandbox_id, first.sandbox_id)

    # 2. Reuse the key with a different body. The API refuses it.
    try:
        other = Sandbox.create(idempotency_key=key, env_vars={"CHANGED": "1"})
        created.append(other)
    except InvalidRequestError as err:
        print("diff body :", err.status, err.code)

    # 3. Fork twice with one key. The second call returns the same forks.
    fork_key = str(uuid.uuid4())
    a = first.fork(1, idempotency_key=fork_key)
    b = first.fork(1, idempotency_key=fork_key)
    for result in a + b:
        if result.sandbox:
            created.append(result.sandbox)
        if result.snapshot_id:
            snapshot_ids.add(result.snapshot_id)
    same = [r.sandbox.sandbox_id for r in a if r.sandbox] == [
        r.sandbox.sandbox_id for r in b if r.sandbox
    ]
    print("fork twice:", same)
finally:
    # 4. Delete everything. A sandbox you did not create twice is deleted once.
    seen = set()
    for sbx in created:
        if sbx.sandbox_id not in seen:
            seen.add(sbx.sandbox_id)
            try:
                sbx.kill()
            except Exception as err:  # pylint: disable=broad-except
                print("kill failed:", sbx.sandbox_id, err)
        sbx.close()
    for snapshot_id in snapshot_ids:
        Snapshot.delete(snapshot_id)
