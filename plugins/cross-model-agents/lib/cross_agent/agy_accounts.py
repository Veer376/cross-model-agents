"""Antigravity accounts for cross-agent: its own Google sign-ins, apart from yours.

    cross-agent accounts --agy                 every account: email, usage left, when checked
    cross-agent accounts --agy check           check usage on every account now (~10 s)
    cross-agent accounts --agy login [N]       sign in one more account (or account N again) on agy's own screen
    cross-agent accounts --agy add             the same, with this command relaying the sign-in code
    cross-agent accounts --agy remove N        sign account N out of cross-agent and set its folder aside

agy keeps one login per user, in the Keychain, and the Antigravity app and plain
`agy` share it: signing out there signs out everything that uses it. So
cross-agent never uses that login. With AGY_CLI_FORCE_FILE_TOKEN_STORAGE set
agy keeps the login in a file under $HOME/.gemini instead, and every account
here runs agy with its own HOME and login file, which signing out of the app doesn't delete:

    account N   ~/.cross-model-agents/agy/N/    HOME for agy on this account
                 ├─ .gemini/
                 │   ├─ config → ~/.gemini/config     shared: settings, skills, plugins, hooks
                 │   └─ antigravity-cli/               its own: login, logs, caches
                 │       ├─ conversations → ~/.gemini/antigravity-cli/conversations   shared, so any
                 │       └─ brain         → ~/.gemini/antigravity-cli/brain           account continues any thread
                 └─ every other entry → ~/<entry>      the agent's commands keep git, ssh, npm…

Usage is cached in ~/.cross-model-agents/agy/usage.json, written by `check`:

    {"2": {"email": "b@example.com", "checkedAt": 1765000000, "error": null,
           "windows": [{"name": "5 hours", "left": 100, "resets": "2026-12-06T04:54:17Z"},
                       {"name": "week", "left": 100, "resets": "2026-12-12T18:54:17Z"}]}}

A new job goes to the signed-in account with the most room in its tighter
window, skipping accounts Google has disabled ("disabled": the reason, kept
until a job succeeds on that account again, since `agy usage` still answers
for a disabled account). Conversations are shared, so a thread continues on
whichever account has room, like a Codex thread. agy prints no email outside its sign-in screen,
so the email comes from the "applyAuthResult: email=…" line agy logs at start.
"""

from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
from pathlib import Path
from typing import Callable

from contract import RUNS, STATE, agy_bin, lease_alive, self_command

REAL_HOME = Path.home()
POOL = STATE / "agy"
REMOVED = POOL / "removed"
CACHE = POOL / "usage.json"
AGY = agy_bin() or "agy"
TOKEN = ".gemini/antigravity-cli/antigravity-oauth-token"
OWN = {".gemini", STATE.name}  # never linked: the account's own agy data, and this package's state
SHARED = ("conversations", "brain")  # under .gemini/antigravity-cli: one thread store for every account
AGY_DATA = REAL_HOME / ".gemini/antigravity-cli"
STALE = 15 * 60  # seconds before a job's account choice asks for a fresh check
SIGN_IN_WAIT = 7 * 60
EMAIL = re.compile(rb"applyAuthResult: email=([^,\s]+)")
SCREEN_NOISE = re.compile(rb"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\s")  # terminal styling, cursor moves, spaces


# Homes ------------------------------------------------------------------------
def home(number: int) -> Path:
    return POOL / str(number)


def prepare_home(number: int) -> Path:
    """Creates or refreshes account N's home: links to every entry of the real home
    (new ones added, vanished ones dropped) and the shared agy config."""
    target = home(number)
    (target / ".gemini").mkdir(parents=True, exist_ok=True)
    for entry in REAL_HOME.iterdir():
        link = target / entry.name
        if entry.name not in OWN and not link.exists() and not link.is_symlink():
            link.symlink_to(entry)
    for link in target.iterdir():
        if link.is_symlink() and not link.exists():
            link.unlink()
    config = target / ".gemini/config"
    (REAL_HOME / ".gemini/config").mkdir(parents=True, exist_ok=True)  # agy may never have run here
    if not config.exists() and not config.is_symlink():
        config.symlink_to(REAL_HOME / ".gemini/config")
    for name in SHARED:
        share(target / ".gemini/antigravity-cli" / name, AGY_DATA / name)
    return target


def share(local: Path, shared: Path) -> None:
    """Points an account's folder at the shared one, moving anything it already holds there."""
    if local.is_symlink():
        return
    shared.mkdir(parents=True, exist_ok=True)
    if local.is_dir():
        for item in local.iterdir():
            if not (shared / item.name).exists():
                item.rename(shared / item.name)
        shutil.rmtree(local)  # only what was already in the shared store is left
    local.parent.mkdir(parents=True, exist_ok=True)
    local.symlink_to(shared)


