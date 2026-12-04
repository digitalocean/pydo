"""Move a large file in and out of a sandbox with `upload_file` and `download_file`.

    python examples/sandbox/24_large_files.py

You should see a progress line while a 40 MiB file goes up, the same while it comes
back, and `round trip OK`. The bytes travel through DigitalOcean Spaces in parts, so
a file of up to 50 GiB is streamed from and to disk and never held in memory.
Exit code is 0 on success.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
Set SIZE_MIB to change the file size.
"""

import hashlib
import os
import tempfile

from pydo import Client, Sandbox

SIZE_MIB = int(os.environ.get("SIZE_MIB", "40"))


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def show(label):
    def progress(done, total):
        print(
            "\r%s %5.1f%%" % (label, 100.0 * done / max(total, 1)), end="", flush=True
        )

    return progress


client = Client(
    os.environ["DIGITALOCEAN_ACCESS_TOKEN"],
    endpoint=os.environ.get("DIGITALOCEAN_API_URL", "https://api.digitalocean.com"),
)

with tempfile.TemporaryDirectory() as tmp, Sandbox.create() as sbx:
    source = os.path.join(tmp, "big.bin")
    copy = os.path.join(tmp, "copy.bin")

    # 1. Make a local file of random bytes.
    with open(source, "wb") as handle:
        for _ in range(SIZE_MIB):
            handle.write(os.urandom(1 << 20))

    # 2. Upload it by path. The file is hashed first, then sent in parallel parts.
    up = client.sandboxes.upload_file(
        sbx.sandbox_id, "/workspace/big.bin", source, on_progress=show("upload  ")
    )
    print("\nuploaded", up.bytes_written, "bytes, transfer", up.transfer_id)

    # 3. The sandbox has the file: check its size from inside.
    print(
        "in sandbox:",
        sbx.exec("stat -c %s /workspace/big.bin", check=True).stdout.strip(),
    )

    # 4. Download it to a new path. The bytes are checked against their SHA-256
    #    and renamed into place only when they match.
    down = client.sandboxes.download_file(
        sbx.sandbox_id, "/workspace/big.bin", copy, on_progress=show("download")
    )
    print("\ndownloaded", down.bytes_written, "bytes, transfer", down.transfer_id)

    assert sha256_of(source) == sha256_of(copy) == up.sha256 == down.sha256
    print("round trip OK")
