"""Open the live event stream and read the history of an idle agent sandbox.

    python examples/agent_sandbox/10_events_history.py
    PROMPT="say hi" python examples/agent_sandbox/10_events_history.py   # calls the model

You should see what `box.agent.events()` and `box.agent.history(before=...)` give on a
session that has run nothing: the feed opens, stays quiet for a few seconds, and is closed.
Without PROMPT no model is called and no budget is spent.

`send` queues a prompt and returns its run id at once; the answer arrives on `events()`.
`run` is `send` plus a read of that feed until the turn ends, and returns the final result.
`history(before=<event id>)` reads one page of older events, so it needs an event id to start from.
With PROMPT set, this script sends it, reads events until the run ends or 30 s pass, then pages
back through history.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os
import threading

from pydo import Sandbox
from pydo.sandbox import Agent, NotFoundError

NO_FEED = "the API has no event feed for this session yet (404)"

with Sandbox.create(
    agent=Agent(
        "opencode", model=os.environ.get("MODEL", "anthropic-claude-sonnet-5.5")
    )
) as box:
    prompt = os.environ.get("PROMPT")
    last_event = None
    if prompt:
        print("sent run:", box.agent.send(prompt))

    try:
        stream = box.agent.events()
        # The feed stays open until you leave it, so a timer closes it after a short wait.
        timer = threading.Timer(30 if prompt else 3, stream.close)
        timer.start()
        seen = 0
        try:
            for event in stream:
                seen += 1
                last_event = event.get("event_id") or last_event
                print("event:", event.get("type"))
        except (OSError, ValueError, AttributeError):
            pass  # the timer closed the stream while it was waiting
        finally:
            timer.cancel()
            stream.close()
        print("events seen:", seen)
    except NotFoundError:
        print("events :", NO_FEED)

    try:
        if last_event:
            page = box.agent.history(before=last_event, limit=10)
            print(f"history: {len(page.events)} events, oldest first:")
            for event in page.events:
                print(
                    "  ",
                    event.get("seq"),
                    event.get("type"),
                    event.get("data", {}).get("message", ""),
                )
        else:
            print("history: skipped, there is no event id to page back from")
    except NotFoundError:
        print("history:", NO_FEED)
