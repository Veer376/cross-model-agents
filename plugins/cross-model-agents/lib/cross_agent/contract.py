"""What every provider shares: where state lives, how to find the tools, exit codes,
the blocked-steps rule, job leases and the thread record.

    ~/.cross-model-agents/               state ($CROSS_AGENT_HOME to move it)
      runs/<pid>.json                    one per running job (read by `cross-agent jobs` / `stop`)
        {"pid": 4242, "slot": "agy", "account": "Antigravity", "threadId": "…",
         "cwd": "/abs/project", "sandbox": "approve for me", "startedAt": 1796485414}
      threads/<id>.json                  one per thread a non-Codex provider owns
        {"provider": "agy", "cwd": "/abs/project", "model": "…", "effort": "high"}

Codex threads need no record: Codex keeps their folder, model and effort itself.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ALL_LIMITED = 75
BUSY = 4
NEEDS_PERMISSION = 3

STATE = Path(os.environ.get("CROSS_AGENT_HOME") or Path.home() / ".cross-model-agents")
RUNS = STATE / "runs"
THREADS = STATE / "threads"
PYTHON = sys.executable or "python3"
VERSION = "1.0.0"
HERE = Path(__file__).resolve().parent
LAUNCHER = HERE.parent.parent / "bin" / "cross-agent"


def self_command(*args: str) -> list[str]:
    """This package's own command line, for background work it starts itself."""
    return [PYTHON, str(LAUNCHER), *args]
# Where installers put codex and agy when the caller's PATH misses them (an app's PATH is short).
TOOL_DIRS = [Path.home() / ".npm-global/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"),
             Path.home() / ".local/bin", Path.home() / ".bun/bin", Path.home() / ".volta/bin"]


def find_tool(name: str, override: str) -> str | None:
    """$override, else `name` on PATH, else in a usual install folder."""
    if os.environ.get(override):
        return os.environ[override]
    found = shutil.which(name)
    if found:
        return found
    return next((str(folder / name) for folder in TOOL_DIRS if (folder / name).is_file()), None)


def codex_bin() -> str | None:
    return find_tool("codex", "CROSS_AGENT_CODEX")


def agy_bin() -> str | None:
    return find_tool("agy", "CROSS_AGENT_AGY")


def tool_environment() -> dict[str, str]:
    """This environment with the tool folders on PATH: codex is a Node script and needs `node`."""
    extra = [str(folder) for folder in TOOL_DIRS if folder.is_dir()]
    for tool in (codex_bin(), shutil.which("node")):
        if tool:
            extra.insert(0, str(Path(tool).resolve().parent))
    path = os.environ.get("PATH") or "/usr/bin:/bin:/usr/sbin:/sbin"
    return dict(os.environ, PATH=":".join(dict.fromkeys([*path.split(":"), *extra])))

BLOCKED_STEPS = (
    "If a step the task needs stays blocked, because the sandbox blocks it and approval is not "
    "available or was rejected, do not work around it in a way that changes what was asked, such as "
    "another location, a copied file or a weaker check. Finish everything else. Then end your final "
    "message with a section that starts with the line `Needs permission:` and lists each blocked step "
    "as `- <what it would do, in plain words>: <why the task needs it>`. Leave the section out when "
    "nothing was blocked."
)
# Sent when a thread moves to another account after a usage limit, on either provider.
CONTINUE_PROMPT = (
    "The previous attempt stopped because the account reached its usage limit. "
    "Check what was already done before repeating any step that changes files or state, "
    "then continue the original request."
)
NEEDS_PERMISSION_LINE = re.compile(r"^\W*needs permission:\W*$", re.I | re.M)
THREAD_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def say(message: str) -> None:
    sys.stderr.write(f"cross-agent: {message}\n")
    sys.stderr.flush()


def started_at(pid: int) -> str | None:
    """When a process started, as `ps` prints it; tells a live job from a reused pid."""
    try:
        done = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() or None


def lease_alive(lease: dict) -> bool:
    """The lease's process still runs and is the same process that wrote it."""
    try:
        pid = int(lease["pid"])
        os.kill(pid, 0)
    except PermissionError:
        pass
    except (OSError, ValueError, KeyError, TypeError):
        return False
    written = lease.get("procStart")
    return not written or started_at(pid) in (None, written)


def running_job(thread_id: str) -> int | None:
    """The pid of a live job already running this thread."""
    for path in RUNS.glob("*.json") if RUNS.exists() else []:
        try:
            lease = json.loads(path.read_text())
            pid = int(lease["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if lease.get("threadId") == thread_id and pid != os.getpid() and lease_alive(lease):
            return pid
    return None


HELD: dict[str, object] = {}  # thread locks this process holds until it exits


def claim_thread(thread_id: str) -> bool:
    """Makes this process the only job on the thread, across processes; False when another holds it.
    The lock lives as long as this process, so a crash releases it."""
    if thread_id in HELD:
        return True
    folder = STATE / "locks"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle = open(folder / f"{thread_id}.lock", "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return False
    HELD[thread_id] = handle
    return True


OWN_START: dict[str, str | None] = {}


def write_lease(**fields) -> Path:
    """One file per running job; `cross-agent jobs`, `stop`, the page and the pool read it."""
    RUNS.mkdir(parents=True, exist_ok=True, mode=0o700)
    lease = RUNS / f"{os.getpid()}.json"
    temporary = RUNS / f"{os.getpid()}.tmp"
    if "procStart" not in OWN_START:
        OWN_START["procStart"] = started_at(os.getpid())
    temporary.write_text(json.dumps({"pid": os.getpid(), "procStart": OWN_START["procStart"], **fields}))
    os.replace(temporary, lease)
    return lease


def remember_thread(thread_id: str, **fields) -> None:
    THREADS.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = THREADS / f"{thread_id}.tmp"
    temporary.write_text(json.dumps(fields))
    os.replace(temporary, THREADS / f"{thread_id}.json")


def thread_record(thread_id: str) -> dict:
    """The record of a thread a non-Codex provider owns; {} for Codex threads."""
    if not THREAD_ID.match(thread_id):
        return {}
    try:
        return json.loads((THREADS / f"{thread_id}.json").read_text())
    except (OSError, ValueError):
        return {}
