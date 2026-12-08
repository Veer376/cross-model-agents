"""Codex account pool: the login Codex already has, plus extra ChatGPT accounts.

    account 1   ~/.codex (or $CODEX_HOME)        the login plain `codex` uses; never changed here
    account N   <state>/codex/homes/N/           CODEX_HOME for jobs on that account
                  auth.json                      its own login (0600); Codex renews it in place
                  every other entry → ~/.codex/<entry>    shared config, skills, sessions…

Codex databases are shared through CODEX_SQLITE_HOME (default ~/.codex), so every account
reads and writes one thread store and any account can continue any thread.
Each login has exactly one working copy, so Codex token renewal never forks a
refresh-token chain: logins are never copied between homes.

    <state>/codex/usage.json   last usage per account, written by probes
        {"2": {"ok": true, "allowed": true, "email": "b@example.com", "plan": "plus", "workspace": null,
               "primary": {"used": 40, "minutes": 300, "resets": 1796684959},
               "secondary": {"used": 90, "minutes": 10080, "resets": 1796895919}, "at": 1796673046}}

A login is one person in one ChatGPT workspace, so accounts are told apart by
both: "<workspace id>:<user id>". One email can be signed in to Personal and to
a team workspace as two accounts.

    pick()      the account with the most usage left (probing stale ones first)
    status()    every account with its cached usage and running jobs; never probes
    check_all() probe every account now
    add()       sign one more account in through `codex login` in a fresh home
    remove()    sign an extra account out here (deletes its login file)
"""

from __future__ import annotations

import base64
import fcntl
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

from contract import PYTHON, RUNS, STATE, codex_bin, lease_alive, tool_environment, write_lease

ROOT = STATE / "codex"
HOMES = ROOT / "homes"
CACHE = ROOT / "usage.json"
LOCK = ROOT / ".lock"
PROBE = Path(__file__).with_name("usage_probe.py")
SIGN_IN_WAIT = 7 * 60
STALE = 300  # seconds a cached usage answer counts as fresh for pick()
# Extra accounts keep their login in their own auth.json, even when the user's Codex config
# keeps logins in the system keyring (that would mix every extra account into one entry).
FILE_LOGIN = ["-c", 'cli_auth_credentials_store="file"']
SHARED_DIRS = ("sessions", "archived_sessions")  # thread files: always one store, in the main home

# Entries of ~/.codex that belong to one login or one process and are never shared.
UNSHARED = {"auth.json", "auth.json.lock", "auth.lock", "cache", "tmp", ".tmp", "app-server-control", "codex-agent-controller",
            "app-server-daemon", "ipc", "process_manager", ".DS_Store"}


def main_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def sqlite_home() -> Path:
    """Where Codex keeps its databases: $CODEX_SQLITE_HOME, else the main home."""
    return Path(os.environ.get("CODEX_SQLITE_HOME") or main_home())


def unshared(name: str) -> bool:
    return name in UNSHARED or name.startswith("models_cache") or name.endswith((".sqlite", ".sqlite-shm", ".sqlite-wal"))


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path


@contextmanager
def locked(wait: float = 60) -> Iterator[None]:
    """One pool change at a time across processes; jobs overlap, so wait instead of failing."""
    private_dir(ROOT)
    with open(LOCK, "w") as handle:
        deadline = time.time() + wait
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() > deadline:
                    raise SystemExit("cross-agent: the account pool is busy; try again in a moment")
                time.sleep(0.1)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


# Logins -----------------------------------------------------------------------------
def claims(token: str | None) -> dict:
    """A JWT's claims, unverified; only used to label and tell apart local logins."""
    parts = (token or "").split(".")
    if len(parts) != 3:
        return {}
    try:
        return json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, UnicodeDecodeError):
        return {}


def read_login(path: Path) -> dict | None:
    """Who a Codex auth.json signs in, or None when it is not a ChatGPT login. Never returns tokens."""
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    tokens = value.get("tokens") if isinstance(value, dict) else None
    if value.get("auth_mode") != "chatgpt" or not isinstance(tokens, dict) or not tokens.get("account_id") \
            or not tokens.get("refresh_token") or not tokens.get("access_token"):
        return None
    identity = claims(tokens.get("id_token"))
    auth = identity.get("https://api.openai.com/auth") or {}
    user = auth.get("chatgpt_user_id") or auth.get("user_id") or identity.get("sub")
    plan = (claims(tokens.get("access_token")).get("https://api.openai.com/auth") or {}).get("chatgpt_plan_type")
    workspace = tokens["account_id"]
    return {"accountID": f"{workspace}:{user}" if user else workspace, "workspaceID": workspace,
            "email": identity.get("email"), "plan": plan}


