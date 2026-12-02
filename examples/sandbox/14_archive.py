"""Move a whole directory with tar: upload an archive, download one back.

    python examples/sandbox/14_archive.py

You should see three files extracted into /workspace/project, listed in the
sandbox, then a directory downloaded as a tar and read with `tarfile`, and a
subdirectory downloaded the same way.

`write_archive(path, tar)` extracts a tar into the directory `path`;
`read_archive(path)` returns a directory as tar bytes (not a single file). Paths must be
under /workspace. Each archive is limited to 50 MiB.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import io
import tarfile

from pydo import Sandbox


def make_tar(files):
    """Build a tar in memory from {name: text}."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


with Sandbox.create() as sbx:
    # Upload: the tar is extracted into /workspace/project.
    archive = make_tar(
        {
            "README.md": "# demo\n",
            "src/main.py": "print('hi from the archive')\n",
            "src/util.py": "VALUE = 42\n",
        }
    )
    sbx.files.write_archive("/workspace/project", archive)
    print(sbx.exec("find /workspace/project -type f | sort").stdout, end="")
    print(
        "run it  :", sbx.exec("python3 /workspace/project/src/main.py").stdout.strip()
    )

    # Download a directory: you get tar bytes back.
    sbx.exec("echo generated > /workspace/project/out.txt", check=True)
    data = sbx.files.read_archive("/workspace/project")
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        names = sorted(m.name for m in tar.getmembers() if m.isfile())
    print("tar has :", names)

    # A subdirectory works too. A single file does not: read_archive needs a
    # directory (the API answers 422 "as_archive requires a directory path"),
    # so use files.read for one file.
    data = sbx.files.read_archive("/workspace/project/src")
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        print("src only:", sorted(m.name for m in tar.getmembers() if m.isfile()))
