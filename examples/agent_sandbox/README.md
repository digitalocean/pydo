# Agent sandbox examples

An agent sandbox is a sandbox with an AI coding agent in it. You create it from code, run commands in it, send the agent prompts, answer its tool approvals, pause it and destroy it. `pydo.sandbox` is the Python SDK for it. Each example below is a few lines of customer code, and each is also a script in this folder that you can run.

It is the same `Sandbox` class as the bare-sandbox examples in [`../sandbox`](../sandbox/README.md), with one extra argument: `Sandbox.create(agent=...)`.

| | Bare sandbox | Agent sandbox |
| --- | --- | --- |
| Create | `Sandbox.create()` | `Sandbox.create(agent=Agent(...))` or `manifest=` |
| Returns | `Sandbox` (`kind == "sandbox"`) | `AgentSandbox` (`kind == "session"`) |
| Ids | `sandbox_id` | `session_id` and `sandbox_id` |
| API behind it | Sandbox API, `/v2/sandboxes` | Hosted Agents API, `/v2/agents/sessions` |
| `box.agent` | raises `UnsupportedError` | the agent: `run`, `send`, `exec`, `pause`, ... |
| `box.exec`, `box.files`, ... | the sandbox API | `exec`, `pause`, `resume` run through the harness; the rest raise `UnsupportedError` |
| `kill()` | deletes the sandbox | destroys the session, its sandbox and its saved config |
| Find by id | `Sandbox.get(id)` | `Sandbox.get_session(id)` or `Sandbox.get(id, kind="session")` |