def discard_home(target: Path) -> None:
    """Deletes an extra account's home without ever following a link into the real home."""
    if target.parent != POOL or not target.name.isdigit():
        raise ValueError(f"not an account home: {target}")
    data = target / ".gemini/antigravity-cli"
    for path in (*target.iterdir(), target / ".gemini/config", *(data / name for name in SHARED)):
        if path.is_symlink():
            path.unlink()
    shutil.rmtree(target)


def environment(number: int) -> dict[str, str]:
    """The environment agy runs with on account N: its own HOME and login file, never the Keychain login."""
    return dict(os.environ, HOME=str(prepare_home(number)), AGY_CLI_FORCE_FILE_TOKEN_STORAGE="1")


def signed_in() -> list[int]:
    """Every account with a login file in its own folder."""
    if not Path(AGY).exists():
        return []
    return sorted(int(path.name) for path in POOL.glob("[0-9]*") if path.name.isdigit() and (path / TOKEN).exists())


# Usage ------------------------------------------------------------------------
def load() -> dict[str, dict]:
    try:
        cache = json.loads(CACHE.read_text())
    except (OSError, ValueError):
        return {}
    return cache if isinstance(cache, dict) else {}


def save(entries: dict[str, dict]) -> None:
    """Merges fresh entries into the cache, field by field, and drops accounts that are no longer
    signed in. A usage check leaves out "disabled", so one that started before a job marked the
    account disabled can't undo the mark."""
    current = {str(number) for number in signed_in()}
    old = load()
    cache = {key: {**old.get(key, {}), **entries.get(key, {})} for key in {*old, *entries} if key in current}
    POOL.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=POOL, prefix=".usage.", suffix=".json")
    with os.fdopen(handle, "w") as out:
        json.dump(cache, out, indent=2, sort_keys=True)
    os.replace(temporary, CACHE)


def logged_email(number: int, since: float) -> str | None:
    """The email agy logged when it started on this account at or after `since`."""
    logs = sorted((home(number) / ".gemini/antigravity-cli/log").glob("cli-*.log"),
                  key=lambda path: path.stat().st_mtime, reverse=True)
    for path in logs[:5]:
        if path.stat().st_mtime < since - 2:
            break
        with open(path, "rb") as handle:
            match = EMAIL.search(handle.read(512 * 1024))
        if match:
            return match.group(1).decode(errors="replace")
    return None


