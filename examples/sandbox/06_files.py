"""Work with files in the sandbox: the files API, with an exec fallback.

    python examples/sandbox/06_files.py

You should see each files call succeed, then "files API works". The files API only
accepts paths inside /workspace (anything else answers 403 "path is outside the
workspace"). If the API answers 409 or 404 (a template that has no file system
support), you see a clear message and the same job done with `exec` and base64.
Exit code is 0 either way.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import base64
import shlex

from pydo import Sandbox
from pydo.sandbox import ConflictError, NotFoundError


def write_file(sbx, path, text):
    """Fallback: write a file through exec. base64 keeps quotes and newlines safe."""
    data = base64.b64encode(text.encode()).decode()
    sbx.exec(f"echo {data} | base64 -d > {shlex.quote(path)}", check=True)


def read_file(sbx, path):
    """Fallback: read a file through exec."""
    return sbx.exec(["cat", path], check=True).stdout


with Sandbox.create() as sbx:
    try:
        sbx.files.make_dir("/workspace/demo")
        sbx.files.write("/workspace/demo/hello.txt", "hello files\n")
        print("read_text:", repr(sbx.files.read_text("/workspace/demo/hello.txt")))
        print("exists   :", sbx.files.exists("/workspace/demo/hello.txt"))
        print("list     :", [e.name for e in sbx.files.list("/workspace/demo")])
        sbx.files.move("/workspace/demo/hello.txt", "/workspace/demo/moved.txt")
        sbx.files.remove("/workspace/demo/moved.txt")
        print("files API works")
    except (ConflictError, NotFoundError) as err:
        # A template without file system support: upload and download answer 404
        # and the other calls answer 409.
        print(
            f"the files API is not available on this template ({type(err).__name__}: {err.message})"
        )
        print("-- fallback: exec + base64")
        sbx.exec("mkdir -p /workspace/demo", check=True)
        write_file(sbx, "/workspace/demo/hello.txt", "hello files\n")
        print("read back:", repr(read_file(sbx, "/workspace/demo/hello.txt")))
