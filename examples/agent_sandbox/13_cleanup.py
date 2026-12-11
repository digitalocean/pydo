"""List your agent sandboxes, and delete the old ones that are still alive if you say so.

    python examples/agent_sandbox/13_cleanup.py                      # dry run
    MAX_AGE_HOURS=24 DELETE=1 python examples/agent_sandbox/13_cleanup.py

You should see one line per agent sandbox: id, state and age, then a count of the ones older
than MAX_AGE_HOURS (default 24). Nothing is deleted unless DELETE=1.

It sees every agent sandbox your token can see, including other people's on a shared team, so
read the dry run before you delete. The age comes from the sandbox record, which the session list
does not carry, so the script reads each one with `get_info()`. An age of `?` means that record
could not be read: the session outlived its sandbox.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os
from datetime import datetime, timedelta, timezone

from pydo import Sandbox
from pydo.sandbox import SandboxError

max_age = timedelta(hours=float(os.environ.get("MAX_AGE_HOURS", "24")))
now = datetime.now(timezone.utc)


def created_at(box):
    """The sandbox's creation time, or None when it cannot be read (it may be gone)."""
    try:
        return box.get_info().created_at
    except SandboxError:
        return None


old = []
sessions = list(Sandbox.list(kind="session"))
try:
    for box in sessions:
        created = created_at(box)
        print(
            f"{box.session_id}  {box.status}  age {now - created if created else '?'}"
        )
        if created and now - created > max_age:
            old.append(box)

    print(f"\n{len(sessions)} agent sandbox(es), {len(old)} older than {max_age}.")
    if os.environ.get("DELETE") == "1":
        for box in old:
            print("deleted:", box.session_id, box.kill())
    elif old:
        print("Run again with DELETE=1 to delete them.")
finally:
    if sessions:
        sessions[0].close()  # the sandboxes share one connection
