"""Mount a Spaces or S3 bucket into a sandbox with FUSE.

    SPACES_BUCKET=my-bucket SPACES_ENDPOINT=https://nyc3.digitaloceanspaces.com \\
    SPACES_ACCESS_KEY=... SPACES_SECRET_KEY=... python examples/sandbox/22_mounts.py

You should see the bucket's files listed under /workspace/data, read-only. Needs a
team enrolled for S3 mounts. Without the SPACES_* variables the script says what
is missing and exits.

mounts takes up to 8. path is a plain absolute path below /workspace, bucket is
the name only, endpoint is an https:// URL, and prefix limits the mount to a
folder in the bucket. The keys are used for the mount only: they are not put in
the sandbox environment and are never returned by the API. mounts cannot be
combined with restore_from_snapshot_id.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os
import sys

from pydo import Sandbox

names = ("SPACES_BUCKET", "SPACES_ENDPOINT", "SPACES_ACCESS_KEY", "SPACES_SECRET_KEY")
if not all(os.environ.get(n) for n in names):
    print("Set " + ", ".join(names) + " to run this example.")
    sys.exit(0)

mount = {
    "path": "/workspace/data",
    "bucket": os.environ["SPACES_BUCKET"],
    "endpoint": os.environ["SPACES_ENDPOINT"],
    "access_key": os.environ["SPACES_ACCESS_KEY"],
    "secret_key": os.environ["SPACES_SECRET_KEY"],
    "read_only": True,
}

with Sandbox.create(mounts=[mount]) as sbx:
    print(sbx.exec("ls -la /workspace/data | head -20", check=True).stdout.strip())
    write = sbx.exec("touch /workspace/data/x 2>&1")
    print(
        f"write    : exit {write.exit_code} (read-only mount): {write.stdout.strip()}"
    )
