"""Running pooled Codex jobs: list them, or stop one by its thread id.

    cross-agent jobs [--json]          running cross-agent jobs: thread, account, folder, access, age
    cross-agent stop <thread-id|pid>   ends that job like Ctrl-C; the thread is kept for `cross-agent continue`

Each running job keeps ~/.cross-model-agents/runs/<pid>.json while it runs:
    {"pid": 4242, "slot": "3", "account": "a@example.com (Personal)", "threadId": "…",
     "cwd": "/abs/project", "sandbox": "read-only", "startedAt": 1796485414}
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path

from contract import RUNS, lease_alive  # noqa: E402


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def jobs() -> list[dict]:
    found = []
    for path in sorted(RUNS.glob("*.json")):
        try:
            lease = json.loads(path.read_text())
            lease["pid"] = int(lease["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if lease_alive(lease):
            found.append(lease)
        else:
            path.unlink(missing_ok=True)  # its process is gone (or the pid now belongs to another one)
    return found


def list_jobs(as_json: bool) -> int:
    running = jobs()
    if as_json:
        print(json.dumps({"jobs": running}, sort_keys=True))
        return 0
    if not running:
        print("No cross-agent jobs are running.")
        return 0
    now = int(time.time())
    for job in running:
        minutes = (now - int(job.get("startedAt") or now)) // 60
        print(f"{job.get('threadId') or '(starting)'}  {job.get('account') or job.get('slot')}  "
              f"{job.get('cwd', '?')}  {job.get('sandbox', '?')}  {minutes}m  pid {job['pid']}")
    return 0


def stop(target: str) -> int:
    matches = [job for job in jobs()
               if job.get("threadId") == target or str(job["pid"]) == target
               or (len(target) >= 8 and str(job.get("threadId") or "").startswith(target))]
    if not matches:
        print(f"cross-agent: no running job for {target}", file=sys.stderr)
        return 1
    if len(matches) > 1:
        print(f"cross-agent: {target} matches several jobs; give the full thread id", file=sys.stderr)
        return 1
    job = matches[0]
    pid = job["pid"]
    # SIGINT is Ctrl-C: the runner forwards it, Codex ends the turn and keeps the thread.
    for signum, grace in ((signal.SIGINT, 20), (signal.SIGTERM, 10)):
        try:
            os.kill(pid, signum)
        except OSError:
            break
        deadline = time.monotonic() + grace
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(0.2)
        if not alive(pid):
            break
    if alive(pid):
        print(f"cross-agent: job {pid} did not stop", file=sys.stderr)
        return 1
    thread = job.get("threadId")
    print(f"cross-agent: stopped thread {thread or '(not started)'}"
          + (f"; continue it with `cross-agent continue {thread} \"<prompt>\"`" if thread else ""))
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["jobs"]:
        return list_jobs("--json" in argv[1:])
    if argv[:1] == ["stop"] and len(argv) == 2:
        return stop(argv[1])
    print("Usage: cross-agent jobs [--json] | cross-agent stop <thread-id|pid>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
