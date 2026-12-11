"""Have an agent fix a failing test, then review what it changed with `git diff`.

    python examples/agent_sandbox/16_fix_failing_test.py

This calls the model, so it spends inference budget. Set MODEL to choose one.

You should see the failing test run, the agent's answer, the `git diff` of its change and the
test passing. The sandbox is deleted at the end.

The agent works as the `agent` user, so the repository is cloned (here: created) with
`runuser -u agent --`, or it could not write the files it is asked to fix. `permissions`
let it run `git`, `python3` and read-only shell commands, read and write files, and deny `rm -rf`;
anything else asks, and `on_approval` approves it unless it removes files. `egress` limits the sandbox to the
hosts named. To work on a real repository, clone it instead of building the fixture, and
bind a token to its host so the agent never sees it:
`secrets={"GITHUB_TOKEN": Secret(os.environ["GITHUB_TOKEN"], url="https://github.com/")}`.
The sandbox API creates the agent's model key itself, so the script passes none.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os

from pydo.sandbox import Agent, Bash, Permissions, Sandbox

agent = Agent(
    "opencode",
    model=os.environ.get("MODEL", "anthropic-claude-sonnet-5.5"),
    permissions=Permissions(
        default="ask",
        allow=[
            Bash("git *"),
            Bash("python3 *"),
            Bash("python *"),
            Bash("cd *"),
            Bash("cat *"),
            Bash("ls *"),
            "file.read",
            "file.write",
        ],
        deny=[Bash("rm -rf *")],
    ),
)

ORDERS = "def total(prices):\n    return sum(prices) - 1\n"  # the bug: off by one
TEST = (
    "import unittest\nfrom orders import total\n\n\n"
    "class OrdersTest(unittest.TestCase):\n"
    "    def test_total(self):\n"
    "        self.assertEqual(total([1, 2, 3]), 6)\n\n\n"
    "if __name__ == '__main__':\n    unittest.main()\n"
)


def on_approval(request):
    # Only what the rules neither allow nor deny reaches here: look at it, then decide.
    print(f"\n[approval] {request.tool}: {request.command or ''}")
    if "rm " in (request.command or ""):
        request.reject("not allowed here")
    else:
        request.approve()


with Sandbox.create(
    agent=agent,
    egress=["pypi.org"],
) as box:
    # 1. Build a tiny repository with a failing test, as the agent user.
    box.files.upload("/tmp/orders.py", ORDERS.encode())
    box.files.upload("/tmp/test_orders.py", TEST.encode())
    box.exec(
        "runuser -u agent -- sh -c 'mkdir -p /workspace/app && cd /workspace/app"
        " && cp /tmp/orders.py /tmp/test_orders.py . && git init -q && git add . && git -c user.name=demo -c user.email=demo@example.com commit -qm init'",
        check=True,
    )
    print(
        "before:",
        box.exec("python3 test_orders.py", cwd="/workspace/app")
        .stderr.strip()
        .splitlines()[-1],
    )

    # 2. Ask the agent to fix it. Its text streams as it arrives.
    result = box.agent.run(
        "The test in /workspace/app/test_orders.py fails. Fix orders.py, not the test. Reply with one short line.",
        on_text=lambda text: print(text, end="", flush=True),
        on_approval=on_approval,
    )
    print("\nstatus:", result.status)

    # 3. Review the change and run the test again.
    print(box.exec("git diff", cwd="/workspace/app").stdout)
    print(
        "after :",
        box.exec("python3 test_orders.py", cwd="/workspace/app")
        .stderr.strip()
        .splitlines()[-1],
    )
