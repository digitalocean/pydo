"""List your sandboxes, and delete the old ones if you say so.

    python examples/agent_sandbox/13_cleanup.py                      # dry run
    MAX_AGE_HOURS=24 DELETE=1 python examples/agent_sandbox/13_cleanup.py

You should see one line per sandbox: id, template, state, kind and age, then a count of the ones older
than MAX_AGE_HOURS (default 24). Nothing is deleted unless DELETE=1.

`Sandbox.list()` returns an AgentSandbox for each sandbox with an agent and a bare Sandbox for the
rest, and this deletes both kinds (`box.kind` tells them apart). It sees every sandbox your token can see, including other people's on a shared team,
so read the dry run before you delete.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os
from datetime import datetime, timedelta, timezone

from pydo import Sandbox

max_age = timedelta(hours=float(os.environ.get("MAX_AGE_HOURS", "24")))
now = datetime.now(timezone.utc)


old = []
sessions = list(Sandbox.list())
try:
    for box in sessions:
        created = box.info.created_at
        print(
            f"{box.sandbox_id}  {box.template}  {box.state}  {box.kind}  age {now - created if created else '?'}"
        )
        if created and now - created > max_age:
            old.append(box)

    print(f"\n{len(sessions)} sandbox(es), {len(old)} older than {max_age}.")
    if os.environ.get("DELETE") == "1":
        for box in old:
            print("deleted:", box.sandbox_id, box.kill())
    elif old:
        print("Run again with DELETE=1 to delete them.")
finally:
    for box in sessions:
        box.close()
