# Sandbox examples

A sandbox is a small Linux machine in the DigitalOcean cloud that you create from code, run commands in, pause, snapshot and delete. `pydo.sandbox` is the Python SDK for it: it wraps the `/v2/sandboxes` API, turns failures into typed exceptions, and gives you a sandbox object with `exec`, `commands`, `files` and snapshot methods. Each example below is a few lines of customer code, and each is also a script in this folder that you can run.

Status: pre-release. The examples were checked against an internal test API, where some calls do not work yet (see [What works today](#what-works-today--known-issues)). Those scripts say so and carry on instead of crashing.

## Set up

You need Python 3.8 or newer, a DigitalOcean API token that can use sandboxes, and the address of the API you test against.

Install from this repository (a clone of `pydo`, on the `feat/sandbox-sdk` branch):

```shell
python -m venv .venv && . .venv/bin/activate
pip install -e .
```

Or install the package straight from GitHub:

```shell
pip install "pydo @ git+https://github.com/digitalocean/pydo.git@feat/sandbox-sdk"
```

Set your credentials. The SDK reads both variables, so your code does not need to pass them:

```shell
export DIGITALOCEAN_ACCESS_TOKEN=<your-token>
export DIGITALOCEAN_API_URL=<test-api-address>   # leave unset for the public API
```

Check that they work. This creates a sandbox, runs one command and deletes it:

```python
from pydo import Sandbox

with Sandbox.create() as sbx:
    print(sbx.exec("echo it works").stdout)
```

If that prints `it works`, run the examples.

## Run the examples

Run each script from the repository root, for example `python examples/sandbox/01_hello.py`.

| Script | What it does |
| --- | --- |
| [`01_hello.py`](01_hello.py) | Creates a sandbox, runs `echo` and `uname -a`, prints the output, exit code and `ok`, deletes it |
| [`02_exec_options.py`](02_exec_options.py) | `cwd`, `env`, `timeout`, argv list vs shell string, a failing command, `check=True` and `CommandError` |
| [`03_stream_output.py`](03_stream_output.py) | Streams output with an `on_stdout` callback, then reads `exec.start` events |
| [`04_stdin.py`](04_stdin.py) | Writes to `cat` through a session, then pipes text to `wc -l` with `stdin=` |
| [`05_lifecycle.py`](05_lifecycle.py) | Create, list, get, pause, resume, connect by id, get_info, is_running, delete |
| [`06_files.py`](06_files.py) | Files API, with an exec and base64 fallback when the API does not answer |
| [`07_snapshots.py`](07_snapshots.py) | Creates a snapshot, waits for it, gets it, tries to list, deletes it |
| [`08_templates.py`](08_templates.py) | Lists templates; with `TEMPLATE_IMAGE` builds one, uses it, deletes it |
| [`09_errors.py`](09_errors.py) | Catches `NotFoundError`, `InvalidRequestError`, `AuthenticationError` and the base `SandboxError` |
| [`10_parallel.py`](10_parallel.py) | Runs three sandboxes at the same time with threads |
| [`11_cleanup.py`](11_cleanup.py) | Lists your sandboxes older than `MAX_AGE_HOURS`; deletes them with `DELETE=1` |
| [`12_commands.py`](12_commands.py) | Background commands: start, list, attach by pid, signal, wait (deprecated; prefer `29_background_exec.py`) |
| [`29_background_exec.py`](29_background_exec.py) | Background exec: `exec.start(background=True)`, list, get, attach, kill |
| [`13_pty.py`](13_pty.py) | An interactive terminal: write a command line, read output, resize |
| [`14_archive.py`](14_archive.py) | Uploads a tar into a directory and downloads a directory as a tar |
| [`15_network.py`](15_network.py) | No-internet sandbox vs default, and secrets through `env_vars` |
| [`16_client.py`](16_client.py) | `SandboxClient` with an explicit token and API address |
| [`17_shell.py`](17_shell.py) | An interactive shell on your terminal with `sbx.shell()` |
| [`18_restore.py`](18_restore.py) | `restore_from_snapshot_id`: start a new sandbox from a snapshot |
| [`19_egress.py`](19_egress.py) | `network={"allow_hosts": ...}`: a sandbox that reaches only the hosts you name |
| [`20_rollback.py`](20_rollback.py) | `sbx.rollback(snapshot_id)`: put a sandbox back to a snapshot, same id |
| [`21_fork.py`](21_fork.py) | `sbx.fork(count)`: start copies of a sandbox from its current state |
| [`22_mounts.py`](22_mounts.py) | `mounts=[...]`: a Spaces or S3 bucket mounted with FUSE (needs a bucket and keys) |
| [`23_workspace.py`](23_workspace.py) | `workspace_id=...`: a persistent workspace that keeps files across sandboxes |
| [`24_large_files.py`](24_large_files.py) | `files.upload` and `files.download`: a 40 MiB file in and out, streamed through Spaces |
| [`25_preview_url.py`](25_preview_url.py) | `ingress_ports` and `sandbox.expose(port)`: open a web server in the sandbox through its HTTPS preview URL |
| [`26_idempotency.py`](26_idempotency.py) | `idempotency_key`: a retried create or fork returns the first result; a different body with the same key fails with 422 |
| [`27_untrusted_code.py`](27_untrusted_code.py) | Runs untrusted or LLM-generated code with `allow_internet_access=False` and an `exec` timeout: a good script, a blocked network call and a runaway loop |
| [`28_parallel_evals_async.py`](28_parallel_evals_async.py) | `pydo.aio.sandbox` with an `asyncio.Semaphore`: several isolated sandboxes at once within a limit, each deleted by its own task |

Every script that creates something deletes it at the end, also when it fails or you press Ctrl-C.

## 1. Hello

```python
from pydo import Sandbox

with Sandbox.create() as sbx:  # template "coding-base", size "mars-2vcpu-4gb"
    result = sbx.exec("echo hello from the sandbox; uname -a")
    print(result.stdout, result.exit_code, result.ok)
```

`Sandbox.create()` returns once the sandbox is running. The `with` block deletes it on exit. `exec` runs a command and waits for it. Expect the sandbox id, your echo line, a `Linux ...` line, `exit code: 0` and `ok: True`.

Try this: pass `template=`, `size=` or `env_vars={"A": "1"}` to `create`.

## 2. Exec options

```python
r = sbx.exec("pwd && echo GREETING=$GREETING", cwd="/tmp", env={"GREETING": "hi"})
sbx.exec(["echo", "$HOME"])           # argv list: no shell, prints $HOME literally
sbx.exec("echo quick", timeout="30s")
failed = sbx.exec("exit 3")           # failed.ok is False, nothing is raised
try:
    sbx.exec("exit 4", check=True)
except CommandError as err:
    print(err.result.exit_code)
```

A string runs through `bash -lc`; a list runs as given. A non-zero exit is data, not an exception, unless you ask for `check=True`. `timeout` takes seconds or `"30s"`, `"10m"`, `"2h"`. Expect `/tmp` and `GREETING=hi`, `$HOME` unexpanded for the list form, `ok=False exit_code=3`, and the `CommandError` with exit code 4.

Try this: set `timeout=1` on `sleep 5` and see what happens.

## 3. Stream output

```python
sbx.exec("for i in 1 2 3; do echo tick $i; sleep 1; done",
         on_stdout=lambda text: print("got:", text.rstrip()))

with sbx.exec.start("echo out; echo err >&2; exit 2", keep_stdin_open=False) as session:
    for event in session:   # started, stdout, stderr, exit
        print(event.type, event.text, event.exit_code)
```

The callback runs as output arrives, so `tick 1` shows up before the command ends. A session gives you every event. With `keep_stdin_open=False` there is no `started` event; with stdin open (example 4) you get one with the exec id.

Try this: replace the loop with `apt list --installed | head` and watch it stream.

## 4. Stdin

```python
session = sbx.exec.start(["cat"])
session.write_stdin("first line\n")
session.write_stdin("second line\n")
session.close_stdin()          # cat sees end of file and exits
result = session.wait()

sbx.exec("wc -l", stdin="a\nb\nc\n")   # one-shot input
```

Use a session when you answer a running program step by step. Use `stdin=` when you have all the input up front. Expect both lines back from `cat`, then `3`.

Try this: start `python3 -i` instead of `cat` and send it a line of code.

## 5. Lifecycle

```python
sbx = Sandbox.create()
Sandbox.list()                 # iterate every page of your sandboxes
Sandbox.get(sbx.sandbox_id)    # fetch by id  (an AgentSandbox if it was created with an agent)
sbx.pause(); sbx.resume()
Sandbox.connect(sbx.sandbox_id)  # fetch, and resume if paused
sbx.get_info(); sbx.is_running()
sbx.kill()                     # delete; also Sandbox.kill(sandbox_id)
```

Paused sandboxes keep their state but do not run commands. Expect `SANDBOX_STATE_RUNNING`, then `SANDBOX_STATE_PAUSED` with `is_running: False`, then running again, and finally a `NotFoundError` that confirms the delete.

Try this: write a file with `exec`, pause and resume, and read it back.

## 6. Files

```python
sbx.files.make_dir("/workspace/demo")
sbx.files.upload("/workspace/demo/hello.txt", b"hello files\n")
sbx.files.download("/workspace/demo/hello.txt", io.BytesIO())   # or a path
sbx.files.list("/workspace/demo"); sbx.files.exists(path)
sbx.files.move(src, dst); sbx.files.remove(path)
```

Files calls work for paths under `/workspace` only. If the API does not answer (older test builds), the script catches `ConflictError` and `NotFoundError`, prints "the files API is not available on this template yet", then does the job through `exec` (base64 and `cat`). Otherwise expect each call to succeed and `files API works`. It exits 0 either way.

Try this: copy the exec and base64 fallback lines into your own code until the files API works.

## 7. Snapshots

```python
snap = sbx.create_snapshot(name="example-123", ttl="1h")
snap.wait_until_ready()
Snapshot.get(snap.snapshot_id)
Snapshot.list(sandbox_id=sbx.sandbox_id)   # NotFoundError on the test API
snap.delete()
```

`create_snapshot` returns at once in the `CREATING` state; `wait_until_ready` polls until `COMPLETE`. Names are 1 to 63 lowercase letters, digits and hyphens, so the script adds a timestamp. Expect `created`, `ready`, `get`, "snapshot list is not available yet", `deleted : True`.

Try this: change `ttl` to `"24h"`, and keep the snapshot id to start a sandbox from it later.

## 8. Templates

```python
for t in Template.list():
    print(t.template_id, t.name, t.status)

template = Template.create(name="example-123", source_oci_ref="registry/repo:tag")
template.wait_until_ready()
with Sandbox.create(template=template.name) as sbx:
    sbx.exec("echo built from my image")
template.delete()
```

`Template.list` shows only your custom templates; the built-in `coding-base` is not listed. Without `TEMPLATE_IMAGE` the script lists and exits 0. With it, the script builds, uses and deletes a template, which can take a few minutes.

With `TEMPLATE_IMAGE` the script also gets the template by id (`Template.get`), lists its builds (`template.builds()`), reads one (`template.build(build_id)`: status, error, image) and calls `template.update(source_oci_ref=...)`, which starts a second build you wait for. The API gives no build log text, only the status and an error when a build fails. This SDK has no `Image` helpers; a template is built from an OCI reference.

Try this: `TEMPLATE_IMAGE=<registry/repository:tag> python examples/sandbox/08_templates.py`

## 9. Errors

```python
try:
    Sandbox.get("00000000-0000-0000-0000-000000000000")
except NotFoundError as err:
    print(err.status, err.code, err.request_id, err.message)
except SandboxError as err:   # base class of all of them
    ...
```

Every failure is a `SandboxError` subclass chosen by HTTP status: `AuthenticationError` (401), `PermissionDeniedError` (403), `NotFoundError` (404), `ConflictError` (409), `InvalidRequestError` (400, 422), `RateLimitError` (429, see `retry_after`), `ServiceError` (5xx), `SandboxTimeoutError` (a wait ran out), `CommandError` (`check=True`). The script triggers 404 (unknown id), 422 (`size="no-such-size"`), 401 (a wrong `token=` passed to that one call, so your environment is untouched), and shows that the SDK checks some arguments itself: the snapshot name `"Bad Name"` raises `SandboxError` with status 0 before any request. `request_id` can be `None` on this API.

Try this: catch `CommandError` around `exec(..., check=True)` and print `err.result.stderr`.

## 10. Parallel

```python
def job(n):
    with Sandbox.create() as sbx:
        results[n] = sbx.exec(f"echo job {n}").stdout.strip()

threads = [threading.Thread(target=job, args=(n,)) for n in (1, 2, 3)]
for t in threads:
    t.start()
for t in threads:
    t.join()
```

Each thread owns its sandbox and its `with` block, so each is deleted when its job ends. Expect three lines and a total time near one sandbox. An async version is in `pydo.aio`.

Try this: raise the count to 10 and watch for `RateLimitError`.

## 11. Cleanup

```python
for sbx in Sandbox.list():
    if sbx.info.created_at < cutoff:
        sbx.kill()
```

The script lists sandboxes older than `MAX_AGE_HOURS` (default 1) and does nothing else unless you set `DELETE=1`. It sees every sandbox your token can see, so read the dry run before you delete.

Try this: `MAX_AGE_HOURS=24 python examples/sandbox/11_cleanup.py`

## 12. Commands

```python
server = sbx.commands.start("bash", args=["-lc", "while true; do echo tick; sleep 1; done"])
sbx.commands.list()                       # [CommandInfo(pid, cmd, cwd)]
handle = sbx.commands.connect(server.pid) # a handle by pid, no request
for event in handle.stream(): ...         # stdout events; leave the loop to disconnect
handle.kill("SIGTERM")                    # or "SIGKILL"
sbx.commands.start("bash", args=["-lc", "sleep 2; exit 3"]).wait()
```

`start` returns as soon as the command runs, and it keeps running. `stream` and `wait` read its output; `kill` sends a signal (`SIGTERM` or `SIGKILL`). Expect a pid, the command in the list, two `tick` lines, `still there: False` after the signal, then `done` with exit code 3.

Two backend limits shape the script: with a callback, `commands.run` attaches to the stream and output can only be read while a command runs, so a command that exits at once can fail with `NotFoundError` (the `sleep` keeps the short command alive; without callbacks `run` uses `wait=true` and has no such limit); and stdin on commands answers 404 (use `sbx.exec.start`, example 4).

Try this: start `python3 -m http.server 8000` and call `sbx.commands.list()`.

## 13. PTY

```python
session = sbx.exec.start(pty={"rows": 24, "cols": 80})   # no command: default shell
session.write_stdin("echo hello from a pty\n")
session.resize(40, 120)                                  # rows, cols
session.write_stdin("exit\n")
for event in session: ...
```

A PTY gives you a real terminal: the prompt, the echo of what you type and the control codes come back as output (the script strips the codes). Expect the exec id, the echoed command and `hello from a pty`, `24 80` from `stty size`, `40 120` after the resize, and exit code 0.

Try this: start `python3 -i` with `pty=True` as the command and talk to it.

## 14. Archive

```python
sbx.files.upload("/workspace/project", tar_bytes, is_archive=True)       # extract a tar into a directory
sbx.files.download("/workspace/project", buffer, as_archive=True)        # a directory as a tar
```

Build the tar with `tarfile` and `io.BytesIO`. Paths must be under `/workspace`. The tar can also be a path to a file on disk, which is streamed (example 24). `as_archive=True` takes a directory; for a single file leave it out. Expect three files listed, the Python file running, and the downloaded tar listing `project/...` names.

Try this: upload a tarball of your own project and run its tests with `exec`.

## 15. Network

```python
Sandbox.create(allow_internet_access=False)   # outbound requests fail, exec still works
Sandbox.create(env_vars={"API_KEY": "..."})   # a secret, readable only inside
```

`allow_internet_access=False` limits egress to the platform file-transfer host, so `curl` fails while `exec` works. Bare sandboxes accept only this on/off choice; host allow lists are in `19_egress.py`. `env_vars` values are secrets: the API never returns them, so `get_info()` does not show them. This SDK has no separate `egress` or `secrets` option. Expect `blocked`, `reachable`, then `API_KEY=s3cr3t-value` and `False`.

Try this: set `env_vars` on a sandbox and run `env | grep API_KEY` in it.

## 16. Client

```python
client = SandboxClient(token=os.environ["DIGITALOCEAN_ACCESS_TOKEN"],
                       api_url=os.environ.get("DIGITALOCEAN_API_URL"))
sbx = client.Sandbox.create()
client.Sandbox.get(sbx.sandbox_id); client.Sandbox.list(); client.Sandbox.kill(sbx.sandbox_id)
Sandbox.get(sbx.sandbox_id, token="other")   # a per-call token overrides the environment
```

The client holds the token and API address, so you can use several accounts, or read them from a secret store. It also has `Template` and `Snapshot`. Its methods take no `token=`; call the class (`Sandbox.get(..., token=...)`) to override for one call. Expect the sandbox created, fetched, listed, an `AuthenticationError` for the bad token, and `NotFoundError` after the delete.

Try this: create two clients with different tokens and list each one's sandboxes.

## 17. Shell

```python
code = sbx.shell()                       # the guest's default shell
code = sbx.shell(["bash", "-l"], cwd="/workspace", env={"A": "1"}, timeout=600)
```

Opens an interactive shell on your terminal, over a PTY. Run it from a real terminal: with a pipe it raises `SandboxError("shell requires a local TTY ...")`. The terminal is in raw mode, so Ctrl-C goes to the sandbox, and window resizes are forwarded. The call returns the remote exit code when the shell ends, and restores your terminal. It is sync only; there is no `pydo.aio` version. Expect a prompt; try `ls /workspace`, then `exit`, and the script prints `shell exited with code 0`.

## 18. Restore from a snapshot

```python
copy = Sandbox.create(restore_from_snapshot_id=snap.snapshot_id)
```

Starts a sandbox from a `COMPLETE` snapshot of your team: the memory and boot disk come back as they were. `size` must match the snapshot's source sandbox (pass it if the source did not use the default), and `env_vars` must be empty because the snapshot keeps its environment. The example writes a file, takes a snapshot, restores it and reads the file back. Expect `file     : from the first sandbox`. `Sandbox.create` in `pydo.aio` takes the same argument.

## 19. Egress allow lists

```python
sbx = Sandbox.create(network={"allow_hosts": ["api.github.com"], "allow_ips": ["203.0.113.10"]})
```

`network` limits where the sandbox can connect. A non-empty `allow_hosts` (domains such as `api.github.com` or `*.example.com`) or `allow_ips` (exact addresses) turns on a default-deny proxy; the platform file-transfer host stays reachable. `vpc_uuid` and `subnet_uuid` route egress through one of your VPCs. It is set at create time only and is not returned by `Sandbox.get`. It cannot be combined with `allow_internet_access=False`; the SDK raises `SandboxError` before sending. Expect `HTTP 200` for the allowed host and a failed `curl` (exit 56) for any other.

## 20. Roll back

```python
info = sbx.rollback(snap.snapshot_id)
```

Restores the sandbox to one of its own `COMPLETE` snapshots. It keeps its id and is running when the call returns; the boot disk and memory come from the snapshot and the environment variables are the current ones. Running commands end and in-flight file transfers are cancelled. The snapshot must be from this sandbox, and a sandbox with a workspace cannot be rolled back. The example runs eight steps: create a sandbox, snapshot it, edit one file, delete another and add a third, check those changes are there, roll back, check they are gone, then delete the snapshot and the sandbox. It stops with an error if a check fails. `pydo.aio` has `await sbx.rollback(...)`.

## 21. Fork

```python
forks = sbx.fork(2)  # 1 to 4, default 1
for f in forks:
    print(f.sandbox or f.error)
```

Starts `count` new sandboxes from the current state of a running or paused sandbox. Every fork starts from one snapshot (`snapshot_id` on each result) that you own: it counts against your snapshot quota until you delete it with `Snapshot.delete`, and deleting it does not affect the forks. A fork that cannot start has `error` set (a `ForkError` with `id` and `message`) while the others start, so check each one. Each started fork has its own connection, so it keeps working after the source is closed. A retry creates new forks. The source cannot have a workspace. The example forks twice, reads the same file in both and cleans up.

## 22. Mounts

```python
Sandbox.create(mounts=[
    {"path": "/workspace/readonly", "read_only": True, **bucket},
    {"path": "/workspace/readwrite", "read_only": False, **bucket},
])
```

Mounts a Spaces or S3 bucket with FUSE before create returns. Up to 8. The example mounts the same bucket twice, at `/workspace/readonly` (`read_only` true) and `/workspace/readwrite`, then: writing to the read-only mount fails, writing to the read-write mount works, `ls` shows the file, `rm` removes it, and the sandbox is deleted. The path is a plain absolute path below `/workspace`, the bucket is the name only, the endpoint is an `https://` URL and a prefix limits a mount to a folder. The keys are used for the mount only and are never returned. Your team must be enrolled for S3 mounts, and mounts cannot be combined with a snapshot restore. The example needs `SPACES_BUCKET`, `SPACES_ENDPOINT`, `SPACES_ACCESS_KEY` and `SPACES_SECRET_KEY` (and optionally `SPACES_PREFIX`), and exits with a note when they are not set. It writes one small file to your bucket and removes it.

## 23. Workspace

```python
workspace = Workspace.create(size_limit_gib=1)
sbx = Sandbox.create(workspace_id=workspace.workspace_id)
sbx.kill()
workspace.wait_until_available()
workspace.delete()
```

A workspace is a set of files with its own id (`size_limit_gib` from 1 to 100). It is mounted at `/workspace` in the sandbox you create with `workspace_id`, and it is kept when that sandbox is deleted. `Workspace.get`, `Workspace.list(state=...)` and `Workspace.delete` work like the snapshot calls; `SandboxClient` has `client.Workspace`. After the sandbox is gone the workspace is `RELEASING` for a moment, so call `wait_until_available()` before you reuse or delete it; deleting a workspace that is still attached raises `ConflictError`. `workspace_id` cannot be combined with `restore_from_snapshot_id` or `mounts`. The example creates a workspace, writes a file in one sandbox, deletes it, reads the file back in a second sandbox, then deletes the sandbox and the workspace. `pydo.aio` has the same names with `await`.

## 24. Large files

```python
sbx.files.upload("/workspace/big.bin", "big.bin", on_progress=show)
sbx.files.download("/workspace/big.bin", "copy.bin")
```

Moves a file of up to 50 GiB in or out of a sandbox. The file goes to and from DigitalOcean Spaces in parts, so it is streamed from and to disk and never held in memory, and the API token is never sent to Spaces. The source is a path, bytes or a seekable binary file; the destination is a path or a binary file. `concurrency` (default 4) sets how many parts are sent at once, `on_progress(done, total)` reports bytes, `is_archive=True` extracts a tar at the path and `as_archive=True` downloads a directory as a tar. A failed transfer is canceled, and the error's `transfer_id` names it for support. A download is renamed into place only when its SHA-256 matches. The example writes 40 MiB of random bytes (`SIZE_MIB` changes it), uploads it, checks its size inside the sandbox, downloads it and compares the hashes, then prints `round trip OK`. `pydo.aio` has the same names with `await`.

## 26. Idempotency key

```python
sb = Sandbox.create(idempotency_key="order-1234")
same = Sandbox.create(idempotency_key="order-1234")   # same sandbox, not a second one
forks = sb.fork(1, idempotency_key="fork-1234")
```

`Sandbox.create` (with `agent=` too) and `Workspace.create` send a new random key on every call, so a retry inside one call is already safe. Pass your own `idempotency_key` to make a retry safe across calls or processes. Within 24 hours the same key and arguments return the first result; the same key with different arguments raises `InvalidRequestError` (422, `idempotency_key_reused`). `fork` and `rollback` send no key unless you pass one, because a replayed fork returns the earlier forks instead of starting new ones. The example creates twice with one key, reuses the key with a different body, forks twice with one key and prints what it saw.

## 29. Background exec

```python
session = sbx.exec.start("bash -lc 'make test'", background=True)
exec_id = session.exec_id
session.close()  # process keeps running
print(sbx.exec.get(exec_id).state)
for event in sbx.exec.attach(exec_id).events():
    ...
sbx.exec.kill(exec_id)
```

Prefer this over `commands.start` (deprecated). `list` / `get` / `attach` / `kill` manage the exec after you disconnect. See [`29_background_exec.py`](29_background_exec.py).

## What works today / known issues

Works on the test API: create, get, list, connect, pause, resume, kill; `sbx.exec(...)` with all options; `sbx.exec.run` and `sbx.exec.start` sessions (stdin, events); `sbx.commands.list/start/connect/kill`; PTY sessions with `resize` (example 13); `sbx.shell()` (example 17); `files.upload` and `files.download` (including archives); snapshot create, wait, get, delete; template list, create, wait, delete.

Known issues, which the examples handle:

| Area | What happens | Workaround |
| --- | --- | --- |
| `sbx.files.*` | Work on the current test API, for paths under `/workspace` only; elsewhere they fail. Older builds answered 404 or 409 | Use `/workspace/...`; example 6 falls back to `exec` and base64 if the API does not answer |
| `Snapshot.list` | `NotFoundError` (404) | Keep the snapshot ids you create |
| `sbx.exec` timeout | The gateway answers 504 after about 10 seconds of silence | Use `exec.start(..., background=True)` for long jobs (example 29) |
| `sbx.files.download(..., as_archive=True)` | A single file fails | Leave out `as_archive` for a file (example 14) |
| `sbx.commands` stdin | 404 | Use `sbx.exec.start` for stdin (example 4) |
| `sbx.commands.run` with `on_stdout`/`on_stderr` | Fails for commands that exit at once (stream attach) | Omit the callbacks (one `wait=true` request), or use `sbx.exec` |

## Cost and cleanup

Sandboxes bill while they exist, including paused ones. All scripts delete what they create, also on errors and Ctrl-C, because the `with` blocks and `finally` clauses run. If a run is killed hard, a sandbox can stay behind: run `python examples/sandbox/11_cleanup.py` to see your old sandboxes and `DELETE=1` to remove them.

## Environment variables

| Variable | Used by | Meaning |
| --- | --- | --- |
| `DIGITALOCEAN_ACCESS_TOKEN` | all | Your API token, `<your-token>` |
| `DIGITALOCEAN_API_URL` | all | API address, `<test-api-address>`; defaults to `https://api.digitalocean.com` |
| `TEMPLATE_IMAGE` | 08 | Container image (`registry/repository:tag`) to build a template from |
| `MAX_AGE_HOURS` | 11 | Age limit in hours (default 1) |
| `DELETE` | 11 | `1` deletes the sandboxes found; otherwise a dry run |

The scripts always delete what they create; there is no `KEEP` switch.
