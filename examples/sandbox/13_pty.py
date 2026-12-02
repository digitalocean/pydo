"""Use an interactive terminal (PTY): write a command line, read output, resize.

    python examples/sandbox/13_pty.py

You should see the shell's `started` event with an exec id, the output of
`echo hello from a pty`, the terminal size (24 rows, 80 columns) and then
(40, 120) after the resize, and the shell exiting with code 0.

A PTY merges stdout and stderr into one stream, and echoes what you type.
The prompt and echo lines are part of the output.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import re
import time

from pydo import Sandbox

# The shell sends terminal control codes (colors, title); strip them for display.
ANSI = re.compile(r"\x1b(\[[0-9;?]*[A-Za-z]|\][^\x07]*\x07)")

with Sandbox.create() as sbx:
    # No command: you get the guest's default shell on a PTY.
    session = sbx.exec.start(pty={"rows": 24, "cols": 80})
    try:
        print("exec id:", session.exec_id)

        session.write_stdin("echo hello from a pty\n")
        session.write_stdin("stty size\n")
        time.sleep(1)

        session.resize(40, 120)  # rows, cols
        session.write_stdin("stty size\n")
        time.sleep(1)

        session.write_stdin("exit\n")
        for event in session:
            if event.type in ("stdout", "stderr"):
                print(ANSI.sub("", event.text), end="")
            elif event.type == "exit":
                print("\nshell exited with code", event.exit_code)
                break
    finally:
        session.close()
