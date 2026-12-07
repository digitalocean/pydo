"""Rename a hosted-agent session and change its idle auto-pause exemption.

Attaches to an existing session (by id or by name) and patches its settings:
``name`` renames it, ``keep_warm`` decides whether idle auto-pause skips it.
Both take effect at once, and both must be enabled for your team (``403``
otherwise).

A name has to be free among your team's live sessions (``409`` otherwise), and
the rename is immediate: the old name stops resolving, so attach_by_name needs
the new one from here on. ``keep_warm=False`` starts a full idle timeout from
now; ``keep_warm=True`` stops the next auto-pause but does not resume a session
that is already paused.

Required env:
  DIGITALOCEAN_TOKEN
  PYDO_AGENTS_ENDPOINT   stage2: https://api.s2r1.internal.digitalocean.com

Pick a session with one of (SESSION_ID takes precedence):
  SESSION_ID             the session id to update
  SESSION_NAME           resolve the session by name instead

Say what to change (at least one):
  NEW_NAME               the session's new name
  KEEP_WARM              "true" or "false"
"""

import os
import sys

from pydo import Client

_KEEP_WARM_VALUES = {
    "1": True,
    "true": True,
    "yes": True,
    "0": False,
    "false": False,
    "no": False,
}


def main() -> int:
    client = Client(
        token=os.environ["DIGITALOCEAN_TOKEN"],
        agents_endpoint=os.environ.get("PYDO_AGENTS_ENDPOINT"),
    )

    session_id = os.environ.get("SESSION_ID")
    session_name = os.environ.get("SESSION_NAME")
    if session_id:
        agent = client.agents.attach(session_id)
    elif session_name:
        agent = client.agents.attach_by_name(session_name)
    else:
        print("set SESSION_ID or SESSION_NAME", file=sys.stderr)
        return 2

    new_name = os.environ.get("NEW_NAME")
    keep_warm_env = os.environ.get("KEEP_WARM")
    if new_name is None and keep_warm_env is None:
        print("set NEW_NAME, KEEP_WARM, or both", file=sys.stderr)
        return 2
    keep_warm = None
    if keep_warm_env is not None:
        value = keep_warm_env.strip().lower()
        if value not in _KEEP_WARM_VALUES:
            print(
                f"KEEP_WARM must be true or false, not {keep_warm_env!r}",
                file=sys.stderr,
            )
            return 2
        keep_warm = _KEEP_WARM_VALUES[value]

    print(f"[attach] session_id={agent.session_id}", file=sys.stderr)
    resp = agent.update(name=new_name, keep_warm=keep_warm)
    session = resp.session
    print(f"[update] name: {session.name}", file=sys.stderr)
    print(
        f"[update] keep_warm: {bool(getattr(session, 'keep_warm', False))}",
        file=sys.stderr,
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
