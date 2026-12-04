"""Keep files across sandboxes with a persistent workspace.

    python examples/sandbox/23_workspace.py

You should see a workspace created, a file written under /workspace in one
sandbox, that sandbox deleted, a second sandbox started with the same workspace
reading the file back, then the sandbox and the workspace deleted.

A workspace is a set of files with its own id. It is mounted at /workspace in the
sandbox you pass its id to, and it is kept when that sandbox is deleted. It cannot
be combined with restore_from_snapshot_id or mounts. After the sandbox is gone the
workspace is releasing for a moment: wait until it is available before you reuse
or delete it.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import io

from pydo import Sandbox
from pydo.sandbox import Workspace

# 1. Create a workspace. size_limit_gib is from 1 to 100.
print("1. create a workspace")
workspace = Workspace.create(size_limit_gib=1, name="example-workspace")
print("   workspace", workspace.workspace_id, workspace.state)

try:
    # 2. Start a sandbox with the workspace and write a file under /workspace.
    print("2. first sandbox: write a file")
    first = Sandbox.create(workspace_id=workspace.workspace_id)
    try:
        print("   sandbox", first.sandbox_id)
        first.files.upload("/workspace/hello.txt", b"kept across sandboxes\n")
    finally:
        # 3. Delete the sandbox. The workspace and its file stay.
        print("3. delete the first sandbox")
        first.kill()

    # 4. The workspace is releasing for a moment. Wait until it is available.
    print("4. wait for the workspace to be available")
    workspace.wait_until_available()
    print("   workspace", workspace.state)

    # 5. Start a new sandbox with the same workspace and read the file back.
    print("5. second sandbox: read the file")
    second = Sandbox.create(workspace_id=workspace.workspace_id)
    try:
        print("   sandbox", second.sandbox_id)
        content = io.BytesIO()
        second.files.download("/workspace/hello.txt", content)
        text = content.getvalue().decode()
        print("   read back:", text.strip())
        if text != "kept across sandboxes\n":
            raise SystemExit("the file did not persist")
    finally:
        # 6. Delete the second sandbox.
        print("6. delete the second sandbox")
        second.kill()
finally:
    # 7. Always delete the workspace; it costs storage. It cannot be deleted
    #    while a sandbox holds it, so wait until it is available first.
    print("7. delete the workspace")
    workspace.wait_until_available()
    print("   deleted:", workspace.delete())
    workspace.close()