def workspace_label(login: dict, usage: dict | None) -> str:
    """"Personal" or the workspace's name; Codex's own answer wins over the plan guess."""
    if usage and isinstance(usage.get("plan"), str):
        return usage.get("workspace") or "Personal"
    return "Personal" if login.get("plan") in ("free", "go", "plus", "pro") else "Workspace"


def accounts() -> list[dict]:
    """Account 1 (the main login) when it is a ChatGPT login, then every extra account."""
    found, seen = [], set()
    main = read_login(main_home() / "auth.json")
    if main:
        found.append({"slot": "1", "number": 1, "home": main_home(), "main": True, **main})
        seen.add(main["accountID"])
    numbers = sorted(int(path.name) for path in HOMES.glob("[0-9]*") if path.name.isdigit()) if HOMES.exists() else []
    for number in numbers:
        login = read_login(HOMES / str(number) / "auth.json")
        if login and login["accountID"] not in seen:  # the main login signed in to the same account wins
            found.append({"slot": str(number), "number": number, "home": HOMES / str(number), "main": False, **login})
            seen.add(login["accountID"])
    return found


def label(account: dict, usage: dict | None = None) -> str:
    return f"{account.get('email') or 'account ' + account['slot']} ({workspace_label(account, usage)})"


def prepare_home(account: dict) -> Path:
    """An extra account's home: links to every shared ~/.codex entry (new ones added, a
    link pointing elsewhere replaced); entries Codex created inside the home are kept."""
    if account["main"]:
        return account["home"]
    target = private_dir(account["home"])
    main = main_home()
    if main.is_dir():
        for name in SHARED_DIRS:
            share_dir(target / name, main / name)
        for entry in main.iterdir():
            if unshared(entry.name):
                continue
            link = target / entry.name
            if link.is_symlink():
                if os.readlink(link) == str(entry):
                    continue
                link.unlink()
            elif link.exists():
                continue
            try:
                link.symlink_to(entry)
            except FileExistsError:
                pass  # another process linked it first
    return target


def share_dir(local: Path, shared: Path) -> None:
    """Points an account's thread folder at the main one, first moving in anything Codex
    wrote there, so no thread lives only in a home that `remove` deletes."""
    shared.mkdir(parents=True, exist_ok=True)
    if local.is_symlink():
        return
    if local.is_dir():
        for item in local.rglob("*"):
            if item.is_file() and not item.is_symlink():
                moved = shared / item.relative_to(local)
                moved.parent.mkdir(parents=True, exist_ok=True)
                if not moved.exists():
                    os.replace(item, moved)
        shutil.rmtree(local)
    try:
        local.symlink_to(shared)
    except FileExistsError:
        pass


def login_args(account: dict) -> list[str]:
    """Codex options every run on this account needs (before the subcommand)."""
    return [] if account.get("main") else FILE_LOGIN


def run_environment(account: dict) -> dict[str, str]:
    """The environment Codex runs with on this account."""
    return dict(tool_environment(), CODEX_HOME=str(prepare_home(account)), CODEX_SQLITE_HOME=str(sqlite_home()))


