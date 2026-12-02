"""Persistent Python snippets in a DigitalOcean Sandbox (MSANDBOX-775).

    export DIGITALOCEAN_ACCESS_TOKEN=...
    python examples/sandbox/13_run_code.py

Prints ``10``: ``x = 5`` then ``print(x * 2)`` share interpreter globals for
the duration of the CodeInterpreter session.
"""

from pydo.sandbox import Sandbox


def main() -> None:
    with Sandbox.create() as sbx:
        with sbx.code_interpreter() as ci:
            ci.run("x = 5")
            result = ci.run("print(x * 2)")
            print(result.stdout.strip())


if __name__ == "__main__":
    main()