Status: pre-release. The examples were checked against an internal test API. Some sandbox calls are refused on an agent sandbox (see [Known limits](#known-limits)).

## Set up

You need Python 3.8 or newer, a DigitalOcean API token that can use sandboxes and Hosted Agents, and the address of the API you test against.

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

Check that they work. This creates an agent sandbox, runs one command and destroys it. It does not call the model:

```python
from pydo import Sandbox
from pydo.sandbox import Agent

with Sandbox.create(agent=Agent("opencode", model="anthropic-claude-sonnet-5.5")) as box:
    print(box.agent.exec("echo", "it works").stdout)
```

If that prints `it works`, run the examples.

## Run the examples

Run each script from the repository root, for example `python examples/agent_sandbox/01_create_and_kill.py`. Creating a session takes about 3 seconds.

| Script | What it does | Model |
| --- | --- | --- |
| [`01_create_and_kill.py`](01_create_and_kill.py) | Creates an agent sandbox, prints its ids and `kind`, runs `echo` through the harness, destroys it | no |
| [`02_find_and_destroy.py`](02_find_and_destroy.py) | Lists sessions, fetches one by id, destroys it with `DESTROY=1` | no |
| [`03_run_with_approvals.py`](03_run_with_approvals.py) | Sends a prompt, streams the answer, answers tool approvals | yes |
| [`04_triggers.py`](04_triggers.py) | Creates a cron trigger that starts a session per run, then deletes it | no (needs `MODEL_ACCESS_KEY` to run later) |
| [`05_two_apis.py`](05_two_apis.py) | `box.exec` next to `box.agent.exec`, a refused sandbox call, and what `kill()` does | no |
| [`06_permissions.py`](06_permissions.py) | Builds a `Permissions` policy, prints the manifest block, creates a session with it | no |
| [`07_secrets_egress_image.py`](07_secrets_egress_image.py) | `secrets=`, `egress=`, `image=` on create, and what the SDK refuses | no |
| [`08_errors.py`](08_errors.py) | Provokes and catches the errors, with the spec's alias names | no |
| [`09_client.py`](09_client.py) | `SandboxClient(token=..., api_url=...)` with the agent forms | no |
| [`10_events_history.py`](10_events_history.py) | Opens the event stream and reads history; `PROMPT=...` sends one prompt | no (yes with `PROMPT`) |
| [`11_lifecycle.py`](11_lifecycle.py) | Pause, resume, `wait_until_ready`, `status` and `pause_reason` | no |
| [`12_async.py`](12_async.py) | The same flow with `pydo.aio.sandbox` | no |
| [`13_cleanup.py`](13_cleanup.py) | Lists your sessions and ages; `DELETE=1` destroys old live ones | no |
| [`14_attach_by_id.py`](14_attach_by_id.py) | Gets a session by id in a second handle and destroys it from there | no |
| [`15_clone_then_run.py`](15_clone_then_run.py) | Clones a repo with `box.exec` (as the agent user), then has the agent change it | yes |

Every script that creates something destroys it at the end, also when it fails or you press Ctrl-C.

## 1. Create and kill

```python
agent = Agent("opencode", model="anthropic-claude-sonnet-5.5")
with Sandbox.create(agent=agent) as box:
    print(box.session_id, box.sandbox_id, box.kind)
    print(box.agent.exec("echo", "hello").stdout)
    print(box.agent.refresh().status)
```

`Sandbox.create(agent=...)` returns once the session is ready. The `with` block destroys it on exit. `box.agent.exec` takes the command as separate arguments (`"echo", "hello"`, no shell) and returns an object with `exit_code`, `stdout` and `duration_ms`. Expect the two ids, `kind: session`, your echo line, `SESSION_STATUS_READY` and `destroyed`.

Try this: print `box.agent.exec("uname", "-a").stdout`, or `box.agent.exec("sh", "-c", "echo $HOME")` to use a shell.

## 2. Find and destroy

```python
for box in Sandbox.list(kind="session"):
    print(box.session_id, box.status, box.sandbox_id)

box = Sandbox.get(session_id, kind="session")   # or Sandbox.get_session(session_id)
box.kill()                                       # False when it is already gone
```

`kind` picks the API: without it, `Sandbox.get` and `Sandbox.list` are the sandbox API and return bare sandboxes. The script lists first and destroys only when you pass both `SESSION_ID` and `DESTROY=1`. Expect one line per live session, then `no such session: 404`.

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

A trigger starts a fresh session for each run, on a schedule or from a webhook. Its sessions get no managed inference key, so the agent brings its own in `secrets={"MODEL_ACCESS_KEY": ...}`, and it needs permissions that never ask, because no person is there. The script creates the trigger, prints its id and next run, then deletes it, so it never runs the agent. To run an existing session on a schedule use `box.trigger(...)`.

Try this: add `output=Email("you@example.com")` to be told when a run finishes.

## 5. Two APIs

```python
box.agent.exec("echo", "via the harness")   # harness API: /v2/agents/sessions/{session_id}/...
box.exec("echo via box.exec")               # the same harness exec, with a shell string, run as the `agent` user
box.kill()                                  # harness: destroys the whole session
```

An agent sandbox has one API: the harness. `box.exec` runs as the `agent` user unless you pass `user="root"`. `box.exec`, `box.pause()` and `box.resume()` run through the harness session, as `box.agent.exec`, `box.agent.pause()` and `box.agent.resume()`. The other sandbox calls (`exec_stream`, `spawn`, `processes`, `commands`, `files`, `get_info`, `is_running`, `create_snapshot`) raise `UnsupportedError` and make no request (see [Known limits](#known-limits)). `kill()` destroys the session and its config. Expect the ids, `agent.exec : via the harness`, `box.exec : via box.exec exit 3`, the `box.files` refusal, `kill : True -> SESSION_STATUS_DESTROYED`, and `kill again : False`.

Try this: read `box.status` before and after `box.agent.refresh()`. It is the record from the last read, not a request.

## 6. Permissions

```python
permissions = Permissions(default="ask", allow=[Bash("git *"), "file.read"], deny=[Bash("rm -rf *")])
print(json.dumps(permissions.to_manifest(), indent=2))
agent = Agent("opencode", model=..., permissions=permissions)
```

`Permissions` makes the manifest `permissions` block: a default, and one rule per entry. The platform takes the last matching rule, so rules go out as allow, then ask, then deny: a deny always beats an allow. A string names a tool, `Bash("git *")` matches bash commands by glob, and a dict such as `{"tool": "bash"}` passes through. The session record does not echo the policy, so the script prints the block it sends, then creates and destroys a session with it. Expect the JSON, the session id and `destroyed`.

Try this: add `ask=["file.write"]` and see where the new rule lands in the list.

## 7. Secrets, egress and image

```python
Sandbox.create(
    agent=agent,
    secrets={"API_TOKEN": "demo-value"},
    egress=["pypi.org", "github.com"],     # or "none", or "unrestricted"
    image=Image.coding(),
)
```

`secrets` become environment variables in the sandbox. `egress` limits where it can connect: a host list, `"none"` or `"unrestricted"`. `Image.coding()` is the default environment. The script reads the secret back inside the sandbox (`API_TOKEN is set: yes`), then shows three refusals, each an `UnsupportedError` raised before any request: a `Secret` bound to hosts, a host allowlist on a bare sandbox (the sandbox API has only all or nothing), and `Image.from_registry(...)` (build it first with `image.build("name")`).

Try this: pass `egress="none"` and run `curl` through `box.agent.exec`.

## 8. Errors

```python
try:
    sbx.agent.run("hello")          # bare sandbox
except UnsupportedError as err:
    print(err.message)
```

Every failure is a `SandboxError`. The script provokes six, most of them without a request: `.agent` on a bare sandbox, `kind="nope"`, `box.delete(purge_history=True)`, `timeout=` on create (a "not built yet" option), `agent` with `manifest`, and a `NotFoundError` for a session that does not exist, which carries `status` 404 and a `request_id`. The spec's names are aliases: `StateError` is `ConflictError`, `AuthError` is `AuthenticationError`, `NotSupportedError` is `UnsupportedError`, and the script checks it with `is` and `isinstance`.

Try this: catch `SandboxError` once and branch on `err.status`.

## 9. Client

```python
client = SandboxClient(token=os.environ["DIGITALOCEAN_ACCESS_TOKEN"], api_url=os.environ.get("DIGITALOCEAN_API_URL"))
box = client.Sandbox.create(agent=agent)
client.Sandbox.get_session(box.session_id)
client.Sandbox.list(kind="session")
```

`SandboxClient` binds a token and API address once, so each call needs neither. Use it when one program talks to more than one account or API. Expect `created`, `found`, `listed  : True` and `destroyed`.

Try this: build two clients with different tokens and list the sessions of each.

## 10. Events and history

```python
stream = box.agent.events()          # live feed; close() it to disconnect
page = box.agent.history(before=event_id, limit=10)
box.agent.send("prompt")             # queues a prompt, returns the run id
box.agent.run("prompt")              # send, then read the feed until the turn ends
```

`send` returns at once and the answer arrives on `events()`; `run` waits for it. `history(before=...)` reads older events, so it needs an event id (the API only pages backwards from one). `events()` takes no `timeout`: close the stream yourself. A new session has already logged a few `run.log` events while it starts (`preparing workspace`, `starting opencode`, and so on), so the script reads the feed for 3 seconds, closes it, and pages back through history from the newest event it saw. The feed stays open until you close it, so the script closes it from a timer. Set `PROMPT="say hi"` to send one prompt and read the events for up to 30 seconds (this calls the model).

Try this: `PROMPT="say hi" python examples/agent_sandbox/10_events_history.py`

## 11. Lifecycle

```python
box.agent.pause()
info = box.agent.refresh()           # info.status, info.get("pause_reason")
box.agent.resume()
box.agent.wait_until_ready()
```

Pause and resume are on the harness API, so they work on every session. Expect `SESSION_STATUS_READY`, then `SESSION_STATUS_PAUSED` with `pause_reason: manual`, then ready again and a command that still runs. `box.pause()` and `box.resume()` are the same calls.

Try this: write a file with `box.agent.exec("sh", "-c", "echo hi > /tmp/a")`, pause, resume and read it back.

## 12. Async

```python
from pydo.aio.sandbox import Agent, Sandbox

async with await Sandbox.create(agent=agent) as box:
    result = await box.agent.exec("echo", "hello from async")
    info = await box.agent.refresh()
```

`pydo.aio.sandbox` has the same names. Every call that makes a request is awaited, `Sandbox.create` needs `await` before `async with`, and `Sandbox.list(kind="session")` is an `async for`. Expect the same output as example 1.

Try this: create three sessions with `asyncio.gather`, with an `async with` for each.

## 13. Cleanup

```python
for box in Sandbox.list(kind="session"):
    if box.status != "SESSION_STATUS_DESTROYED" and old_enough(box):
        box.kill()
```

The script prints each session's id, status and age, and counts the live ones older than `MAX_AGE_HOURS` (default 24). It destroys nothing unless you set `DELETE=1`. It sees every session your token can see, including your teammates', so read the dry run first. Destroyed sessions do not appear in the list on the test API.

Try this: `MAX_AGE_HOURS=72 python examples/agent_sandbox/13_cleanup.py`

## 14. Attach by id

```python
second = Sandbox.get_session(first.session_id)
second.kill()    # True
first.kill()     # False: already gone
```

Any process with the session id and a token can get a handle on it. Destroying is shared, so the second `kill()` returns `False` instead of raising. Use `box.close()` to close a handle's connection without destroying the session.

Try this: print `first.agent.refresh().status` after the kill.

## 15. Clone, then run the agent

```python
box.exec("git clone https://github.com/octocat/Hello-World /workspace/app", check=True)
box.agent.run("Create /workspace/app/NOTES.txt with the line `hello`.")
box.exec("cat /workspace/app/NOTES.txt")
```

`box.exec` runs as the `agent` user, the user the agent runs as, so the agent can write the clone. A root exec would leave `/workspace/app` read-only to it. Pass `user="root"` for root. This calls the model. Expect the `ls -ld` line owned by `agent`, `status: ...` and `hello`.

Try this: run `box.exec("id", user="root")` and compare it with `box.exec("id")`.

## Known limits

| Area | What happens | What to do |
| --- | --- | --- |
| Sandbox API calls: `box.exec_stream`, `box.spawn`, `box.files`, `box.commands`, `box.processes`, `box.get_info`, `box.is_running`, `box.create_snapshot` | `UnsupportedError`, no request: the sandbox API does not serve a session's sandbox (it answers 404 "sandbox not found") | `box.exec`, `box.pause()` and `box.resume()` are mapped to the harness. Use `box.agent.refresh()` or `box.status`, `box.agent.upload_file` and `box.agent.download_file` |
| `box.exec` user | The harness exec runs as root, so `box.exec` wraps the command as `runuser -u agent -- ...` by default: files it creates under `/workspace` are writable by the agent. This assumes the template's agent user is named `agent` | Pass `user="root"` to run as root, or another name for another user |
| `box.exec` options `env`, `stdin`, `on_stdout`, `on_stderr`, `pty`, `exec.stream`, `exec.start` | `UnsupportedError`: the harness exec takes `cwd` and `timeout` only and returns when the command exits | Put `env` in the command (`FOO=1 cmd`) or use `Agent(env=...)` |
| Leaving `box.agent.events()` early | Closing the stream from a timer makes urllib3 raise an `AttributeError` inside the loop, and azure-core logs "Unable to stream download" | Catch `(OSError, ValueError, AttributeError)` as example 10 does |
| Model runs | `box.agent.run` completed one tiny prompt live ("Reply with exactly one word: ok" streamed `ok`). Examples 03 (approve and reject paths) and 10 (with `PROMPT`) were run live and complete | Each spends a few tokens |

Differences from the other SDKs' agent sandbox that you will meet in pydo:

- `Sandbox.create` does not take `name`, `wait`, `timeout_ms` or `manage_model_access_key`. `name`, and options such as `timeout`, raise `UnsupportedError`; the session names itself.
- `box.agent.cancel()` raises `UnsupportedError`: the sessions API has no cancel.
- Approvals are never answered for you. An unanswered request stays pending until `box.agent.approve(id)`, `reject(id)` or `defer(id)`.
- A `Secret` bound to hosts, builder steps on an `Image`, and a host allowlist on a bare sandbox raise `UnsupportedError`.
- `box.delete(purge_history=True)` raises `UnsupportedError`.

## Cost and cleanup

An agent sandbox bills while it exists, including a paused one, and a prompt spends model budget. Every script destroys what it creates, also on errors and Ctrl-C, because the `with` blocks and `finally` clauses run. If a run is killed hard, a session can stay behind: run `python examples/agent_sandbox/13_cleanup.py` to see your old sessions, or `SESSION_ID=<id> DESTROY=1 python examples/agent_sandbox/02_find_and_destroy.py` to destroy one. After `kill()` the session record stays readable with the status `SESSION_STATUS_DESTROYED`.

## Environment variables

| Variable | Used by | Meaning |
| --- | --- | --- |
| `DIGITALOCEAN_ACCESS_TOKEN` | all | Your API token, `<your-token>` |
| `DIGITALOCEAN_API_URL` | all | API address, `<test-api-address>`; defaults to `https://api.digitalocean.com` |
| `MODEL` | 03, 10 | Model name (default `anthropic-claude-sonnet-5.5`) |
| `MODEL_ACCESS_KEY` | 04 | The key a trigger's agent brings for its own inference |
| `PROMPT` | 10 | A prompt to send; unset means no model call |
| `SESSION_ID` | 02 | The session to fetch |
| `DESTROY` | 02 | `1` destroys the session in `SESSION_ID` |
| `DELETE` | 13 | `1` destroys the old live sessions found; otherwise a dry run |
| `MAX_AGE_HOURS` | 13 | Age limit in hours (default 24) |

The scripts always destroy what they create; there is no `KEEP` switch.
