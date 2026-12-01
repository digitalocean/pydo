"""List your agent sessions, and destroy the old ones that are still alive if you say so.

    python examples/agent_sandbox/13_cleanup.py                      # dry run
    MAX_AGE_HOURS=24 DELETE=1 python examples/agent_sandbox/13_cleanup.py

You should see one line per session: id, status and age, then a count of the sessions older
than MAX_AGE_HOURS (default 24) that are not already destroyed. Nothing is destroyed unless DELETE=1.

It sees every session your token can see, including other people's on a shared team, so read
the dry run before you destroy. A session with the status SESSION_STATUS_DESTROYED needs
nothing more, so this script skips it.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os
import re
from datetime import datetime, timedelta, timezone

from pydo import Sandbox

max_age = timedelta(hours=float(os.environ.get("MAX_AGE_HOURS", "24")))
now = datetime.now(timezone.utc)


def created_at(box):
    """The session's creation time, or None. The API sends nanoseconds; Python reads microseconds."""
    raw = (box.agent.info or {}).get("created_at")
    if not raw:
        return None
    raw = re.sub(r"(\.\d{6})\d*", r"\1", raw.replace("Z", "+00:00"))
    return datetime.fromisoformat(raw)


old = []
sessions = list(Sandbox.list(kind="session"))
try:
    for box in sessions:
        created = created_at(box)
        print(
            f"{box.session_id}  {box.status}  age {now - created if created else '?'}"
        )
        alive = box.status != "SESSION_STATUS_DESTROYED"
        if alive and created and now - created > max_age:
            old.append(box)

    print(f"\n{len(sessions)} session(s), {len(old)} alive and older than {max_age}.")
    if os.environ.get("DELETE") == "1":
        for box in old:
            print("destroyed:", box.session_id, box.kill())
    elif old:
        print("Run again with DELETE=1 to destroy them.")
finally:
    if sessions:
        sessions[0].close()  # the sessions share one connection
