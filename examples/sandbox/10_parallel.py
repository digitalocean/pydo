"""Run three sandboxes at the same time.

    python examples/sandbox/10_parallel.py

You should see three lines, one per sandbox, each with its own id and output,
then a total time close to the time of one sandbox. All three are deleted.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import threading
import time

from pydo import Sandbox

results = {}  # job number -> (sandbox id, output); each thread fills its own key


# 1. This is the work of one thread: own sandbox, own `with` block, so it is
#    deleted when the job ends, even on an error.
def job(n):
    with Sandbox.create() as sbx:
        out = sbx.exec(f"echo job {n} on $(hostname)").stdout.strip()
        results[n] = (sbx.sandbox_id, out)


# 2. Start three threads and wait for all of them.
start = time.monotonic()
threads = [threading.Thread(target=job, args=(n,)) for n in (1, 2, 3)]
for t in threads:
    t.start()
for t in threads:
    t.join()

# 3. Print one line per job.
for n in (1, 2, 3):
    if n not in results:
        raise SystemExit(f"job {n} failed")
    print(results[n][0], "->", results[n][1])
print(f"done in {time.monotonic() - start:.1f}s, all sandboxes deleted")
