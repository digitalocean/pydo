"""The same flow with the async SDK: create, run a command, destroy.

    python examples/agent_sandbox/12_async.py

You should see the ids, `kind: session`, the output of `echo`, the status, then `destroyed`.
`pydo.aio.sandbox` has the same names as `pydo.sandbox`; every call that makes a request is awaited.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import asyncio

from pydo.aio.sandbox import Agent, Sandbox


async def main():
    agent = Agent("opencode", model="anthropic-claude-sonnet-5.5")

    # `async with` destroys the session when the block ends.
    async with await Sandbox.create(agent=agent) as box:
        print("session :", box.session_id)
        print("kind    :", box.kind)
        result = await box.agent.exec("echo", "hello from async")
        print("stdout  :", result.stdout.strip())
        info = await box.agent.refresh()
        print("status  :", info.status)

    print("destroyed")


asyncio.run(main())
