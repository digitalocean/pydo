"""Move a whole directory with tar: upload an archive, download one back.

    python examples/sandbox/14_archive.py

You should see three files extracted into /workspace/project, listed in the
sandbox, then a directory downloaded as a tar and read with `tarfile`, and a
subdirectory downloaded the same way.

`write_archive(path, tar)` extracts a tar into the directory `path`;
`read_archive(path)` returns a directory as tar bytes (not a single file). Paths must be
under /workspace. These calls hold the archive in memory; for a large one use
`client.sandboxes.upload_file(..., is_archive=True)` (see 24_large_files.py).

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import io
import tarfile

from pydo import Sandbox

with Sandbox.create() as sbx:
    # 1. Build a tar in memory with three files.
    files = {
        "README.md": "# demo\n",
        "src/main.py": "print('hi from the archive')\n",
        "src/util.py": "VALUE = 42\n",
    }
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

    # 2. Upload it: the tar is extracted into /workspace/project.
    sbx.files.write_archive("/workspace/project", buf.getvalue())
    print(
        "uploaded:", sbx.exec("find /workspace/project -type f | sort").stdout.split()
    )

    # 3. Run the uploaded Python file.
    print(
        "run it  :", sbx.exec("python3 /workspace/project/src/main.py").stdout.strip()
    )

    # 4. Download the directory as a tar and list the files in it.
    sbx.exec("echo generated > /workspace/project/out.txt", check=True)
    data = sbx.files.read_archive("/workspace/project")
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        print("tar has :", sorted(m.name for m in tar.getmembers() if m.isfile()))

    # 5. A subdirectory works too. A single file does not: read_archive needs
    #    a directory, so use files.read for one file.
    data = sbx.files.read_archive("/workspace/project/src")
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        print("src only:", sorted(m.name for m in tar.getmembers() if m.isfile()))