# Usage --------------------------------------------------------------------------------
def probe(account: dict) -> dict:
    """One short-lived Codex app server asked for this login's rate limits; checked to be
    the expected workspace so a mixed-up home can never report another account's usage."""
    binary = codex_bin()
    if not binary:
        return {"ok": False, "reason": "codex_missing", "at": int(time.time())}
    try:
        done = subprocess.run([PYTHON, "-I", str(PROBE), binary, *login_args(account)], env=run_environment(account),
                              cwd=str(prepare_home(account)), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=40)
        value = json.loads(done.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        value = {"ok": False}
    if value.get("ok") and value.get("accountId") not in (None, account["workspaceID"]):
        value = {"ok": False}  # another login answered: never report its usage as this account's
    if not value.get("ok") and value.get("reason") != "reauth_required":
        value["reason"] = "temporarily_unavailable"
    value.pop("accountId", None)
    value.setdefault("at", int(time.time()))
    return value


def probe_all(targets: list[dict]) -> dict[str, dict]:
    results: dict[str, dict] = {}
    threads = [threading.Thread(target=lambda a=a: results.__setitem__(a["slot"], probe(a))) for a in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def read_cache() -> dict[str, dict]:
    try:
        value = json.loads(CACHE.read_text())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def merge(results: dict[str, dict], cache: dict[str, dict]) -> None:
    """A failed probe keeps the last known email, plan and workspace, so labels stay stable."""
    for slot, value in results.items():
        for key in ("email", "plan", "workspace"):
            if value.get(key) is None and (cache.get(slot) or {}).get(key) is not None:
                value[key] = cache[slot][key]
        cache[slot] = value


def write_cache(cache: dict[str, dict]) -> None:
    private_dir(ROOT)
    handle, temporary = tempfile.mkstemp(dir=ROOT, prefix=".usage.", suffix=".json")
    with os.fdopen(handle, "w") as out:
        json.dump(cache, out, sort_keys=True)
    os.replace(temporary, CACHE)


def headroom(usage: dict) -> int | None:
    """Percent left in the tighter window; None when the account can't take a job now
    (at its limit, or signed out). Unknown usage (a check that failed, or no numbers)
    counts as 0: the account is tried last, and a limit hit mid-run moves the job on."""
    if usage.get("reason") == "reauth_required" or usage.get("allowed") is False:
        return None
    used = [window.get("used") for window in (usage.get("primary"), usage.get("secondary"))
            if isinstance(window, dict) and isinstance(window.get("used"), int)]
    if usage.get("ok") is not True or not used:
        return 0
    return 100 - max(used) if max(used) < 100 else None


def available_at(usage: dict) -> int | None:
    """When a limited account frees up: the latest reset among its full windows."""
    full = [window.get("resets") for window in (usage.get("primary"), usage.get("secondary"))
            if isinstance(window, dict) and (window.get("used") or 0) >= 100]
    return max((reset for reset in full if isinstance(reset, int)), default=None)


def running_counts() -> dict[str, int]:
    """Running jobs per account, from the job leases; leases of dead processes are removed."""
    counts: dict[str, int] = {}
    for path in RUNS.glob("*.json") if RUNS.exists() else []:
        try:
            lease = json.loads(path.read_text())
            slot = str(lease["slot"])
        except (OSError, ValueError, KeyError, TypeError):
            path.unlink(missing_ok=True)
            continue
        if not lease_alive(lease):
            path.unlink(missing_ok=True)
            continue
        counts[slot] = counts.get(slot, 0) + 1
    return counts


def resolve(raw: str, found: list[dict]) -> dict | None:
    """An account by number or email; an email signed in to several workspaces needs the number."""
    match = next((account for account in found if account["slot"] == str(raw)), None)
    if match:
        return match
    same = [account for account in found if (account.get("email") or "").lower() == str(raw).lower()]
    if len(same) > 1:
        numbers = " or ".join(account["slot"] for account in same)
        raise SystemExit(f"cross-agent: {raw} is signed in to several workspaces; use the account number ({numbers})")
    return same[0] if same else None


def pick(pinned: str | None = None, exclude: set[str] = frozenset(), recheck: set[str] = frozenset(),
         max_age: int = STALE, reserve: Callable[[dict], None] | None = None) -> tuple[int, dict]:
    """The account a job runs on: most usage left, then fewest running jobs.
    (0, {"ok": True, "slot", "main", "email", "workspace", "home", "sqliteHome", "headroom"}) or
    (75, {"ok": False, "reason": "all_limited", "resetsAt": earliest reset or None}).

        lock: which accounts need a fresh probe ─► no lock: probe them (seconds) ─►
        lock: merge, rank, reserve(chosen) (the job's lease, so `remove` sees it at once)

    `recheck` accounts are probed even when excluded, so an account that just ran out
    records its reset time for the wait and the out-of-accounts report."""
    with locked():
        found = accounts()
        if not found:
            return 2, {"ok": False, "reason": "no_accounts"}
        candidates = [account for account in found if account["slot"] not in exclude]
        if pinned:
            match = resolve(pinned, found)
            if match is None:
                raise SystemExit(f"cross-agent: no account {pinned}; see `cross-agent accounts`")
            candidates = [match]
        cache, now = read_cache(), int(time.time())

        def stale(account: dict) -> bool:
            usage = cache.get(account["slot"])
            if account["slot"] in recheck or not usage or now - usage.get("at", 0) >= max_age:
                return True
            ready = available_at(usage)
            return headroom(usage) is None and ready is not None and ready <= now

        targets = [account for account in found if account["slot"] in recheck or (account in candidates and stale(account))]
    fresh = probe_all(targets)
    with locked():
        cache = read_cache()
        merge(fresh, cache)
        write_cache(cache)
        current = {account["slot"] for account in accounts()}
        candidates = [account for account in candidates if account["slot"] in current]  # removed meanwhile
        running = running_counts()
        ranked = sorted(((account, room) for account in candidates
                         if (room := headroom(cache.get(account["slot"]) or {})) is not None),
                        key=lambda pair: (-pair[1], running.get(pair[0]["slot"], 0)))
        if not ranked:
            signed_out = [account["slot"] for account in candidates
                          if (cache.get(account["slot"]) or {}).get("reason") == "reauth_required"]
            if candidates and len(signed_out) == len(candidates):
                return 2, {"ok": False, "reason": "signed_out", "slots": signed_out}
            resets = [stamp for account in candidates if (stamp := available_at(cache.get(account["slot"]) or {}))]
            return 75, {"ok": False, "reason": "all_limited", "resetsAt": min(resets, default=None),
                        "signedOut": signed_out}
        chosen, room = ranked[0]
        usage = cache.get(chosen["slot"])
        result = {"ok": True, "slot": chosen["slot"], "main": chosen["main"],
                  "email": chosen.get("email") or (usage or {}).get("email"),
                  "workspace": workspace_label(chosen, usage), "home": str(prepare_home(chosen)),
                  "sqliteHome": str(sqlite_home()), "headroom": room}
        if reserve:
            reserve(result)
        return 0, result


def status() -> dict:
    """Every account with its cached usage and running jobs (never probes)."""
    cache, running = read_cache(), running_counts()
    rows = []
    for account in accounts():
        usage = cache.get(account["slot"]) or {}
        rows.append({"slot": account["slot"], "number": account["number"],
                     "email": account.get("email") or usage.get("email"), "accountID": account["accountID"],
                     "workspace": workspace_label(account, usage), "active": account["main"],
                     "home": str(account["home"]), "running": running.get(account["slot"], 0), "usage": usage})
    return {"accounts": rows}


def check_all() -> dict:
    """Probes every account now (in parallel, a few seconds) and returns status()."""
    with locked(wait=120):
        found = accounts()
        cache = read_cache()
        merge(probe_all(found), cache)
        write_cache({slot: value for slot, value in cache.items() if slot in {a["slot"] for a in found}})
    return status()


# Adding and removing ------------------------------------------------------------------
SIGN_IN_URL = re.compile(r"https://auth\.openai\.com/oauth/authorize\?[^\s\x1b<>\"']+")


def chrome() -> list[str] | None:
    """A command that opens Chrome (or Chromium) with extra arguments, when one is installed."""
    if sys.platform == "darwin":
        for app in ("Google Chrome", "Chromium"):
            if Path(f"/Applications/{app}.app").exists() or (Path.home() / f"Applications/{app}.app").exists():
                return ["open", "-na", app, "--args"]
        return None
    found = next((shutil.which(name) for name in ("google-chrome", "google-chrome-stable", "chromium",
                                                  "chromium-browser") if shutil.which(name)), None)
    return [found] if found else None


def open_sign_in(url: str, profile: Path) -> str:
    """Opens the sign-in page where no account is signed in yet: a throwaway Chrome profile,
    or else the default browser (where the user may have to sign out first). Says which."""
    command = chrome()
    if command:
        try:
            subprocess.Popen([*command, f"--user-data-dir={profile}", "--no-first-run",
                              "--no-default-browser-check", url], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return "chrome"
        except OSError:
            pass
    return "browser" if webbrowser.open(url) else "none"


def close_browser(profile: Path) -> None:
    """Closes the throwaway browser before its profile folder is deleted (best effort)."""
    try:
        subprocess.run(["pkill", "-f", "--", f"--user-data-dir={profile}"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=10)
        time.sleep(0.3)
    except (OSError, subprocess.TimeoutExpired):
        pass


def add(replace: str | None = None, told: Callable[[str, str], None] = lambda how, url: None,
        timeout: int = SIGN_IN_WAIT) -> tuple[bool, str]:
    """Signs one more ChatGPT account in: `codex login` in a fresh private home, with the
    page opened in a throwaway browser profile; the new login is kept only if it is an
    account the pool does not have yet (or, with `replace`, that same account again).

        codex login (CODEX_HOME=<state>/codex/.sign-in-XXXX, browser suppressed)
          prints the sign-in URL ──► open_sign_in(); told(how, url)
          exits 0 with auth.json ──► new account?   move the folder to homes/<next number>
                                    replace N?     swap in the renewed login for N
                                    otherwise      discard it; nothing changes
    """
    binary = codex_bin()
    if not binary:
        return False, "The Codex CLI is not installed; see SETUP.md"
    private_dir(ROOT)
    for old in ROOT.glob(".sign-in-*"):  # left by a sign-in whose process was killed
        if old.is_dir() and not old.is_symlink() and time.time() - old.stat().st_mtime > timeout + 60:
            shutil.rmtree(old, ignore_errors=True)
    work = Path(tempfile.mkdtemp(dir=ROOT, prefix=".sign-in-"))
    os.chmod(work, 0o700)
    profile = work / "browser"
    env = dict(tool_environment(), CODEX_HOME=str(work), BROWSER="true")
    process = subprocess.Popen([binary, *FILE_LOGIN, "login"], cwd=str(work), env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output, opened = b"", False
    try:
        deadline = time.time() + timeout
        os.set_blocking(process.stdout.fileno(), False)
        while process.poll() is None and time.time() < deadline:
            try:
                chunk = os.read(process.stdout.fileno(), 32768)
            except BlockingIOError:
                chunk = b""
            if chunk:
                output = (output + chunk)[-30000:]
                match = None if opened else SIGN_IN_URL.search(output.decode(errors="replace"))
                if match:
                    url = match.group(0).rstrip("\"',.")
                    told(open_sign_in(url, profile), url)
                    opened, output = True, b""
            else:
                time.sleep(0.2)
        if process.poll() is None:
            return False, "The sign-in timed out; no account was changed"
        login = read_login(work / "auth.json")
        if process.returncode != 0 or not login:
            return False, "The sign-in didn't finish; no account was changed"
        with locked():
            found = accounts()
            same = next((account for account in found if account["accountID"] == login["accountID"]), None)
            who = f"{login.get('email') or 'that account'} ({workspace_label(login, None)})"
            if replace:
                target = next((account for account in found if account["slot"] == str(replace)), None)
                if target is None or target["main"]:
                    return False, f"There is no extra account {replace} to sign in again"
                if target["accountID"] != login["accountID"]:
                    return False, f"That was {who}, not account {replace}; nothing changed"
                if running_counts().get(target["slot"]):
                    return False, f"Jobs are running on account {replace}; stop them first, then sign in again"
                os.replace(work / "auth.json", target["home"] / "auth.json")
                cache = read_cache()
                cache.pop(target["slot"], None)  # its "signed out" entry is wrong now; the next pick checks again
                write_cache(cache)
                return True, f"Account {replace} signed in again: {who}"
            if same:
                return False, f"{who} is already account {same['slot']}; nothing was added"
            number = max([1, *(int(p.name) for p in HOMES.glob("[0-9]*") if p.name.isdigit())] if HOMES.exists()
                         else [1]) + 1
            home = private_dir(HOMES / str(number))
            os.replace(work / "auth.json", home / "auth.json")
            os.chmod(home / "auth.json", 0o600)
            account = {"slot": str(number), "number": number, "home": home, "main": False, **login}
            prepare_home(account)
        first = probe(account)  # the workspace's real name, and usage for the next pick
        if first.get("ok"):
            with locked():
                cache = read_cache()
                merge({account["slot"]: first}, cache)
                write_cache(cache)
        return True, f"Account {number} added: {label(account, first if first.get('ok') else None)}"
    finally:
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
            close_browser(profile)
        finally:
            shutil.rmtree(work, ignore_errors=True)  # whatever happened above, no login is left behind


def discard_home(target: Path) -> None:
    """Deletes an extra account's home without following a link into ~/.codex."""
    if target.parent != HOMES or not target.name.isdigit() or target.is_symlink() or not target.is_dir() \
            or HOMES.is_symlink() or target.resolve().parent != HOMES.resolve():
        raise ValueError(f"not an account home: {target}")
    for path in target.iterdir():
        if path.is_symlink():
            path.unlink()
    shutil.rmtree(target)


def remove(slot: str, account_id: str | None = None) -> tuple[bool, str]:
    """Signs an extra account out here: deletes its login and its home. Threads stay (they
    live in the shared store). Refuses the main login and an account with running jobs."""
    with locked():
        found = accounts()
        account = next((a for a in found if a["slot"] == str(slot)), None)
        if account is None or (account_id and account["accountID"] != account_id):
            return False, f"There is no account {slot}; see `cross-agent accounts`"
        if account["main"]:
            return False, "Account 1 is your main Codex login (~/.codex); it stays"
        if running_counts().get(account["slot"]):
            return False, "Jobs are running on this account; stop them first"
        name = label(account, read_cache().get(account["slot"]))
        try:
            discard_home(account["home"])
        except ValueError:
            return False, f"Account {slot}'s folder isn't a plain folder (a link?); left it alone"
        cache = read_cache()
        cache.pop(account["slot"], None)
        write_cache(cache)
    return True, f"Removed {name}"


# Command line -------------------------------------------------------------------------
def left(usage: dict, window: str) -> str:
    used = (usage.get(window) or {}).get("used")
    return f"{100 - used:3d}%" if isinstance(used, int) else "  ?"


def show() -> int:
    rows = status()["accounts"]
    if not rows:
        print("No Codex account yet: run `codex login` first (see SETUP.md).")
        return 1
    now = int(time.time())
    for row in rows:
        usage = row["usage"]
        age = f"{(now - usage['at']) // 60}m ago" if usage.get("at") else "not checked yet"
        marks = [mark for mark in ("main Codex login" if row["active"] else None,
                                   f"{row['running']} running" if row["running"] else None,
                                   "needs sign-in again" if usage.get("reason") == "reauth_required" else None) if mark]
        print(f"{row['number']}. {row['email'] or 'account ' + row['slot']} ({row['workspace']})  "
              f"5h {left(usage, 'primary')} left · week {left(usage, 'secondary')} left · {age}"
              + (f"  [{', '.join(marks)}]" if marks else ""))
    return 0


def main(argv: list[str]) -> int:
    """cross-agent accounts [check | add | reconnect N | remove N | --json]"""
    if not argv:
        return show()
    if argv == ["--json"]:
        print(json.dumps(status(), sort_keys=True))
        return 0
    if argv == ["check"]:
        check_all()
        return show()
    if argv[:1] in (["add"], ["reconnect"]) and len(argv) == (1 if argv[0] == "add" else 2):
        def told(how: str, url: str) -> None:
            where = {"chrome": "A separate Chrome window opened", "browser": "Your browser opened"}.get(how)
            whom = "the same account again" if argv[0] == "reconnect" else "the account to add"
            if where:
                print(f"cross-agent: {where}: sign in there with {whom} (waits up to 7 minutes)",
                      file=sys.stderr, flush=True)
            if how != "chrome":
                print(f"cross-agent: if it is signed in to another account, open this link in a private window:\n{url}",
                      file=sys.stderr, flush=True)
        ok, message = add(argv[1] if len(argv) == 2 else None, told)
        print(message if ok else f"cross-agent: {message}", file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if len(argv) == 2 and argv[0] == "remove":
        ok, message = remove(argv[1])
        print(message if ok else f"cross-agent: {message}", file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    print("Usage: cross-agent accounts [check | add | reconnect N | remove N | --json]", file=sys.stderr)
    return 2
