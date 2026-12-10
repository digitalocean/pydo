"""Mount one Spaces or S3 bucket twice, read-only and read-write, and use both.

    SPACES_BUCKET=my-bucket SPACES_ENDPOINT=https://nyc3.digitaloceanspaces.com \\
    SPACES_ACCESS_KEY=... SPACES_SECRET_KEY=... python examples/sandbox/22_mounts.py

Needs a team enrolled for S3 mounts and a bucket you can write to. SPACES_PREFIX
is optional and limits both mounts to a folder in the bucket. Without the
SPACES_* variables the script says what is missing and exits. You should see a
write to the read-only mount fail, a write to the read-write mount work, the file
in the listing, then the file removed again and the sandbox deleted.

mounts takes up to 8. path is a plain absolute path below /workspace, bucket is
the name only, endpoint is an https:// URL, and prefix limits the mount to a
folder in the bucket. The keys are used for the mount only: they are not put in
the sandbox environment and are never returned by the API. mounts cannot be
combined with restore_from_snapshot_id.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os
import sys
import time

from pydo import Sandbox

names = ("SPACES_BUCKET", "SPACES_ENDPOINT", "SPACES_ACCESS_KEY", "SPACES_SECRET_KEY")
if not all(os.environ.get(n) for n in names):
    print("Set " + ", ".join(names) + " to run this example.")
    sys.exit(0)

bucket = {
    "bucket": os.environ["SPACES_BUCKET"],
    "endpoint": os.environ["SPACES_ENDPOINT"],
    "access_key": os.environ["SPACES_ACCESS_KEY"],
    "secret_key": os.environ["SPACES_SECRET_KEY"],
}
if os.environ.get("SPACES_PREFIX"):
    bucket["prefix"] = os.environ["SPACES_PREFIX"]

RO = "/workspace/readonly"
RW = "/workspace/readwrite"
name = f"sandbox-example-{int(time.time())}.txt"

# 1. Create a sandbox with the bucket mounted twice: once read-only, once read-write.
#    The with block deletes the sandbox at the end, also on errors (6).
print("1. create a sandbox with two mounts")
with Sandbox.create(
    mounts=[
        {"path": RO, "read_only": True, **bucket},
        {"path": RW, "read_only": False, **bucket},
    ]
) as sbx:
    try:
        print("   sandbox", sbx.sandbox_id)
        print("  ", RO, " read-only")
        print("  ", RW, " read-write")

        # 2. Writing to the read-only mount fails.
        print("2. write to the read-only mount (this should fail)")
        denied = sbx.exec(f"echo hello > {RO}/{name}")
        print(
            f"   exit {denied.exit_code}:",
            denied.stderr.strip() or denied.stdout.strip(),
        )
        if denied.exit_code == 0:
            raise SystemExit(
                "the write to the read-only mount worked, which it should not"
            )

        # 3. Writing to the read-write mount works.
        print("3. write to the read-write mount (this should work)")
        sbx.exec(f"echo hello > {RW}/{name}", check=True)
        print("   wrote", f"{RW}/{name}")

        # 4. List the read-write mount: the file is there.
        print("4. list the read-write mount")
        listing = sbx.exec(f"ls -la {RW}", check=True).stdout
        print("\n".join("   " + line for line in listing.rstrip().splitlines()))
        if name not in listing:
            raise SystemExit(f"{name} is not in the listing")

        # 5. Delete the file from the read-write mount and check it is gone.
        print("5. delete the file from the read-write mount")
        sbx.exec(f"rm {RW}/{name}", check=True)
        still = name in sbx.exec(f"ls {RW}", check=True).stdout
        print("   file still listed:", still)
        if still:
            raise SystemExit(f"{name} is still in the listing")
    finally:
        # Best effort: do not leave the file in your bucket if a step above failed.
        sbx.exec(f"rm -f {RW}/{name}")
print("6. the sandbox is deleted")
