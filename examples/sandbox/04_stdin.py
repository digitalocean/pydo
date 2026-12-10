"""Send input to a process: a live session, and the one-shot `stdin=` option.

    python examples/sandbox/04_stdin.py

You should see `cat` echo back the two lines you wrote, with exit code 0, then
"3" from `wc -l`.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox

with Sandbox.create() as sbx:
    # 1. Start `cat` in a live session.
    session = sbx.exec.start(["cat"])
    try:
        # 2. Write two lines, close stdin so `cat` sees end of file, then wait.
        session.write_stdin("first line\n")
        session.write_stdin("second line\n")
        session.close_stdin()
        result = session.wait()
    finally:
        session.close()
    print("cat printed:", result.stdout.splitlines(), "exit code", result.exit_code)

    # 3. Or pass the whole input at once with stdin=.
    counted = sbx.exec("wc -l", stdin="a\nb\nc\n")
    print("wc -l      :", counted.stdout.strip())
