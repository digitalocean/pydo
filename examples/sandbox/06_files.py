"""Work with files in the sandbox: the files API, with an exec fallback.

    python examples/sandbox/06_files.py

You should see each files call succeed. On the internal test API the files API
is not available yet: you then see a clear message, and the same job done with
`exec` and base64 (write a small file, read it back). Exit code is 0 either way.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import base64
import io
import shlex

from pydo import Sandbox
from pydo.sandbox import ConflictError, NotFoundError

with Sandbox.create() as sbx:
    try:
        # 1. Use the files API: make a folder, upload, download, list, move, remove.
        sbx.files.make_dir("/workspace/demo")
        sbx.files.upload("/workspace/demo/hello.txt", b"hello files\n")
        content = io.BytesIO()
        sbx.files.download("/workspace/demo/hello.txt", content)
        print("download :", repr(content.getvalue()))
        print("exists   :", sbx.files.exists("/workspace/demo/hello.txt"))
        print("list     :", [e.name for e in sbx.files.list("/workspace/demo")])
        sbx.files.move("/workspace/demo/hello.txt", "/workspace/demo/moved.txt")
        sbx.files.remove("/workspace/demo/moved.txt")
        print("files API works")
    except (ConflictError, NotFoundError) as err:
        # 2. Older test builds answer 404 or 409. Say so, then use exec instead.
        print("files API not available:", type(err).__name__, err.message)
        print("request_id:", err.request_id)

        # 3. Write a file with exec. base64 keeps quotes and newlines safe.
        sbx.exec("mkdir -p /workspace/demo", check=True)
        data = base64.b64encode(b"hello files\n").decode()
        path = shlex.quote("/workspace/demo/hello.txt")
        sbx.exec(f"echo {data} | base64 -d > {path}", check=True)

        # 4. Read it back with exec.
        result = sbx.exec(["cat", "/workspace/demo/hello.txt"], check=True)
        print("read back:", repr(result.stdout))