def check(number: int) -> dict:
    """One `agy usage` on account N: windows left, email, or the reason it failed."""
    started = time.time()
    previous = load().get(str(number)) or {}
    entry = {"checkedAt": int(started), "windows": [], "error": None, "email": previous.get("email")}
    try:
        done = subprocess.run([AGY, "usage"], env=environment(number), cwd=str(home(number)),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {**entry, "error": str(error)}
    for line in done.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 4 and parts[2].rstrip("%").isdigit():
            name = "5 hours" if "hour" in parts[1].lower() else "week" if "week" in parts[1].lower() else parts[1]
            entry["windows"].append({"name": name, "left": int(parts[2].rstrip("%")), "resets": parts[3]})
    if not entry["windows"]:
        entry["error"] = (done.stderr.strip().splitlines() or ["agy usage returned nothing readable"])[-1].removeprefix("Error: ")
    entry["email"] = logged_email(number, started) or entry["email"]
    return entry


def check_all(numbers: list[int] | None = None) -> dict[str, dict]:
    """Checks accounts in parallel (one agy usage takes ~10 s) and saves the results.
    One check at a time across processes; a second caller waits for it and reads the cache."""
    POOL.mkdir(parents=True, exist_ok=True)
    with open(POOL / ".check.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        results: dict[str, dict] = {}
        threads = [threading.Thread(target=lambda n=n: results.__setitem__(str(n), check(n)))
                   for n in (numbers or signed_in())]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        save(results)
    return load()


def check_in_background() -> None:
    subprocess.Popen(self_command("accounts", "--agy", "check"), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def room(entry: dict) -> int:
    """Usage left in the tighter window; an unchecked account counts as half full."""
    lefts = [window["left"] for window in entry.get("windows") or []]
    return min(lefts) if lefts else 50


def pick(exclude: set[int] = frozenset()) -> int | None:
    """The account a new job starts on, from cached usage; a stale cache is refreshed in the
    background so the next job chooses on fresh numbers without waiting for this one."""
    cache = load()
    candidates = [number for number in signed_in()
                  if number not in exclude and not (cache.get(str(number)) or {}).get("disabled")]
    if not candidates:
        return None
    if any(time.time() - (cache.get(str(number)) or {}).get("checkedAt", 0) > STALE for number in candidates):
        check_in_background()
    return max(candidates, key=lambda number: (room(cache.get(str(number)) or {}), -number))


def set_disabled(number: int, reason: str | None) -> None:
    """Google refused this account (reason), or it worked again (None)."""
    entry = load().get(str(number)) or {}
    if entry.get("disabled") != reason:
        save({str(number): {**entry, "disabled": reason}})


def label(number: int) -> str:
    email = (load().get(str(number)) or {}).get("email")
    return f"{email} (Antigravity)" if email else f"Antigravity account {number}"


# Adding and removing ----------------------------------------------------------------
def next_number() -> int:
    """The lowest number with no folder."""
    taken = {int(path.name) for path in POOL.glob("[0-9]*") if path.name.isdigit()}
    return next(number for number in range(1, len(taken) + 2) if number not in taken)


def add(code: Callable[[], str | None], asked: Callable[[], None],
        timeout: int = SIGN_IN_WAIT) -> tuple[bool, str]:
    """Signs one more Google account in: runs agy's sign-in screen on a pseudo-terminal,
    picks "Google OAuth", and waits for the login file while the user signs in to the
    browser page agy opens. That page ends with a code for agy: when agy asks for it,
    `asked()` tells the user, and whatever `code()` returns (None: nothing yet) is typed
    into agy. A failed or duplicate sign-in leaves nothing behind.

        agy screen                                   this function
        "Select login method"                   ──►  Enter (Google OAuth is first)
        "Your browser should open…" or
        "…paste the authorization code below"   ──►  asked(); later code() + Enter
        "Invalid authorization code…"           ──►  asked() again
        login file appears                      ──►  stop agy, check usage and email"""
    POOL.mkdir(parents=True, exist_ok=True)
    gate = open(POOL / ".add.lock", "w")  # one sign-in at a time: each takes the next free number
    try:
        fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        gate.close()
        return False, "Another Antigravity sign-in is already open; finish that one first"
    try:
        return signed_in_account(code, asked, timeout)
    finally:
        gate.close()


def signed_in_account(code: Callable[[], str | None], asked: Callable[[], None], timeout: int) -> tuple[bool, str]:
    """add() once it holds the sign-in lock."""
    number = next_number()
    save({})  # forget whatever an earlier account with this number left in the cache
    target = prepare_home(number)
    started = time.time()
    pid, terminal = pty.fork()
    if pid == 0:
        # agy fits its screen to the terminal: at the 24-line default the code prompt falls off the bottom
        fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 60, 200, 0, 0))
        os.chdir(target)
        os.execve(AGY, [AGY], environment(number))
    screen, chose, waiting = b"", False, False
    try:
        while time.time() - started < timeout and not (target / TOKEN).exists():
            ready, _, _ = select.select([terminal], [], [], 0.3)
            if ready:
                try:
                    chunk = os.read(terminal, 4096)
                except OSError:
                    break  # agy exited
                screen = (screen + chunk)[-8192:]
                text = SCREEN_NOISE.sub(b"", screen).lower()  # words, without styling or spacing
                if not chose and b"loginmethod" in text:
                    os.write(terminal, b"\r")  # the first choice is Google OAuth
                    chose = True
                if (not waiting and (b"authorizationcode" in text or b"browsershouldopen" in text)) \
                        or b"invalidauthorizationcode" in text or b"statemismatch" in text:
                    waiting, screen = True, b""  # a fresh screen, so the same message asks only once
                    asked()
            pasted = code() if waiting else None
            if pasted:
                os.write(terminal, pasted.strip().encode() + b"\r")
        if (target / TOKEN).exists():
            time.sleep(2)  # let agy finish writing the login and log the email
    finally:
        os.close(terminal)  # first: agy can't finish exiting while its output sits unread on the terminal
        for signum in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.kill(pid, signum)
            except ProcessLookupError:
                break
            time.sleep(0.5)
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
        if not (target / TOKEN).exists():
            discard_home(target)  # also when interrupted
    if not (target / TOKEN).exists():
        return False, "The sign-in didn't finish" + ("" if chose else " (agy didn't show its sign-in screen)")
    return signed_in_now(number, new=True)


def signed_in_now(number: int, new: bool) -> tuple[bool, str]:
    """After a sign-in: checks the account, and drops a new one whose Google account is already here."""
    entry = check(number)
    duplicate = next((n for n, other in load().items()
                      if n != str(number) and other.get("email") and other.get("email") == entry["email"]), None)
    if new and duplicate:
        discard_home(home(number))
        return False, f"{entry['email']} is already account {duplicate}; nothing was added"
    save({str(number): entry})
    return True, f"Account {number} {'added' if new else 'signed in'}: {entry['email'] or 'signed in'}"


def running_on(number: int) -> int:
    """Running jobs on this account, from the job leases (slot "agy-N")."""
    count = 0
    for path in RUNS.glob("*.json") if RUNS.exists() else []:
        try:
            lease = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        count += lease.get("slot") == f"agy-{number}" and lease_alive(lease)
    return count


def remove(number: int) -> tuple[bool, str]:
    """Deletes account N's login file and moves its folder (logs, caches) aside. Only cross-agent's
    copy of the login goes: the Antigravity app and plain agy stay signed in."""
    target = home(number)
    if target.is_symlink() or POOL.is_symlink() or target.resolve().parent != POOL.resolve() \
            or not (target / TOKEN).is_file() or (target / TOKEN).is_symlink():
        return False, f"There is no Antigravity account {number}"
    if running_on(number):
        return False, f"Jobs are running on Antigravity account {number}; stop them first"
    name = label(number)
    (target / TOKEN).unlink()
    REMOVED.mkdir(parents=True, exist_ok=True)
    target.rename(REMOVED / f"{number}-{int(time.time())}")
    save({})
    return True, f"Removed {name}"


# Command line -------------------------------------------------------------------
def when(stamp: str) -> str:
    return stamp.replace("T", " ").removesuffix("Z") + " UTC" if stamp else "?"


def show() -> int:
    cache = load()
    if not signed_in():
        print("  No Antigravity account is signed in for cross-agent. Add one: cross-agent accounts --agy login")
    for number in signed_in():
        entry = cache.get(str(number)) or {}
        windows = ", ".join(f"{window['name']} {window['left']}% left (resets {when(window.get('resets'))})"
                            for window in entry.get("windows") or [])
        state = f"disabled by Google ({entry['disabled']})" if entry.get("disabled") else \
            windows or entry.get("error") or "not checked yet"
        checked = f", checked {int((time.time() - entry['checkedAt']) / 60)} min ago" if entry.get("checkedAt") else ""
        print(f"  {number}  {entry.get('email') or '(email not known yet)'}: {state}{checked}")
    return 0


def login(number: int | None) -> int:
    """Runs agy's own sign-in screen in this terminal on account N (a new account when N is None)."""
    POOL.mkdir(parents=True, exist_ok=True)
    with open(POOL / ".add.lock", "w") as gate:
        try:
            fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("cross-agent: another Antigravity sign-in is already open; finish that one first", file=sys.stderr)
            return 1
        number = number or next_number()
        new = not (home(number) / TOKEN).exists()
        if new:
            save({})  # forget whatever an earlier account with this number left in the cache
        env = environment(number)
        print(f"Signing in Antigravity account {number}. Pick Google OAuth, sign in with the Google account "
              "to use, paste the code the browser shows, then quit agy with /exit.", flush=True)
        try:
            subprocess.run([AGY], env=env, cwd=env["HOME"])
        finally:
            if new and not (home(number) / TOKEN).exists():
                discard_home(home(number))  # also when interrupted
        if not (home(number) / TOKEN).exists():
            print("cross-agent: the sign-in didn't finish; nothing was added", file=sys.stderr)
            return 1
        ok, message = signed_in_now(number, new)
    print(message if ok else f"cross-agent: {message}", file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    if not argv:
        return show()
    if argv == ["check"]:
        check_all()
        return show()
    if argv == ["add"]:
        print("cross-agent: a browser page opens: sign in with the Google account to add (waits up to 7 minutes)",
              file=sys.stderr, flush=True)

        def asked() -> None:
            print("cross-agent: copy the code the browser page shows, paste it here and press Enter:",
                  file=sys.stderr, flush=True)

        def typed() -> str | None:
            if not select.select([sys.stdin], [], [], 0)[0]:
                return None
            return sys.stdin.readline().strip() or None

        ok, message = add(typed, asked)
        print(message if ok else f"cross-agent: {message}", file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if argv == ["login"]:
        return login(None)
    if len(argv) == 2 and argv[0] in ("remove", "login") and argv[1].isdigit() and int(argv[1]) >= 1:
        if argv[0] == "login":
            return login(int(argv[1]))
        ok, message = remove(int(argv[1]))
        print(message if ok else f"cross-agent: {message}", file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    print("Usage: cross-agent accounts --agy [check | login [N] | add | remove N]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
