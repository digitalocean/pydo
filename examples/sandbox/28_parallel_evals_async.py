"""Run several isolated sandboxes at the same time with `asyncio`, within a limit.

    python examples/sandbox/28_parallel_evals_async.py

You should see one line per task, in task order, each with the output of its own sandbox,
then the total time. Every sandbox is deleted by its own task, also when a task fails.

`pydo.aio.sandbox` has the same names as `pydo.sandbox`; every call that makes a request is
awaited. An `asyncio.Semaphore` caps how many sandboxes exist at once, so the run stays
inside your account's concurrent-sandbox quota: change LIMIT to see the effect. `asyncio.gather`
returns the results in the order of the tasks.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import asyncio
import time

from pydo.aio.sandbox import Sandbox

LIMIT = 3  # at most this many sandboxes at once


async def run_task(sem: asyncio.Semaphore, task_id: int, script: str) -> tuple:
    # 1. Wait for a free slot, then use a sandbox that this task deletes when it ends.
    async with sem:
        async with await Sandbox.create(allow_internet_access=False) as sbx:
            await sbx.files.upload("/workspace/solve.py", script.encode())
            r = await sbx.exec("python3 /workspace/solve.py", timeout=120)
            return task_id, r.exit_code, r.stdout.strip()


async def main() -> None:
    sem = asyncio.Semaphore(LIMIT)
    tasks = [(i, f"print('task {i} passed')") for i in range(5)]
    start = time.monotonic()
    # 2. Start every task. The semaphore lets only LIMIT of them hold a sandbox.
    results = await asyncio.gather(*(run_task(sem, i, code) for i, code in tasks))
    for task_id, exit_code, out in results:
        print(f"task {task_id}: exit {exit_code}  {out}")
    print(f"done in {time.monotonic() - start:.1f}s, all sandboxes deleted")


asyncio.run(main())
