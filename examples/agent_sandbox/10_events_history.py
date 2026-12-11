"""Open the live event stream and read the history of an idle agent sandbox.

    python examples/agent_sandbox/10_events_history.py
    PROMPT="say hi" python examples/agent_sandbox/10_events_history.py   # calls the model

You should see what `box.agent.events()` and `box.agent.history()` give on a sandbox that has
run nothing: the feed opens, stays quiet for a few seconds, and is closed. Without PROMPT no
model is called and no budget is spent.

`send` queues a prompt and returns its run id at once; the answer arrives on `events()`.
`run` is `send` plus a read of that feed until the turn ends, and returns the final result.
`history()` reads the transcript through the same route with `replay_only=true`: it returns the
events oldest first, and `history(after=<event id>)` the ones after that event. The feed is
at-least-once, so the SDK yields each `event_id` once.
With PROMPT set, this script sends it, reads events until the run ends or 30 s pass, then reads
the history.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os
import threading

from pydo import Sandbox
from pydo.sandbox import Agent, SandboxError

with Sandbox.create(
    agent=Agent(
        "opencode", model=os.environ.get("MODEL", "anthropic-claude-sonnet-5.5")
    )
) as box:
    prompt = os.environ.get("PROMPT")
    if prompt:
        print("sent run:", box.agent.send(prompt))

    stream = box.agent.events()
    # The feed stays open until you leave it, so a timer closes it after a short wait.
    timer = threading.Timer(30 if prompt else 3, stream.close)
    timer.start()
    seen = 0
    try:
        for event in stream:
            seen += 1
            print("event:", event.get("type"))
            if prompt and event.get("type") in ("run.completed", "run.failed"):
                break
    except (SandboxError, OSError, ValueError, AttributeError):
        pass  # the timer closed the stream while it was waiting
    finally:
        timer.cancel()
        stream.close()
    print("events seen:", seen, "| last event id:", stream.last_event_id)

    page = box.agent.history(limit=10)
    print(f"history: {len(page.events)} events, oldest first:")
    for event in page.events:
        print(
            "  ",
            event.get("seq"),
            event.get("type"),
            event.get("data", {}).get("message", ""),
        )
    if page.has_more:
        print("more after:", page.next_after)
