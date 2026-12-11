"""Run untrusted or LLM-generated code in a sandbox with no internet and a timeout.

    python examples/sandbox/27_untrusted_code.py

You should see the output of a harmless script, then a script that tries to reach the
internet fail, then a runaway loop stopped by its timeout. The sandbox is deleted at the end.

The sandbox is created with `allow_internet_access=False`, so the code cannot call out. The
code is uploaded as bytes under /workspace (never pasted into a shell command, so quotes in
it cannot break out) and run with `exec(..., timeout=...)`. `exec` does not raise when the
script exits non-zero: read `exit_code`, `stdout` and `stderr`. A script that runs past
`timeout` raises `CommandTimeoutError` (a `SandboxTimeoutError`).

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo.sandbox import CommandTimeoutError, Sandbox

jobs = {
    "sum": "print(sum(range(100)))\n",
    "network": "import urllib.request\nurllib.request.urlopen('https://example.com', timeout=5)\n",
    "loop": "while True:\n    pass\n",
}

with Sandbox.create(allow_internet_access=False) as sbx:
    for name, code in jobs.items():
        # 1. Upload the code, then run it with a timeout.
        sbx.files.upload("/workspace/job.py", code.encode())
        try:
            r = sbx.exec("python3 /workspace/job.py", timeout=10)
        except CommandTimeoutError:
            print(f"{name:8}: stopped by the 10 s timeout")
            continue
        # 2. Read the result. A failing script is a result, not an exception.
        last_error = (r.stderr.strip().splitlines() or [""])[-1]
        print(
            f"{name:8}: exit {r.exit_code}  stdout={r.stdout.strip()!r}  stderr={last_error[:70]!r}"
        )
