# Agent sandbox examples

An agent sandbox is a sandbox with an AI coding agent in it. You create it from code, run commands in it, send the agent prompts, answer its tool approvals, pause it and delete it. `pydo.sandbox` is the Python SDK for it. Each example below is a few lines of customer code, and each is also a script in this folder that you can run.

It is the same `Sandbox` class as the bare-sandbox examples in [`../sandbox`](../sandbox/README.md), with one extra argument: `Sandbox.create(agent=...)`.

| | Bare sandbox | Agent sandbox |
| --- | --- | --- |
| Create | `Sandbox.create()` | `Sandbox.create(agent=Agent(...))` or `manifest=` |
| Returns | `Sandbox` (`kind == "sandbox"`) | `AgentSandbox` (`kind == "session"`) |
| Ids | `sandbox_id` | `sandbox_id`, and `session_id` (the same id) |
| API behind it | Sandbox API, `/v2/sandboxes` | The same Sandbox API (`POST /v2/sandboxes` with an `agent` object), plus `/v2/sandboxes/{id}/agent/...` for the agent |
| `box.agent` | raises `UnsupportedError` | the agent: `run`, `send`, `events`, `history`, `approve`, `cancel`, ... |
| `box.exec`, `box.files`, ... | the sandbox API | the same: every sandbox call works on an agent sandbox |
| `kill()` | deletes the sandbox | deletes the sandbox, which ends the agent |
| Find by id | `Sandbox.get(id)` | `Sandbox.get(id)` (an `AgentSandbox` when the sandbox has an agent, else a `Sandbox`) |

