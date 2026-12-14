"""Give an agent inline skills: reusable instructions it loads when a task matches.

    python examples/agent_sandbox/19_skills.py

This calls the model, so it spends inference budget. Set MODEL to choose one.

You should see the skill names the sandbox reports, then the agent answering a request the skill
covers, in the style the skill asks for. The sandbox is deleted at the end.

A skill is an inline Agent Skill: `name` (lowercase letters, digits and hyphens), `description`
(when the agent should use it) and `instructions` (the markdown it follows) are required;
`license`, `metadata` and `allowed_tools` are optional. The platform installs the skills in the
agent's workspace when the sandbox boots, and the agent decides from the description when to use
one. `Agent(...)` has no `skills` option, so the skills go in a `manifest`: it holds the whole agent
spec (`harness`, `model`, `permissions`, `system_prompt`, `skills`, `tools`) and `Sandbox.create`
splits it into the create request. Skills guide the agent, they do not restrict it: `permissions`
still decide what it may do. `Sandbox.get(id)` returns the sandbox with `info.agent`, which lists
the skills it was created with.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os

from pydo import Sandbox

manifest = {
    "harness": "opencode",
    "model": os.environ.get("MODEL", "anthropic-claude-sonnet-5.5"),
    "system_prompt": "Answer briefly.",
    "skills": [
        {
            "name": "shout",
            "description": "Use when the user asks you to shout a word: answer in upper case.",
            "instructions": (
                "# Shout\n\nWhen asked to shout a word, reply with only that word in UPPER CASE "
                "followed by three exclamation marks.\n"
            ),
        },
        {
            "name": "release-notes",
            "description": "Use when asked to draft release notes from a list of changes.",
            "instructions": (
                "# Release notes\n\nGroup the changes under Added, Changed and Fixed, "
                "one bullet each, in the Keep a Changelog format.\n"
            ),
            "allowed_tools": ["file.read"],
        },
    ],
}

with Sandbox.create(manifest=manifest) as box:
    # 1. The sandbox reports the skills it was created with.
    agent = Sandbox.get(box.sandbox_id).info.agent or {}
    print("skills :", [s["name"] for s in agent.get("skills", [])])

    # 2. A request the `shout` skill covers. Its text streams as it arrives.
    result = box.agent.run(
        "Please shout the word hello.",
        on_text=lambda text: print(text, end="", flush=True),
    )
    print("\nstatus :", result.status)
