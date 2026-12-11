# **PyDo**

`pydo` is the official Python client library that allows
Python developers to interact with and manage their DigitalOcean
resources through a Python abstraction layer on top of the raw
[DigitalOcean API HTTP Interface](https://developers.digitalocean.com/documentation/v2/).

A top priority of this project is to ensure the client abides by the API
contract. Therefore, the client itself wraps a generated client based
on the [DigitalOcean OpenAPI Specification](https://github.com/digitalocean/openapi) to support all of DigitalOcean's HTTP APIs.

> **🚀 New in v0.29.0 — AI & Inference support**
>
> `pydo` now ships first-class support for DigitalOcean's
> [Inference](https://docs.digitalocean.com/products/inference/) APIs: chat
> completions (with streaming), image generation, audio, batch inference, and
> model listing — all from the same `Client`. Jump to
> [**AI & Inference**](#ai--inference) to get started.

# **Getting Started With the Client**

## Prerequisites

- Python version: >= 3.7.2

## Installation

To install from pip:

```shell
    pip install pydo
```

## Installing a Beta (Pre-Release)

Beta releases are published to PyPI as [PEP 440](https://peps.python.org/pep-0440/)
pre-releases. A normal `pip install pydo` will **not** pick these up — pip
ignores pre-releases by default — so installing a beta is opt-in.

To install the latest pre-release:

```shell
    pip install --pre pydo
```

To pin a specific beta version, use its PEP 440 form. A git tag
`v<major>.<minor>.<patch>-beta.<n>` is normalized to `<major>.<minor>.<patch>b<n>`
on PyPI (for example, `v1.2.3-beta.4` becomes `1.2.3b4`):

```shell
    pip install pydo==<major>.<minor>.<patch>b<n>
```

To include the async extra:

```shell
    pip install --pre "pydo[aio]"
```

> **ℹ️ Notes**
>
> - Betas may be cut from a feature branch and can contain unreleased,
>   in-progress changes. Pin an exact version for reproducible installs.
> - Each beta also has a draft GitHub pre-release with the built wheel/sdist
>   attached, under the repository's
>   [Releases](https://github.com/digitalocean/pydo/releases).
> - To go back to a stable release, run `pip install --upgrade pydo` (without
>   `--pre`).
> - See available versions on the
>   [PyPI release history](https://pypi.org/project/pydo/#history).

## **`pydo` Quickstart**

> A quick guide to getting started with the client.

`pydo` must be initialized with `pydo.Client()`. A DigitalOcean API Token is required. The token can be passed explicitly to `pydo.Client()`, as such:

```python
import os
from pydo import Client

client = Client(token=os.getenv("DIGITALOCEAN_TOKEN"))
```

> **ℹ️ `api_key=` vs `token=` — what's the difference?**
>
> They're the same thing. `token=` and `api_key=` are just two names for
> the same argument, and both work for every API in `pydo` — infrastructure
> and inference. Use whichever name reads better in your code.
>
> What matters is the **credential** you pass in, not the argument name:
>
> | What you're calling | What you need |
> | --- | --- |
> | Infrastructure APIs (`droplets`, `ssh_keys`, `kubernetes`, `volumes`, …) | A DigitalOcean API token (PAT). |
> | Inference APIs (`chat`, `images`, `models`, `audio`, `batches`, `files`, `responses`) | A PAT created with **full access** scope, **or** a **Model Access Key**. |
>
> If you only have a limited-scope PAT, infra calls will work but inference
> calls will fail with a 401. To fix it, create a new PAT with full access,
> or use a Model Access Key instead.
>
> ```python
> # All three of these work — pick the one you like:
> client = Client(token=os.environ["DIGITALOCEAN_TOKEN"])    # full-access PAT
> client = Client(api_key=os.environ["DIGITALOCEAN_TOKEN"])  # same thing, different name
> client = Client(api_key=os.environ["MODEL_ACCESS_KEY"])    # model access key
> ```

#### Example of Using `pydo` to Access DO Resources

Find below a working example for GETting a ssh_key ([per this http request](https://docs.digitalocean.com/reference/api/api-reference/#operation/sshKeys_list)) and printing the ID associated with the ssh key. If you'd like to try out this quick example, you can follow [these instructions](https://docs.digitalocean.com/products/droplets/how-to/add-ssh-keys/) to add ssh keys to your DO account.

```python
import os
from pydo import Client

client = Client(token=os.getenv("DIGITALOCEAN_TOKEN"))

ssh_keys_resp = client.ssh_keys.list()
for k in ssh_keys_resp["ssh_keys"]:
    print(f"ID: {k['id']}, NAME: {k['name']}, FINGERPRINT: {k['fingerprint']}")
```

The above code snippet should output the following:

```shell
ID: 123456, NAME: my_test_ssh_key, FINGERPRINT: 5c:74:7e:60:28:69:34:ca:dd:74:67:c3:f3:00:7f:fe
ID: 123457, NAME: my_prod_ssh_key, FINGERPRINT: eb:76:c7:2a:d3:3e:80:5d:ef:2e:ca:86:d7:79:94:0d
```

**Consult the full list of supported DigitalOcean API endpoints in [PyDo's documentation](https://docs.digitalocean.com/reference/pydo/).**

**Note**: More working examples can be found [here](https://github.com/digitalocean/pydo/tree/main/examples).

## **Sandboxes**

`Sandbox` creates and manages DigitalOcean Sandboxes (`/v2/sandboxes`). It reads the token from `DIGITALOCEAN_ACCESS_TOKEN`, or you can pass `token=`. Import it from `pydo` (or `pydo.sandbox`); the async version is in `pydo.aio`. The sandbox code loads on first use, not on `import pydo`. Errors and types live in `pydo.sandbox`.

```python
from pydo import Sandbox

sandbox = Sandbox.create(
    template="coding-base",        # optional, defaults to coding-base
    size="mars-2vcpu-4gb",         # optional, defaults to mars-2vcpu-4gb
    allow_internet_access=True,    # optional, False limits egress to the platform file-transfer host
    env_vars={"MY_KEY": "value"},  # optional, values are secrets
)
print(sandbox.sandbox_id, sandbox.state)

sandbox.pause()
sandbox.resume()
sandbox.kill()
```

Find existing sandboxes:

```python
again = Sandbox.get(sandbox_id)        # fetch by id
ready = Sandbox.connect(sandbox_id)    # fetch, and resume it if it is paused

for sb in Sandbox.list(state="SANDBOX_STATE_RUNNING"):   # walks every page
    print(sb.sandbox_id, sb.template, sb.info.size_slug)

pages = Sandbox.list(limit=50)         # or one page at a time
while pages.has_next:
    for sb in pages.next_items():
        print(sb.sandbox_id)
```

Clean up:

```python
Sandbox.kill(sandbox_id)    # False if it is already gone
Sandbox.pause(sandbox_id)

with Sandbox.create(template="coding-base") as sandbox:   # killed at the end of the block
    ...
```

`sandbox.get_info()` re-reads the sandbox, `sandbox.is_running()` checks its state, `sandbox.wait_until_running()` polls until it is running, and `sandbox.close()` closes its connection without deleting it.

To bind a token once:

```python
from pydo import SandboxClient

client = SandboxClient(token=os.environ["DIGITALOCEAN_ACCESS_TOKEN"])
sandbox = client.Sandbox.create(template="coding-base")
```

The async version has the same names in `pydo.aio`:

```python
from pydo.aio import Sandbox

async with await Sandbox.create(template="coding-base") as sandbox:
    await sandbox.pause()
    await sandbox.resume()

async for sb in Sandbox.list():
    print(sb.sandbox_id)
```

Every failed call raises a subclass of `SandboxError` with `status`, `code`, `request_id` and, for 429, `retry_after`:

```python
from pydo import Sandbox
from pydo.sandbox import NotFoundError, RateLimitError

try:
    Sandbox.create(template="missing")
except NotFoundError as err:
    print("no such template", err.request_id)
except RateLimitError as err:
    print("retry in", err.retry_after, "s")
```

The other types are `AuthenticationError` (401), `PermissionDeniedError` (403), `InvalidRequestError` (400, 422), `ConflictError` (409), `ServiceError` (5xx) and `SandboxTimeoutError`. An argument the SDK does not support raises `TypeError` before any request is sent. The ones the Agent Sandbox spec names but no API honors (`timeout`, `cpu`, `labels` and so on) raise `UnsupportedError`, which is also a `TypeError` there.

Run commands with `sandbox.commands`:

```python
# A shell command (bash -lc): wait for it and read the result
result = sandbox.commands.run('echo "Hello"', cwd="/workspace",
                              on_stdout=lambda text: print(text, end=""))  # optional, as output arrives
print(result.stdout, result.exit_code)   # a non-zero exit code is returned, not raised

# An executable and its arguments: start it, then attach, write to it or stop it
cmd = sandbox.commands.start("cat", stdin=True)
cmd.write_stdin("hello\n", eof=True)
for event in cmd.stream():               # started, stdout, stderr, exit
    if event.type == "stdout":
        print(event.text, end="")

running = sandbox.commands.list()                    # [CommandInfo(pid, cmd, cwd)]
sandbox.commands.connect(running[0].pid).kill()      # SIGTERM; kill("SIGKILL") to force
```

Build and manage custom templates:

```python
from pydo.sandbox import Template

# Build a template from an OCI image (rebased onto a base template, coding-base by default)
template = Template.create(name="my-template",
                           source_oci_ref="registry.digitalocean.com/my-team/my-image:v1")
template.wait_until_ready()                  # the build is asynchronous; raises if it fails
sandbox = Sandbox.create(template=template.name)

for t in Template.list():
    print(t.template_id, t.name, t.status)
template.update(source_oci_ref="registry.digitalocean.com/my-team/my-image:v2")  # starts a new build
builds = template.builds().next_items()      # [TemplateBuildInfo(build_id, status, error, ...)]
template.delete()                            # False if it is already gone; Template.delete(id) works too
```

Global base templates are not listed: pass them by name to `Sandbox.create`. The async `Template` is in `pydo.aio.sandbox`.

Snapshot a running or paused sandbox:

```python
from pydo.sandbox import Snapshot

# The snapshot is created asynchronously: this returns in the SNAPSHOT_STATE_CREATING state
snapshot = sandbox.create_snapshot(name="before-upgrade", ttl="168h")  # both optional
snapshot.wait_until_ready()                  # polls until complete; raises with the error if it fails
print(snapshot.snapshot_id, snapshot.info.size_bytes)

for s in Snapshot.list(sandbox_id=sandbox.sandbox_id):   # newest first; omit sandbox_id for the whole team
    print(s.snapshot_id, s.name, s.state)
again = Snapshot.get(snapshot.snapshot_id)
snapshot.delete()                            # False if it is already gone; Snapshot.delete(id) works too
```

A snapshot captures the boot disk and memory, not the workspace data disk. A `name` is 1 to 63 lowercase letters, digits and hyphens, checked before the request is sent. `Snapshot.create(sandbox_id, ...)`, `SandboxClient(...).Snapshot` and the async `Snapshot` in `pydo.aio.sandbox` work the same way. The API has no call to start a sandbox from a snapshot yet.

Move files in and out of a sandbox with `sandbox.files.upload` and `sandbox.files.download`, and manage them with the other `sandbox.files` calls:

```python
sandbox.files.upload("/workspace/hello.txt", b"Hello\n")           # bytes
sandbox.files.upload("/workspace/data.bin", "data.bin")            # a str is a local path, streamed from disk
sandbox.files.upload("/workspace/src", "src.tar", is_archive=True) # extract a tar into a directory
sandbox.files.download("/workspace/data.bin", "copy.bin")          # to a path
sandbox.files.download("/workspace/hello.txt", buffer)             # or to a binary file object, such as io.BytesIO()
sandbox.files.download("/workspace/src", "src.tar", as_archive=True)  # a directory as a tar

for entry in sandbox.files.list("/workspace", depth=2):        # depth defaults to 1
    print(entry.type, entry.path, entry.size)                  # type: file, directory, symlink
sandbox.files.get_info("/workspace/hello.txt")                 # FileEntry; NotFoundError if missing
sandbox.files.exists("/workspace/hello.txt")                   # True or False
sandbox.files.make_dir("/workspace/out/logs")                  # creates parents; .created is False if it existed
sandbox.files.move("/workspace/hello.txt", "/workspace/hi.txt")  # returns the entry at its new path
sandbox.files.remove("/workspace/out")                         # a file, or a directory and its contents
```

`upload` and `download` are the only calls that move file content, for a file of any size up to 50 GiB. Both return a `FileTransferResult` with `transfer_id`, `bytes_written` and `sha256`. The upload source is bytes, a path, or a seekable binary file; a `str` is always a path, never the content, so use `b"text"` or `text.encode()` for text. The download destination is a path or a binary file. To read a file into memory, download to an `io.BytesIO()`. Parameters: `concurrency` (default 4) sets how many parts are sent at once, and `on_progress(done, total)` reports bytes.

The bytes go to and from DigitalOcean Spaces in parts, and the API token is never sent to Spaces. The file is hashed before the upload and checked after it; a download is written to a `.part` file and renamed into place only when its SHA-256 matches, so a failed download leaves nothing behind. If a transfer fails it is canceled, and the error carries `transfer_id` for support. When the sandbox is over its transfer limit (429) or the storage is briefly unavailable (503) the SDK retries up to 3 times (0.5 s, 1 s, 2 s, or the `Retry-After` wait), then raises `RateLimitError` or `ServiceError`; a file over 50 GiB raises `TooLargeError`. An empty path raises `SandboxError` before any request is sent. The async version has the same names: `await sandbox.files.upload(...)`.

Without a `Sandbox` object, `client.sandboxes.upload_file(sandbox_id, remote_path, source, ...)` and `client.sandboxes.download_file(sandbox_id, remote_path, dest, ...)` take a sandbox id and do the same thing; `sandbox.files.upload` and `download` call them.

The async version has the same names: `await sandbox.commands.run(...)` and `async for event in cmd.stream()`. Without `on_stdout`/`on_stderr`, `commands.run` makes one request with `wait=true`, so instant commands such as `echo hi` work. The result then also has `timed_out`, `stdout_truncated` and `stderr_truncated`; output is capped at 1 MiB per stream, and `timeout_seconds` is at most 900 (default 60; larger raises `SandboxError`). With a callback, or on a sandbox where the API says `wait=true` is unavailable (the SDK then remembers this and falls back), it starts the command and attaches to its stream; output can only be read while the command runs, so a command that exits before the stream attaches raises `NotFoundError`.

#### Exec

Run a process with `sandbox.exec`. Its output arrives on the same request that starts it, so there is no attach race: prefer it over `commands.run` for short commands. `sandbox.exec(...)` is callable and is the same as `sandbox.exec.run(...)`.

```python
r = sandbox.exec("pytest -x", cwd="/workspace", env={"CI": "1"}, timeout="2m")
print(r.stdout, r.stderr, r.exit_code, r.ok)         # ok means exit_code == 0; a failure does not raise
sandbox.exec("pytest -x", check=True)                # raises CommandError (with .result) on a non-zero exit

result = sandbox.exec.run("echo hello; exit 3")      # a str runs as bash -lc; a list is the argv
print(result.stdout, result.stderr, result.exit_code)  # a non-zero exit code is returned, not raised
sandbox.exec.run(["python", "-c", "print(1)"], cwd="/workspace", env_vars={"A": "1"},
                 timeout_seconds=30, stdin="input\n", on_stdout=print)

with sandbox.exec.start(["cat"]) as session:          # stdin stays open; session.exec_id is set
    session.write_stdin("hi\n")                       # the byte offset is tracked for you
    session.close_stdin()
    for event in session:                             # started, stdout, stderr, exit
        print(event.type, event.text)

with sandbox.exec.start(pty={"rows": 24, "cols": 80}) as shell:  # PTY: no command means the default shell
    shell.resize(40, 120)
```

`env` is an alias of `env_vars`, and `timeout` of `timeout_seconds`: it takes seconds or a string such as `"90s"`, `"10m"` or `"2h"`. Passing both an option and its alias raises `SandboxError`. `CommandError` is a `SandboxError`; its `result` is the `ExecResult`. `session.wait()` returns the `ExecResult`. A stream that ends before the process exits raises `SandboxError`, because the outcome is unknown. An error before the stream starts (such as a template that does not support stdin or a PTY) raises `InvalidRequestError`. The async version has the same names: `await sandbox.exec(...)`, `await sandbox.exec.run(...)` and `async for event in session`.

#### Agent sandboxes (a sandbox with a managed agent)

`Sandbox.create(agent=...)` is the same `POST /v2/sandboxes` with an `agent` object. It returns an `AgentSandbox` (`kind == "session"`): a bare sandbox plus the agent running in it. Every sandbox call works on it, and `box.agent` is the agent.

| You call | API | You get |
| --- | --- | --- |
| `Sandbox.create()` | sandbox API, `POST /v2/sandboxes` | `Sandbox` (`kind == "sandbox"`, has `sandbox_id`) |
| `Sandbox.create(agent=...)` or `Sandbox.create(manifest=...)` | sandbox API, `POST /v2/sandboxes` with `agent` | `AgentSandbox` (`kind == "session"`; `session_id` is the `sandbox_id`) |
| `Sandbox.get(id)`, `Sandbox.connect(id)`, `Sandbox.list()` | sandbox API | `Sandbox` |
| `Sandbox.get(id, kind="session")`, `Sandbox.get_session(id)` | sandbox API, `GET /v2/sandboxes/{id}` | `AgentSandbox` |
| `Sandbox.list(kind="session")` | not supported: `Sandbox.list()` already returns agent sandboxes together with bare ones, with no marker | raises `UnsupportedError` |

```python
from pydo.sandbox import Agent, Bash, Permissions, Sandbox

agent = Agent("opencode", model="anthropic-claude-sonnet-5.5",
              permissions=Permissions(default="ask", allow=[Bash("git *")]))
# Or a manifest (YAML text, which needs PyYAML, or a dict) that names an agent: Sandbox.create(manifest={"harness": "opencode", ...})
with Sandbox.create(agent=agent) as box:        # deleted at the end of the block
    box.exec("runuser -u agent -- git clone https://github.com/acme/app /workspace/app", check=True)  # sandbox API
    result = box.agent.run("Fix the failing test", on_text=print,
                           on_approval=lambda req: req.approve())   # the agent
    box.create_snapshot()                                    # sandbox API
```

The agent's own routes are on `/v2/sandboxes/{id}/agent/`:

| Call | What it does |
| --- | --- |
| `box.agent.run(text, on_text=, on_approval=, timeout=)` | `POST agent/runs`, then reads `GET agent/events` for that run until it completes or fails (or `timeout`, status `"timeout"`) and answers approvals |
| `box.agent.send(text)` | `POST agent/runs`; returns the run id |
| `box.agent.events(replay_from=, cursor=, last_event_id=, device_id=)` | `GET agent/events`, the live feed. Each `event_id` is yielded once; `close()` it to disconnect |
| `box.agent.history(after=, limit=)` | `GET agent/events?replay_only=true`: the transcript, oldest first, as `(events, has_more, next_after)`. `before=` raises `UnsupportedError` |
| `box.agent.approve`, `reject`, `defer`, `resolve_approval`, `on_approval` | `POST agent/approvals/{request_id}` |
| `box.agent.cancel(run_id=None)` | `POST agent/cancel`; returns `{"outcome": "acked" \| "no_turn" \| "unsupported"}` |
| `box.agent.pause`, `resume`, `destroy` | the sandbox's own pause, resume and delete |
| `box.trigger(...)`, `Trigger`, `Sandbox.trigger(...)` | the Hosted Agents triggers API on the `mem1` region (`https://api-mem1.digitalocean.com`) when the API URL is the default; a custom API URL is used as given; there is no region option; a bound trigger uses the sandbox id as the session id |

`box.status` is the sandbox state (`SANDBOX_STATE_RUNNING`), from the last call. `box.kill()` and `box.delete()` delete the sandbox and return `False` when it is gone; `delete(purge_history=True)` raises `UnsupportedError`. `box.exec` runs as root: wrap a command in `runuser -u agent --` to run it as the user the agent runs as. `box.fork()` returns agent sandboxes. A snapshot of an agent sandbox can roll it back, but cannot be restored into a new sandbox.

- **`kind` on `get` and `list`:** `kind` is `"sandbox"` by default. An unknown kind raises `SandboxError` before any request. `list(kind="session")` raises `UnsupportedError`: use `list()` (which takes `state`, `limit` and `next_token`) and `get_session(id)`.
- **Create options:** `Agent(harness, model=, env=, secrets=, permissions=)` (or a dict of those) goes into the `agent` object; `Agent.env` joins `env_vars`. `template` defaults to `coding-<harness>`. `size`, `env_vars`, `allow_internet_access`, `egress` (sent as `network`), `network`, `workspace_id`, `ingress_ports` and `idempotency_key` (a random UUID by default, as for a bare create) go to the create body. `restore_from_snapshot_id` and `mounts` raise `UnsupportedError`. A `manifest` is split into the `agent` object (`harness`, `model`, `permissions`, `secrets`, `system_prompt`, `skills`, `tools`, `framework`, `inputs`, `runtime_config`, `openai_session_id`) and the create fields (`template`, `size`, `env` or `env_vars`, `egress`, `network`, `allow_internet_access`, `workspace_id`, `ingress_ports`); any other key raises `UnsupportedError` naming it, and the other create options cannot go with it. A manifest must name an agent (`harness: opencode`), not `sandbox` or `none`: for a bare sandbox call `Sandbox.create()`.
- **Bare sandbox:** it has an `agent` attribute, but any use of it (`sbx.agent.run(...)`, `sbx.agent("codex")`) raises `UnsupportedError` and makes no request.
- **Approvals:** `on_approval` gets an `ApprovalRequest` (`req.id`, `req.tool`) and answers with `approve()`, `reject(reason)` or `defer()`. A request left unanswered stays pending: answer it later with `box.agent.approve(req.id)`. Unlike `AgentSession.run`, `box.agent.run` does not approve on its own. An unknown or answered id raises `NotFoundError`.
- **Errors:** Hosted Agents errors come back as the sandbox error classes by HTTP status (`NotFoundError`, `ConflictError`, ...), so one `except` covers both APIs. `AuthError`, `StateError` and `CommandTimeoutError` are the spec's names for `AuthenticationError`, `ConflictError` and `SandboxTimeoutError`; `NotSupportedError` is `UnsupportedError`. A failed image build raises `BuildError` (with `.log`).
- **Triggers:** trigger calls go to `https://api-mem1.digitalocean.com` when the API URL is the default (sandbox calls keep `https://api.digitalocean.com`); a custom `api_url` / `DIGITALOCEAN_API_URL` is used for both. Region is not selectable. `Trigger.create(name=, prompt=, agent= | manifest= | sandbox=box, cron="0 9 * * 1-5" | webhook="github", timezone=, output=Email(...) | Slack(url))` returns a handle: `t.url` and `t.secret` (a webhook; the secret is shown once), `t.pause()`, `t.resume()`, `t.update(name=, prompt=)`, `t.rotate_secret()`, `t.delete()`, and `t.executions.list()` / `.get(id)` / `.cancel(id)`. `Trigger.for_sandbox(box)` finds the trigger that binds a session, and `Trigger.get_by_id(id)` reads one. `Sandbox.trigger(...)` and `box.trigger(...)` are the lower-level calls: they return the trigger record (a webhook returns `WebhookTrigger(trigger, setup)`). A fresh trigger starts a new agent sandbox per run and needs an agent with `permissions` that never ask, and its own model key in `secrets`; a bound one (`sandbox=box`, or `pause=True` to pause the session first) resumes that session each run. Not built yet: `profile` and `follow_latest`.
- **Async:** `from pydo.aio.sandbox import Sandbox, Agent` has the same names with `await`, `async with` and `async for`. `box.exec_stream(...)` is not a coroutine: `async for chunk in box.exec_stream("npm ci")`. `box.agent.events()` is awaited, then used with `async for`.

#### Agent Sandbox spec: what is built

The shapes from the Agent Sandbox spec are in `pydo.sandbox`. Anything the spec names that no API can honor yet raises `UnsupportedError` (also `NotSupportedError`) before any request, so a setting is never quietly ignored.

```python
from pydo.sandbox import Agent, Bash, Image, Permissions, Sandbox

with Sandbox.create(
    image=Image.coding(),
    egress=["github.com", "api.openai.com"],
    secrets={"GITHUB_TOKEN": gh_token},
    agent=Agent("opencode", secrets={"OPENAI_API_KEY": key},
                permissions=Permissions(default="ask", allow=[Bash("git *")], deny=[Bash("rm -rf *")])),
) as sbx:
    for chunk in sbx.exec_stream("pytest -q"):      # chunk.stream is "stdout" or "stderr"; chunk.text
        print(chunk.text, end="")
```

| Spec | Status |
| --- | --- |
| `Agent`, `box.agent.run/send/events/history/approve/reject/defer/on_approval/cancel` | Built, on the sandbox's `agent/` routes |
| `Permissions`, `Bash`, `egress` (host list, `"none"`, `"unrestricted"`, `{"allow_hosts", "allow_ips"}`), `secrets` (also `Secret(value, url=...)`), `image` (a name, `Image.coding()`) | Built on an agent. A bare sandbox takes `egress` as `"none"`, `[]` or `"unrestricted"` only, and `secrets` as env vars |
| `exec`, `exec_stream`, `spawn`, `processes`, `files`, `create_snapshot`, `fork`, `rollback`, `delete()` on an agent sandbox | Built: the bare sandbox's (`purge_history` is refused) |
| `Trigger.create`, `Trigger.cron`, `Trigger.for_sandbox`, `Trigger.get_by_id`, trigger `pause`/`resume`/`update`/`rotate_secret`/`delete`/`executions`, `Email`, `Slack` | Built, over the Hosted Agents triggers API |
| `Image.from_registry(ref).build(name)`, `Image.list()`, `BuildError` | Built |
| `Image.ubuntu`, `from_dockerfile`, `apt_install`, `pip_install`, `run`, `with_harness`, the other ready-made environments | Not built: they raise when used to create or build |
| `Secret(value, hosts=...)`, `managed`, `cpu`, `memory_gb`, `timeout`, `idle_timeout`, `on_idle`, `metadata`, `labels`, `workspace`, `profile`, `signals`, `gpu`, and `name`; `mounts` and `restore_from_snapshot_id` with an agent | Not built: refused. There is no API for them |
| `box.agent.detach`, `box.agent.spawn`, `box.agent.files` | Not built: `detach` raises; use `box.spawn` and `box.files` (the sandbox's own) |

`image` on an agent is sent as `template`, and `egress` as `network` (or `allow_internet_access`). The token is read from `DIGITALOCEAN_ACCESS_TOKEN`, then `DIGITALOCEAN_TOKEN`.

Known limits, checked against the internal test API:

- `Sandbox.create(agent=...)` waits for the sandbox to run (about 3 s) and deletes it if it will not. There is no `wait=False`, `timeout`, `name` or `manage_model_access_key`: the create API takes none of them.
- The API answers 404 for an unknown approval id (`box.agent.approve("nope")`), not 204.
- `box.exec` runs as root, not as the agent user: wrap a command in `runuser -u agent --` when the agent must be able to write what it creates.
- `box.agent.events()` can be resumed after a drop with `last_event_id=`; the SDK does not reconnect on its own.

Runnable examples: [examples/agent_sandbox](examples/agent_sandbox) (create and delete, find and delete, run with approvals, triggers).

## **AI & Inference**

> Talk to models on DigitalOcean's
> [Inference](https://docs.digitalocean.com/products/inference/) platform with
> the same `pydo.Client`.

The snippets below use a **DigitalOcean PAT created with full access scope**
(required for inference APIs). A Model Access Key works too — see
the [credentials note](#pydo-quickstart) above.

There is also a separate namespace for inference: `from pydo.inference
import Client` (and `from pydo.inference.aio import Client` for async).
Both are drop-in equivalents — the snippets below use it.

#### Chat completions (streaming)

```python
import os
from pydo.inference import Client

client = Client(token=os.environ["DIGITALOCEAN_TOKEN"])  # PAT with full access scope

stream = client.chat.completions.create(
    model="llama3.3-70b-instruct",
    messages=[{"role": "user", "content": "Tell me some fun facts about sharks"}],
    max_tokens=512,
    stream=True,
)

for chunk in stream:
    if not chunk.choices:
        continue
    delta = chunk.choices[0].delta
    piece = delta.get("reasoning_content") or delta.get("content")
    if piece:
        print(piece, end="", flush=True)
print()
```

#### Image generation

```python
import os, base64
from pydo.inference import Client

client = Client(token=os.environ["DIGITALOCEAN_TOKEN"])  # PAT with full access scope

result = client.images.generate(
    model="openai-gpt-image-1",
    prompt="A friendly cartoon shark typing on a laptop at a sunny beach",
    n=1,
)

with open("output.png", "wb") as f:
    f.write(base64.b64decode(result.data[0].b64_json))

print("Image saved as output.png")
```

#### List available models

```python
import os
from pydo.inference import Client

client = Client(token=os.environ["DIGITALOCEAN_TOKEN"])  # PAT with full access scope

models = client.models.list()
for model in models["data"]:
    print(model["id"])
```

Runnable versions of the snippets above live in
[`examples/inference/`](examples/inference/):

- [`chat_completion_stream.py`](examples/inference/chat_completion_stream.py)
- [`image_generation.py`](examples/inference/image_generation.py)
- [`list_models.py`](examples/inference/list_models.py)
- [`async_chat_completion.py`](examples/inference/async_chat_completion.py)
  — uses `pydo.inference.aio.Client`

For more (audio, batches, agents, async streaming responses, file uploads,
etc.), see the `inference_*.py` scripts in [`examples/`](examples/).

#### Pagination Example

Below is an example on handling pagination. One must parse the URL to find the
next page.

```python
import os
from pydo import Client
from urllib.parse import urlparse, parse_qs

client = Client(token=os.getenv("DIGITALOCEAN_TOKEN"))

paginated = True
page = 1

while paginated:
    resp = client.ssh_keys.list(per_page=50, page=page)

    for k in resp["ssh_keys"]:
        print(f"ID: {k['id']}, NAME: {k['name']}, FINGERPRINT: {k['fingerprint']}")

    pages = resp.get("links", {}).get("pages", {})
    if "next" in pages:
        parsed_url = urlparse(pages["next"])
        page = int(parse_qs(parsed_url.query)["page"][0])
    else:
        paginated = False
```

#### Async Usage

For async, import from `pydo.aio` (full surface) or `pydo.inference.aio`
(inference-focused). The surface is identical to the sync counterpart —
same constructor, same operation groups — just `await` the calls. Use
`async with` so the underlying transport closes cleanly.

```python
import asyncio, os
from pydo.inference.aio import Client  # or: from pydo.aio import Client

async def main():
    async with Client(api_key=os.environ["DIGITALOCEAN_TOKEN"]) as client:
        resp = await client.chat.completions.create(
            model="llama3.3-70b-instruct",
            messages=[{"role": "user", "content": "Hello!"}],
        )
        print(resp)

asyncio.run(main())
```

#### Retries and Backoff

By default the client uses the same retry policy as the [Azure SDK for Python](https://learn.microsoft.com/en-us/python/api/azure-core/azure.core.pipeline.policies.retrypolicy?view=azure-python)
retry policy. If you'd like to modify any of these values, you can pass them as
keywords to your client initialization:

```python
client = Client(token=os.getenv("DIGITALOCEAN_TOKEN"), retry_total=3)
```

or

```python
client = Client(token=os.getenv("DIGITALOCEAN_TOKEN"), retry_policy=MyRetryPolicy())
```

# **Contributing**

> Visit our [Contribuing Guide](CONTRIBUTING.md) for more information on
> getting involved in developing this client.

# **Tests**

> The tests included in this repo are used to validate the generated client.
> We use `pytest` to define and run the tests.

**_Requirements_**

- Python 3.7+
  - Can be installed using something like
    [pyenv](https://github.com/pyenv/pyenv)
    - used to manage different installed versions of python.
    - can also manage python virtual environments (with a plugin)
  - [Poetry](https://python-poetry.org/docs/#installation).
    - can also be configured to manage python virtual environments.

There are two types of test suites in the `tests/` directory.

#### Mocked Tests: `tests/mocked/`

Tests in the `mocked` directory include:

- tests that validate the generated client has all the expected classes and
  methods for the respective API resources and operations.
- tests that exercise individual operations against mocked responses.

These tests do not act against the real API so no real resources are created.

To run mocked tests, run:

```shell
make test-mocked
```

#### Integration Tests: `tests/integration/`

Tests in the `integration` directory include tests that simulate specific
scenarios a customer might use the client for to interact with the API.
**_IMPORTANT:_** these tests require a valid API token and **_DO_** create real
resources on the respective DigitalOcean account.

To run integration tests, run:

```shell
DIGITALOCEAN_TOKEN=... make test-integration
```

#### Test Customizations

Some test values can be customized so integration tests can exercise different
scenarios. For example, test use a default region to create resources. All the
default values are managed in the
[tests/integration/defaults.py](tests/integration/defaults.py) file. Any value
that has `environ.get()` can be overwritten by setting the respective environment
variable.

#### Tests with Docker

The included Dockerfile is a developler convenience to test the package in
isolation.

To use it, first build the image. Run:

```shell
docker build -t pydo:dev .
```

##### Use the interactive python shell

Open the python shell:

```shell
docker run -it --rm --name pydo pydo:dev python
```

The above will launch an interactive python shell and display the following:

```shell
Skipping virtualenv creation, as specified in config file.
Python 3.10.5 | packaged by conda-forge | (main, Jun 14 2022, 07:06:46) [GCC 10.3.0] on linux
Type "help", "copyright", "credits" or "license" for more information.
>>>
```

From here you can use the client interactively:

```shell
>>> from pydo import Client
>>> c = Client(DIGITALOCEAN_TOKEN)
>>> c.droplets.list()
```

Alternatively, the tests can be run by attaching the tests as a volume and
running pytest directly.

Run:

```shell
docker run -it --rm --name pydo -v $PWD/tests:/tests pydo:dev pytest tests/mocked
```

# **Known Issues**

> This selection lists the known issues of the client generator.

#### `kubernetes.get_kubeconfig` Does not serialize response content

In the generated Python client, calling client.kubernetes.get_kubeconfig(cluster_id) raises a deserialization error when the response content-type is application/yaml. This occurs because the generator does not correctly handle YAML responses. We should investigate whether the OpenAPI spec or generator configuration can be adjusted to support this content-type. If not, the issue should be reported upstream to improve YAML support in client generation.

Workaround (with std lib httplib):

```python
from http.client import HTTPSConnection

conn = HTTPSConnection('api.digitalocean.com')
conn.request(
    'GET',
    f'/v2/kubernetes/clusters/{cluster_id}/kubeconfig',
    headers={'Authorization': f'Bearer {os.environ["DIGITALOCEAN_TOKEN"]}'}
)
response = conn.getresponse()

if response.getcode() > 400:
    msg = 'Unable to get kubeconfig'
    raise RuntimeError(msg)

kube_config =  response.read().decode('utf-8')
conn.close()
```

#### `invoices.get_pdf_by_uuid(invoice_uuid=invoice_uuid_param)` Does not return PDF

In the generated python client, when calling `invoices.get_pdf_by_uuid`, the response returns a Iterator[bytes] that does not format correctly into a PDF.

#### Getting documentation via cli "help(<client function>)"

Currently, calling the "help(<client function>)" includes the API documentation for the respective operation which is substantial and can be confusing in the context of this client.

#### projects.delete(project_id=project_id) expects a request body

This is a backend issue with the API endpoint. The API endpoint expects the header `content-type: application/json` to be set. If you do not set it you will receive a 415. Since the endpoint doesn't require a request or response body, it is an unnecessary header. For this to work in Pydo, ensure `application/json` header is passed in, as such:

```python
    custom_headers = {"Content-Type": "application/json"}
    delete_resp = client.projects.delete(
        headers=custom_headers, project_id=project_id
    )
```

# **Roadmap**

> This section lists short-term and long-term goals for the project.
> **Note**: These are goals, not necessarily commitments. The sections are not intended to represent exclusive focus during these terms.

Short term:

> Usability, stability, and marketing.

Short term, we are focused on improving usability and user productivity (part of this is getting the word out).

- Documentation
  - Support an automated process for creating comprehensive documentation that explains working of codes
  - Support a clean cli `help(<client function>)` documentation solution
- Release stability
  - define release strategy
  - pip release

Long term:

> Model support, expand on supporting functions, deepen AI/Inference coverage

- The client currently inputs and outputs JSON dictionaries. Adding models would unlock features such as typing and validation.
- Add supporting functions to elevate customer experience (i.e. adding a funtion that surfaces IP address for a Droplet)
- **AI & Inference**: continue expanding coverage of
  [Inference](https://docs.digitalocean.com/products/inference/)
  alongside the infrastructure APIs — keeping chat, images, audio, batches,
  responses, agents, and model management feature-complete and idiomatic
  from the same `pydo.Client`. `pydo` is an
  infrastructure **and** AI SDK; both surfaces are first-class going forward.