Status: pre-release. The examples were checked against an internal test API. The Hosted Agents API is still used for triggers only (see [Known limits](#known-limits)).

## Set up

You need Python 3.8 or newer, a DigitalOcean API token that can use sandboxes (and Hosted Agents triggers, for example 04), and the address of the API you test against.

Install from this repository (a clone of `pydo`, on the `feat/agent-sandbox` branch):

```shell
python -m venv .venv && . .venv/bin/activate
pip install -e .
```

Or install the package straight from GitHub:

```shell
pip install "pydo @ git+https://github.com/digitalocean/pydo.git@feat/agent-sandbox"
```

Set your credentials. The SDK reads both variables, so your code does not need to pass them:

```shell
export DIGITALOCEAN_ACCESS_TOKEN=<your-token>
export DIGITALOCEAN_API_URL=<test-api-address>   # leave unset for the public API
```

Check that they work. This creates an agent sandbox, runs one command and deletes it. It does not call the model:

```python
from pydo import Sandbox
from pydo.sandbox import Agent

with Sandbox.create(agent=Agent("opencode", model="anthropic-claude-sonnet-5.5")) as box:
    print(box.exec("echo it works").stdout)
```

If that prints `it works`, run the examples.

## Run the examples

Run each script from the repository root, for example `python examples/agent_sandbox/01_create_and_kill.py`. Creating an agent sandbox takes about 3 seconds.

| Script | What it does | Model |
| --- | --- | --- |
| [`01_create_and_kill.py`](01_create_and_kill.py) | Creates an agent sandbox, prints its ids and `kind`, runs `echo`, deletes it | no |
| [`02_find_and_destroy.py`](02_find_and_destroy.py) | Lists agent sandboxes, fetches one by id, deletes it with `DESTROY=1` | no |
| [`03_run_with_approvals.py`](03_run_with_approvals.py) | Sends a prompt, streams the answer, answers tool approvals | yes |
| [`04_triggers.py`](04_triggers.py) | Creates a cron trigger that starts a fresh agent sandbox per run, then deletes it | no (needs `MODEL_ACCESS_KEY` to run later) |
| [`05_two_apis.py`](05_two_apis.py) | The sandbox API (`exec` with env and stdin, `files`, `pause`) next to the agent, and what `kill()` does | no |
| [`06_permissions.py`](06_permissions.py) | Builds a `Permissions` policy, prints the `agent.permissions` block, creates a sandbox with it | no |
| [`07_secrets_egress_image.py`](07_secrets_egress_image.py) | `secrets=` (also bound to a URL), `egress=`, `image=` on create, and what the SDK refuses | no |
| [`08_errors.py`](08_errors.py) | Provokes and catches the errors, with the spec's alias names | no |
| [`09_client.py`](09_client.py) | `SandboxClient(token=..., api_url=...)` with the agent forms | no |
| [`10_events_history.py`](10_events_history.py) | Opens the event stream and reads the history; `PROMPT=...` sends one prompt | no (yes with `PROMPT`) |
| [`11_lifecycle.py`](11_lifecycle.py) | Pause, resume and the sandbox state | no |
| [`12_async.py`](12_async.py) | The same flow with `pydo.aio.sandbox` | no |
| [`13_cleanup.py`](13_cleanup.py) | Lists your agent sandboxes and ages; `DELETE=1` deletes old ones | no |
| [`14_attach_by_id.py`](14_attach_by_id.py) | Gets an agent sandbox by id in a second handle and deletes it from there | no |
| [`15_clone_then_run.py`](15_clone_then_run.py) | Clones a repo with `box.exec` (`runuser -u agent`), then has the agent change it | yes |
| [`16_fix_failing_test.py`](16_fix_failing_test.py) | Builds a repo with a failing test, has the agent fix it under scoped `permissions` and `on_approval`, then reviews `git diff` | yes |
| [`17_preview_agent_app.py`](17_preview_agent_app.py) | The agent writes a web server, `box.commands.start` runs it, `box.expose(8080)` gives an HTTPS preview URL | yes |
| [`18_pending_approval_later.py`](18_pending_approval_later.py) | Leaves an approval unanswered, the run times out, then a second handle approves it by id from `Sandbox.get(id)` | yes |
| [`19_skills.py`](19_skills.py) | A `manifest` with inline `skills`: two skills, the sandbox reports them in `info.agent`, and the agent follows the one that matches | yes |

Every script that creates something deletes it at the end, also when it fails or you press Ctrl-C.

## 1. Create and kill

```python
agent = Agent("opencode", model="anthropic-claude-sonnet-5.5")
with Sandbox.create(agent=agent) as box:
    print(box.session_id, box.sandbox_id, box.kind)
    print(box.exec("echo hello").stdout)
    print(box.get_info().state)
```

`Sandbox.create(agent=...)` is `POST /v2/sandboxes` with an `agent` object, and returns once the sandbox runs. The template defaults to the one that carries the agent (`coding-opencode`); it takes the same options as a bare create (`size`, `env_vars`, `network`, `workspace_id`, `ingress_ports`, `idempotency_key`), but not `restore_from_snapshot_id` or `mounts`. The `with` block deletes the sandbox on exit. `box.exec` is the sandbox exec: a string runs as `bash -lc`, a list is the argv, and `env`, `stdin`, `cwd`, `timeout` and streaming all work. Expect the two ids (the same id), `kind: session`, your echo line, `SANDBOX_STATE_RUNNING` and `destroyed`.

Try this: print `box.exec("uname -a").stdout`, or pass `manifest={"harness": "opencode", "model": "..."}` instead of `agent=`. A manifest is split into the `agent` object and the create fields; a key that has no place in the create body (such as `metadata`) raises `UnsupportedError` naming it.

## 2. Find and delete

```python
for sbx in Sandbox.list():
    print(sbx.sandbox_id, sbx.template, sbx.state, sbx.kind)   # "session" or "sandbox"

box = Sandbox.get(sandbox_id)   # AgentSandbox if it has an agent, else a bare Sandbox
box.kill()                                       # False when it is already gone
```

`Sandbox.list()` and `Sandbox.get(id)` return an `AgentSandbox` for a sandbox that has an agent and a bare `Sandbox` for the rest, read from the record (`info.agent`), with no extra request. The session id is the sandbox id. The script lists first and deletes only when you pass both `SESSION_ID` and `DESTROY=1`. Expect one line per sandbox, then `no such sandbox: 404`.

Try this: `SESSION_ID=<id> DESTROY=1 python examples/agent_sandbox/02_find_and_destroy.py`

## 3. Run with approvals

```python
agent = Agent("opencode", model=..., permissions=Permissions(
    default="ask", allow=[Bash("git *"), "file.read"], deny=[Bash("rm -rf *")]))

with Sandbox.create(agent=agent) as box:
    result = box.agent.run("Use the shell: run `mkdir /workspace/demo` ...",
                           on_text=lambda t: print(t, end=""),
                           on_approval=on_approval)
```

This one calls the model and spends budget; set `MODEL` to choose one. `on_text` gets the answer as it streams. `on_approval` gets one `ApprovalRequest` per tool call that needs a person: call `request.approve()`, `request.reject("why")` or `request.defer()`. A request you leave unanswered stays pending, and `box.agent.approve(request_id)` answers it later from any process. The SDK never approves for you. The request carries `request.tool` (such as `bash`) and, for `bash`, `request.command`; `request.payload` has the raw data. The script approves `bash` and rejects every other tool. It was run live: the agent asks to approve its `mkdir`, the script approves it, and the run completes with `status: completed`. With `REJECT=1` the script rejects every request, the agent adapts, and the run still completes.

Try this: `REJECT=1 python examples/agent_sandbox/03_run_with_approvals.py` and watch the agent adapt.

## 4. Triggers

```python
trigger = Sandbox.trigger("weekday-standup", "Write a short status note.",
                          agent=agent, cron="0 9 * * 1-5", timezone="Europe/Paris")
```

A trigger starts a fresh session for each run, on a schedule or from a webhook. Its sessions get no managed inference key, so the agent brings its own in `secrets={"MODEL_ACCESS_KEY": ...}`, and it needs permissions that never ask, because no person is there. The script creates the trigger, prints its id and next run, then deletes it, so it never runs the agent. Triggers are the Hosted Agents triggers API, which the sandbox API has no equivalent of. To run an existing agent sandbox on a schedule use `box.trigger(...)`.

Try this: add `output=Email("you@example.com")` to be told when a run finishes.

## 5. Two APIs

```python
box.exec("echo $A; cat", env={"A": "1"}, stdin="x")   # sandbox API: /v2/sandboxes/{id}/exec
box.files.upload("/workspace/a.txt", b"hi\n")          # sandbox API
box.pause(); box.resume()                              # sandbox API
box.agent.cancel()                                     # agent: /v2/sandboxes/{id}/agent/cancel
box.kill()                                             # deletes the sandbox, and with it the agent
```

An agent sandbox is a bare sandbox with an agent in it, so `box.exec`, `box.files`, `box.commands`, `box.processes`, `box.spawn`, `box.exec_stream`, `box.get_info()`, `box.is_running()`, `box.create_snapshot()`, `box.fork()`, `box.rollback()` and `box.expose()` are the sandbox calls, unchanged. `box.fork()` returns agent sandboxes. `box.exec` runs as root; to run as the user the agent runs as, wrap the command: `runuser -u agent -- <command>`. `box.agent.*` is the agent. Expect the ids, `box.exec: hi | from stdin exit 0`, a file list that includes your file, `paused` and `resumed` states, `agent.cancel: {'outcome': 'no_turn'}`, `kill : True` and `kill again : False`.

Try this: read `box.status` before and after `box.get_info()`. It is the record from the last call, not a request.

## 6. Permissions

```python
permissions = Permissions(default="ask", allow=[Bash("git *"), "file.read"], deny=[Bash("rm -rf *")])
print(json.dumps(permissions.to_manifest(), indent=2))
agent = Agent("opencode", model=..., permissions=permissions)
```

`Permissions` makes the `agent.permissions` block: a default, and one rule per entry. The platform takes the last matching rule, so rules go out as allow, then ask, then deny: a deny always beats an allow. A string names a tool, `Bash("git *")` matches bash commands by glob, and a dict such as `{"tool": "bash", "enforcement": "strict"}` passes through. The API does not echo the policy, so the script prints the block it sends, then creates and deletes a sandbox with it. Expect the JSON, the sandbox id and `destroyed`.

Try this: add `ask=["file.write"]` and see where the new rule lands in the list.

## 7. Secrets, egress and image

```python
Sandbox.create(
    agent=agent,
    secrets={"API_TOKEN": "demo-value", "BOUND": Secret("v", url="https://api.example.com/v1/")},
    egress=["pypi.org", "github.com"],     # or "none", or "unrestricted"
    image=Image.coding(),
)
```

`secrets` go to the agent as `agent.secrets`, and the sandbox sees them as environment variables. `Secret(value, url=...)` binds one to an `https://` URL: the sandbox holds a placeholder, and the egress proxy sends the real value only on requests to that URL. `egress` limits where the sandbox can connect: a host list (sent as `network.allow_hosts`), `"none"` or `"unrestricted"`. `Image.coding()` is the default environment. The script reads the secrets back inside the sandbox, shows `pypi.org` reachable (`200`) and `example.com` blocked (`000`), then three refusals, each an `UnsupportedError` raised before any request: a `Secret` bound to `hosts`, a host allowlist on a bare sandbox (it has only all or nothing), and `Image.from_registry(...)` (build it first with `image.build("name")`).

Try this: pass `egress="none"` and run `curl` through `box.exec`.

## 8. Errors

```python
try:
    sbx.agent.run("hello")          # bare sandbox
except UnsupportedError as err:
    print(err.message)
```

Every failure is a `SandboxError`. The script provokes six, most of them without a request: `.agent` on a bare sandbox, `box.delete(purge_history=True)`, `timeout=` on create (a "not built yet" option), a manifest key that has no place in the create body, `agent` with `manifest`, and a `NotFoundError` for a sandbox that does not exist, which carries `status` 404 and a `request_id`. The spec's names are aliases: `StateError` is `ConflictError`, `AuthError` is `AuthenticationError`, `NotSupportedError` is `UnsupportedError`, and the script checks it with `is` and `isinstance`.

Try this: catch `SandboxError` once and branch on `err.status`.

## 9. Client

```python
client = SandboxClient(token=os.environ["DIGITALOCEAN_ACCESS_TOKEN"], api_url=os.environ.get("DIGITALOCEAN_API_URL"))
box = client.Sandbox.create(agent=agent)
client.Sandbox.get(box.session_id)
client.Sandbox.list()
```

`SandboxClient` binds a token and API address once, so each call needs neither. Use it when one program talks to more than one account or API. Expect `created`, `found`, `listed  : True` and `destroyed`.

Try this: build two clients with different tokens and list the agent sandboxes of each.

## 10. Events and history

```python
stream = box.agent.events()          # live feed; close() it to disconnect
page = box.agent.history(limit=10)   # the transcript so far, oldest first
more = box.agent.history(after=page.next_after)
box.agent.send("prompt")             # queues a prompt, returns the run id
box.agent.run("prompt")              # send, then read the feed until the turn ends
box.agent.cancel()                   # stop the turn in flight
```

`send` is `POST agent/runs` and returns the run id at once; the answer arrives on `events()` (`GET agent/events`); `run` waits for it and reads only the events of its own run. The feed is at-least-once, so the SDK yields each `event_id` once, and ignores the `: keepalive` comments. `history()` reads the same route with `replay_only=true` and returns `(events, has_more, next_after)`; `after=` reads on from an event id (the API reads forward only, so `before=` raises `UnsupportedError`). `events()` takes no `timeout`: close the stream yourself, or pass `last_event_id=` to resume after a dropped connection. A new sandbox has already logged a few `run.log` events while it starts (`preparing workspace`, `starting opencode`, and so on), so the script reads the feed for 3 seconds, closes it from a timer, and prints the history. Set `PROMPT="say hi"` to send one prompt and read the events for up to 30 seconds (this calls the model).

Try this: `PROMPT="say hi" python examples/agent_sandbox/10_events_history.py`

## 11. Lifecycle

```python
box.pause()
print(box.get_info().state)          # SANDBOX_STATE_PAUSED
box.resume()
```

Pause and resume are the sandbox API, and the agent is paused with the sandbox (`box.agent.pause()` and `resume()` are the same calls). Expect `SANDBOX_STATE_RUNNING`, then `SANDBOX_STATE_PAUSED`, then running again and a command that still runs.

Try this: write a file with `box.exec("echo hi > /tmp/a")`, pause, resume and read it back.

## 12. Async

```python
from pydo.aio.sandbox import Agent, Sandbox

async with await Sandbox.create(agent=agent) as box:
    result = await box.exec("echo hello from async")
    info = await box.get_info()
```

`pydo.aio.sandbox` has the same names. Every call that makes a request is awaited, `Sandbox.create` needs `await` before `async with`, and `Sandbox.list()` is an `async for`. Expect the same output as example 1.

Try this: create three agent sandboxes with `asyncio.gather`, with an `async with` for each.

## 13. Cleanup

```python
for sbx in Sandbox.list():
    if old_enough(sbx.info.created_at):
        sbx.kill()
```

The script prints each sandbox's id, template, state, kind and age, and counts the ones older than `MAX_AGE_HOURS` (default 24). It deletes nothing unless you set `DELETE=1`. The list holds `AgentSandbox` and bare `Sandbox` objects (`box.kind` says which), and this deletes both kinds, and it sees every sandbox your token can see, including your teammates', so read the dry run first.

Try this: `MAX_AGE_HOURS=72 python examples/agent_sandbox/13_cleanup.py`

## 14. Attach by id

```python
second = Sandbox.get(first.session_id)   # an AgentSandbox
second.kill()    # True
first.kill()     # False: already gone
```

Any process with the id and a token can get a handle on an agent sandbox (`GET /v2/sandboxes/{id}`). Deleting is shared, so the second `kill()` returns `False` instead of raising. Use `box.close()` to close a handle's connection without deleting the sandbox.

Try this: print `first.is_running()` before the kill.

## 15. Clone, then run the agent

```python
box.exec("runuser -u agent -- git clone https://github.com/octocat/Hello-World /workspace/app", check=True)
box.agent.run("Create /workspace/app/NOTES.txt with the line `hello`.")
box.exec("cat /workspace/app/NOTES.txt")
```

`box.exec` runs as root, and the agent does not, so the clone runs as the agent user (`runuser -u agent --`): a root clone would be read-only to the agent. This calls the model. Expect the `ls -ld` line owned by `agent`, `status: ...` and `hello`.

Try this: run `box.exec("id")` and compare it with `box.exec("runuser -u agent -- id")`.

## Known limits

| Area | What happens | What to do |
| --- | --- | --- |
| `box.exec` user | The sandbox exec runs as root, and the agent runs as the `agent` user, so files `box.exec` creates under `/workspace` may not be writable by the agent | Wrap the command: `runuser -u agent -- <command>` |
| Triggers | Still the Hosted Agents API (`/v2/agents/triggers`), bound to the sandbox id as the session id | Use `box.trigger(...)` and `Trigger` as before |
| `box.agent.*` beyond the agent routes (`checkpoint`, `update_config`, `refresh`, ...) | Not available: `box.agent` has only `run`, `send`, `events`, `history`, `approve`, `reject`, `defer`, `resolve_approval`, `on_approval`, `cancel`, `pause`, `resume`, `destroy` | Use the sandbox calls (`box.get_info()`, `box.create_snapshot()`, `box.rollback()`, `box.expose()`, `box.files`) |
| `box.agent.history` | Reads the transcript forward (`after=`); `before=` raises `UnsupportedError` | Page with `next_after` |
| Leaving `box.agent.events()` early | Closing the stream from a timer makes azure-core log "Unable to stream download" and may raise inside the loop | Catch `(SandboxError, OSError, ValueError, AttributeError)` as example 10 does |
| Unknown approval id | `box.agent.approve("nope")` raises `NotFoundError` (the API answers 404 "hitl request not found or no longer pending") | Take the id from the `ApprovalRequest` |
| Create options | `restore_from_snapshot_id` and `mounts` cannot be combined with an agent (the API refuses it); a snapshot of an agent sandbox can be used for rollback, not restored | Use `box.rollback(snapshot_id)` |
| Model runs | `box.agent.run` completed one tiny prompt live ("Reply with exactly one word: ok"). Examples 03 and 10 (with `PROMPT`) spend a few tokens | |

Differences from the other SDKs' agent sandbox that you will meet in pydo:

- `Sandbox.create` does not take `name`, `wait`, `timeout_ms` or `manage_model_access_key`. `name`, and options such as `timeout`, raise `UnsupportedError`.
- Approvals are never answered for you. An unanswered request stays pending until `box.agent.approve(id)`, `reject(id)` or `defer(id)`.
- A `Secret` bound to `hosts` (a `url` works), builder steps on an `Image`, and a host allowlist on a bare sandbox raise `UnsupportedError`.
- `box.delete(purge_history=True)` raises `UnsupportedError`.

## Cost and cleanup

An agent sandbox bills while it exists, including a paused one, and a prompt spends model budget. Every script deletes what it creates, also on errors and Ctrl-C, because the `with` blocks and `finally` clauses run. If a run is killed hard, a sandbox can stay behind: run `python examples/agent_sandbox/13_cleanup.py` to see your old agent sandboxes, or `SESSION_ID=<id> DESTROY=1 python examples/agent_sandbox/02_find_and_destroy.py` to delete one.

## Environment variables

| Variable | Used by | Meaning |
| --- | --- | --- |
| `DIGITALOCEAN_ACCESS_TOKEN` | all | Your API token, `<your-token>` |
| `DIGITALOCEAN_API_URL` | all | API address, `<test-api-address>`; defaults to `https://api.digitalocean.com` |
| `MODEL` | 03, 10 | Model name (default `anthropic-claude-sonnet-5.5`) |
| `MODEL_ACCESS_KEY` | 04 | The key a trigger's agent brings for its own inference |
| `PROMPT` | 10 | A prompt to send; unset means no model call |
| `SESSION_ID` | 02 | The agent sandbox (session) id to fetch |
| `DESTROY` | 02 | `1` deletes the sandbox in `SESSION_ID` |
| `DELETE` | 13 | `1` deletes the old agent sandboxes found; otherwise a dry run |
| `MAX_AGE_HOURS` | 13 | Age limit in hours (default 24) |

The scripts always delete what they create; there is no `KEEP` switch.
