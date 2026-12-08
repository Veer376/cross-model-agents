"""Run `codex exec` on the pooled account with the most usage left.

When that account reaches its usage limit, the same thread continues on the
next account and the caller still receives one result.

    cross-agent start [--account A] [--no-swap] <codex exec args>
    cross-agent continue [--account A] [--no-swap] <thread> <prompt> <args>
    cross-agent review [--account A] [--no-swap] --uncommitted|--base B|--commit SHA|<prompt> <args>

`cross-agent` maps those verbs onto this runner as `codex_exec.py`,
`codex_exec.py resume` and `codex_exec.py review`.

Flow (one thread, many accounts):

    pool.pick() ──► codex exec --json <caller's args>   (CODEX_HOME = picked home)
         ▲                │ success ──► result, exit 0
         │                │ usage limit
         └── pick(exclude=tried) ◄─┘
                 thread started? ──► codex exec resume <thread> <continue prompt>
                 no thread yet   ──► the caller's command again, on the new account
    every account limited ──► one frees up within 10 min? wait for it, then go on
                          ──► otherwise exit 75; stderr: when the first and half the pool free up, when to retry

What the caller sees on stderr (stdout is the final message, or events with --json):

    cross-agent: thread <id> started on a@example.com (Personal) in /abs/dir (approve for me)   as soon as the thread exists
    cross-agent: a@example.com (Personal) reached its usage limit; continuing thread <id> on b@example.org (…)
    cross-agent: thread <id> finished on b@example.org (…)              or: stopped / failed / paused
    cross-agent: thread <id> needs permission for the steps listed at the end of its answer   exit 3

A job cannot ask anyone mid-run, so a step the sandbox blocks fails. Every job
is told to finish what it can and end its answer with a "Needs permission:"
list; the caller asks the user and continues the thread with what was allowed.

Deliberate differences from plain `codex exec`:
  * a new run without -s runs as --approve-for-me (the user's config defaults
    to full access); -s danger-full-access gives one job full access, and a
    continue never inherits it;
  * `resume` restores the thread's folder, model and effort unless the caller
    passes new ones, refuses when that folder is gone, and never restores access;
  * a thread runs in one job at a time; `cross-agent stop <thread>` ends a running job;
  * stdin is read only when the prompt is "-", so an open pipe never hangs a run.
Runs that cannot continue elsewhere stay on one account: --ephemeral, --worktree,
and -p without -s. --oss, --local-provider and --remote go straight to Codex.
"""

from __future__ import annotations

import glob
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import pool as accounts_pool  # noqa: E402  (the runner runs with -I)
import settings  # noqa: E402
from contract import (  # noqa: E402
    ALL_LIMITED, BLOCKED_STEPS, BUSY, CONTINUE_PROMPT, NEEDS_PERMISSION, NEEDS_PERMISSION_LINE, RUNS, running_job,
    claim_thread, codex_bin, say, tool_environment, write_lease,
)

HOME = Path.home()
# Codex's "Approve for me": the workspace-write sandbox, and a reviewer model
# approves or denies each command the agent asks to run outside it.
APPROVE_FOR_ME = "--approve-for-me"
APPROVE_CONFIG = ["-c", 'approval_policy="on-request"', "-c", 'approvals_reviewer="auto_review"']
NO_APPROVALS_CONFIG = ["-c", 'approval_policy="never"', "-c", 'approvals_reviewer="user"']
SHORT_WAIT = int(os.environ.get("CROSS_AGENT_SHORT_WAIT") or 10 * 60)  # longest wait for a freeing account
CODEX = codex_bin() or "codex"
CODEX_HOME = accounts_pool.sqlite_home()  # the thread store every account shares

# codex exec flags that take one value ("--flag value" or "--flag=value").
VALUE_FLAGS = {
    "-c", "--config", "--enable", "--disable", "--remote", "--remote-auth-token-env",
    "-m", "--model", "--local-provider", "-p", "--profile", "-s", "--sandbox",
    "-C", "--cd", "--add-dir", "--thread-source", "--cyber-access-program", "--output-schema",
    "--color", "-o", "--output-last-message", "--base", "--commit", "--title",
}
MULTI_VALUE_FLAGS = {"-i", "--image"}  # take every following value up to the next flag
# Paths are made absolute against the caller's folder: Codex runs inside the -C
# folder and refuses unnormalized paths such as "../out.md".
PATH_FLAGS = {"-o", "--output-last-message", "--output-schema", "-i", "--image", "-C", "--cd", "--add-dir"}
# What `codex exec resume` accepts, carried to a continued run as given.
CARRIED_VALUE = {"-c", "--config", "--enable", "--disable", "-m", "--model", "--output-schema",
                 "-o", "--output-last-message", "--thread-source", "--cyber-access-program"}
CARRIED_SWITCHES = {"--ignore-user-config", "--ignore-rules", "--strict-config", "--trust",
                    "--dangerously-bypass-approvals-and-sandbox", "--dangerously-bypass-hook-trust"}
RESUME_TRANSLATED = {"-s", "--sandbox", "-C", "--cd", "--add-dir", APPROVE_FOR_ME}
PASSTHROUGH = {"--oss", "--local-provider", "--remote"}  # no ChatGPT account involved
SINGLE_ACCOUNT = {"--ephemeral", "--worktree"}
LIMIT_TEXT = re.compile(r"usage limit|purchase more credits", re.I)
STDIN_NOTICES = {"Reading additional input from stdin...", "Reading prompt from stdin..."}


def take_pool_flags(args: list[str], invocation: "Invocation") -> list[str]:
    while args and args[0] in ("--account", "--no-swap"):
        if args[0] == "--no-swap":
            invocation.swap, args = False, args[1:]
        elif len(args) > 1:
            invocation.account, args = args[1], args[2:]
        else:
            raise SystemExit("cross-agent: --account needs an account number, slot or email")
    return args


def thread_row(thread: str) -> tuple[str, str] | None:
    """(id, rollout path) of a thread id or name.

    Codex locks its state database while writing, so a read waits and retries;
    a full id is also found by its rollout file name, rollout-<time>-<id>.jsonl.
    """
    databases = sorted(glob.glob(str(CODEX_HOME / "state_*.sqlite")),
                       key=lambda p: int(re.sub(r"\D", "", Path(p).stem) or 0))
    for attempt in range(3) if databases else ():
        try:
            with sqlite3.connect(f"file:{databases[-1]}?mode=ro", uri=True, timeout=5) as db:
                row = db.execute("select id, rollout_path from threads where id = ? or name = ? "
                                 "order by updated_at desc limit 1", (thread, thread)).fetchone()
            if row:
                return row[0], row[1]
            break
        except sqlite3.Error:
            time.sleep(1 + attempt)
    if re.fullmatch(r"[0-9a-f-]{36}", thread):
        for folder in ("sessions", "archived_sessions"):
            found = sorted(glob.glob(str(CODEX_HOME / folder / "**" / f"rollout-*-{thread}.jsonl"), recursive=True))
            if found:
                return thread, found[-1]
    return None


def thread_settings(thread: str) -> dict:
    """The folder, model and effort of a thread's latest turn.

    Codex writes them as `turn_context` lines in the thread's rollout file:
        {"cwd": "/abs", "sandbox_policy": {…}, "model": "gpt-…", "effort": "low", …}
    """
    row = thread_row(thread)
    if not row or not row[1] or not Path(row[1]).is_file():
        return {}
    latest: dict = {}
    with open(row[1], encoding="utf-8", errors="replace") as rollout:
        for line in rollout:
            if '"turn_context"' not in line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("type") == "turn_context":
                latest = entry.get("payload") or {}
    return {"id": row[0], "cwd": latest.get("cwd"), "model": latest.get("model"), "effort": latest.get("effort")}


class Invocation:
    """The caller's codex exec command and what a continued run needs from it."""

    def __init__(self, argv: list[str]):
        self.account: str | None = None
        self.swap = True
        args = take_pool_flags(argv, self)
        self.resume = bool(args) and args[0] == "resume"
        self.review = bool(args) and args[0] == "review"
        if self.resume or self.review:
            args = take_pool_flags(args[1:], self)
        self.options: list[tuple[str, str | None]] = []
        self.positionals: list[str] = []
        self.args: list[str] = []  # passed to a new run in order, paths made absolute
        index, only_positionals = 0, False

        def path(name: str, value: str) -> str:
            return os.path.abspath(os.path.expanduser(value)) if name in PATH_FLAGS else value

        while index < len(args):
            item = args[index]
            index += 1
            if only_positionals or not item.startswith("-") or item == "-":
                self.positionals.append(item)
                self.args.append(item)
            elif item == "--":
                only_positionals = True
                self.args.append(item)
            else:
                name, has_value, value = item.partition("=")
                if name in MULTI_VALUE_FLAGS:
                    values = [path(name, value)] if has_value else []
                    while index < len(args) and not args[index].startswith("-"):
                        values.append(path(name, args[index]))
                        index += 1
                    self.options += [(name, v) for v in values]
                    self.args += [name] + values
                elif name in VALUE_FLAGS and not has_value:
                    if index >= len(args):
                        raise SystemExit(f"cross-agent: {name} needs a value")
                    self.options.append((name, path(name, args[index])))
                    self.args += [name, path(name, args[index])]
                    index += 1
                elif has_value:
                    self.options.append((name, path(name, value)))
                    self.args.append(f"{name}={path(name, value)}")
                else:
                    self.options.append((name, None))
                    self.args.append(item)
        names = {name for name, _ in self.options}
        self.json = "--json" in names
        self.passthrough = bool(names & PASSTHROUGH)
        if names & SINGLE_ACCOUNT:
            self.swap = False
        self.sandbox = self.value("-s", "--sandbox")
        self.approve_for_me = APPROVE_FOR_ME in names
        if self.approve_for_me and not self.sandbox:
            self.sandbox = "workspace-write"
        self.bypass = bypass = "--dangerously-bypass-approvals-and-sandbox" in names
        profile = bool(names & {"-p", "--profile"})
        if profile and not self.sandbox:
            self.swap = False  # a profile may set the sandbox, and resume cannot load profiles
        self.network = False
        self.cwd = Path(self.value("-C", "--cd") or os.getcwd()).expanduser().resolve()
        self.add_dirs = [str(Path(v).expanduser().resolve()) for n, v in self.options if n == "--add-dir"]
        self.thread_id = self.positionals[0] if self.resume and "--last" not in names and self.positionals else None
        prompt_index = 1 if self.thread_id else 0
        prompt = self.positionals[prompt_index] if len(self.positionals) > prompt_index else None
        if prompt is None and not self.review:
            raise SystemExit('cross-agent: give the prompt as an argument, or "-" to read it from stdin')
        if self.resume and self.thread_id and not running_job(self.thread_id):
            # A running thread is reported as busy by main() before anything else.
            self.restore(thread_settings(self.thread_id), names)
        if self.review:
            # Review has no -s flag; without this it would inherit the user's full access.
            if "sandbox_mode" not in self.configured():
                self.sandbox = "read-only"
                self.args = ["-c", 'sandbox_mode="read-only"'] + self.args
        elif not (self.sandbox or bypass):
            # Every job runs as Approve for me unless the caller names full access;
            # a profile, --last or the user's own config never decides it.
            self.sandbox, self.approve_for_me = "workspace-write", True
            if not self.resume:
                self.args = [APPROVE_FOR_ME] + self.args
                self.options.append((APPROVE_FOR_ME, None))
        if not (self.resume or self.approve_for_me or bypass or self.configured() & {"approval_policy", "approvals_reviewer"}):
            # read-only, review or full access: no reviewer and no escalation, whatever the user's config says
            self.args = NO_APPROVALS_CONFIG + self.args
        if not self.resume:
            self.args = self.instructions() + self.args
        self.stdin_text = sys.stdin.read() if prompt == "-" else None

    def restore(self, saved: dict, names: set[str]) -> None:
        """Takes the folder, model and effort the caller left out from the thread's last turn.

        Access is never restored: a continue runs as Approve for me unless the
        caller names full access again.
        """
        chose_folder = bool(names & {"-C", "--cd"})
        if not saved:
            if not chose_folder:
                raise SystemExit(f"cross-agent: could not find thread {self.thread_id} or read its folder; "
                                 "pass -C with the folder to continue it in")
            return
        self.thread_id = saved["id"]
        if not chose_folder:
            folder = saved.get("cwd")
            if not folder or not Path(folder).is_dir():
                raise SystemExit(f"cross-agent: thread {self.thread_id} worked in {folder or 'an unknown folder'}, "
                                 "which no longer exists; pass -C with the folder to continue it in")
            self.cwd = Path(folder)
        if not names & {"-m", "--model"} and saved.get("model"):
            self.options.append(("-m", saved["model"]))
        if saved.get("effort") and "model_reasoning_effort" not in self.configured():
            self.options.append(("-c", f'model_reasoning_effort="{saved["effort"]}"'))

    def configured(self) -> set[str]:
        return {v.split("=", 1)[0].strip() for n, v in self.options if n in ("-c", "--config") and v}

    def instructions(self) -> list[str]:
        """Tells the agent how to report blocked steps; reviews keep Codex's own format."""
        if self.review or "developer_instructions" in self.configured():
            return []
        return ["-c", "developer_instructions=" + json.dumps(BLOCKED_STEPS)]

    def value(self, *names: str) -> str | None:
        found = [value for name, value in self.options if name in names]
        return found[-1] if found else None

    def first_command(self) -> list[str]:
        json_flag = [] if self.json else ["--json"]
        if self.review:
            return [CODEX, "exec", "review"] + json_flag + self.args
        if not self.resume:
            return [CODEX, "exec"] + json_flag + self.args
        # `codex exec resume` rejects -s, -C and --add-dir; carry them as config
        # and as the working directory so both commands take the same flags.
        command = [CODEX, "exec", "resume"] + json_flag
        for name, value in self.options:
            if name not in RESUME_TRANSLATED:
                command += [name] if value is None else [name, value]
        return command + self.instructions() + self.sandbox_overrides() + ["--"] + self.positionals

    def continue_command(self, thread_id: str) -> list[str]:
        command = [CODEX, "exec", "resume", "--json", "--skip-git-repo-check"]
        for name, value in self.options:
            if name in CARRIED_VALUE:
                command += [name, value]
            elif name in CARRIED_SWITCHES:
                command.append(name)
        return command + self.instructions() + self.sandbox_overrides() + ["--", thread_id, CONTINUE_PROMPT]

    @property
    def mode(self) -> str:
        """How much the job may do, as `cross-agent jobs` and the started line name it."""
        if self.bypass:
            return "no sandbox"
        if self.approve_for_me:
            return "approve for me"
        if self.sandbox == "danger-full-access":
            return "full access"
        return self.sandbox or "sandbox from config"

    def sandbox_overrides(self) -> list[str]:
        """Config for `codex exec resume`, which takes neither -s nor --approve-for-me."""
        overrides = []
        if not self.configured() & {"approval_policy", "approvals_reviewer"} and not self.bypass:
            overrides += APPROVE_CONFIG if self.approve_for_me else NO_APPROVALS_CONFIG
        if self.sandbox:
            overrides += ["-c", f'sandbox_mode="{self.sandbox}"']
        if self.add_dirs:
            overrides += ["-c", "sandbox_workspace_write.writable_roots=" + json.dumps(self.add_dirs)]
        if self.network:
            overrides += ["-c", "sandbox_workspace_write.network_access=true"]
        return overrides


def with_account_tier(command: list[str], slot: str, invocation: Invocation) -> list[str]:
    """The account's fast mode (its own choice, else the jobs' default), unless the caller chose a tier,
    so a job never inherits service_tier from the user's own Codex config:

        codex exec [resume|review] …   ──►   codex exec [resume|review] -c service_tier="default" …
    """
    if "service_tier" in invocation.configured():
        return command
    tier = settings.tier_for(slot)
    at = 3 if command[2:3] in (["resume"], ["review"]) else 2
    return command[:at] + ["-c", f'service_tier="{tier}"'] + command[at:]


class Attempt:
    """One Codex process on one account. Forwards its events as they arrive and
    holds back failures until the runner knows whether it will continue elsewhere."""

    def __init__(self, invocation: Invocation, command: list[str], chosen: dict, stdin_text: str | None,
                 continuing: bool, on_thread):
        self.invocation = invocation
        self.continuing = continuing
        self.on_thread = on_thread
        self.thread_id: str | None = None
        self.final_message: str | None = None
        self.failures: list[str] = []
        self.failure_text = ""
        command = with_account_tier(command, chosen["slot"], invocation)
        if not chosen.get("main"):
            command = command[:1] + accounts_pool.FILE_LOGIN + command[1:]  # its own auth.json, never a keyring
        env = dict(tool_environment(), CODEX_HOME=chosen["home"], CODEX_SQLITE_HOME=chosen["sqliteHome"])
        self.process = subprocess.Popen(
            command, cwd=str(invocation.cwd), env=env, text=True, bufsize=1,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL)
        self.stderr_copy = threading.Thread(target=self._copy_stderr, daemon=True)
        self.stderr_copy.start()
        if stdin_text is not None:
            assert self.process.stdin is not None
            self.process.stdin.write(stdin_text)
            self.process.stdin.close()

    def _copy_stderr(self) -> None:
        assert self.process.stderr is not None
        for line in self.process.stderr:
            if line.strip() not in STDIN_NOTICES:
                sys.stderr.write(line)
                sys.stderr.flush()

    def run(self) -> int:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                event = None
            kind = event.get("type") if isinstance(event, dict) else None
            if kind == "thread.started":
                self.thread_id = event.get("thread_id") or self.thread_id
                if self.continuing:
                    continue  # the caller already saw this thread start
                self.on_thread(self.thread_id)
            elif kind in ("error", "turn.failed"):
                message = event.get("message") or (event.get("error") or {}).get("message") or ""
                self.failure_text += " " + message
                self.failures.append(line)
                continue
            elif kind == "item.completed" and (event.get("item") or {}).get("type") == "agent_message":
                self.final_message = event["item"].get("text")
            if self.invocation.json:
                sys.stdout.write(line)
                sys.stdout.flush()
        code = self.process.wait()
        self.stderr_copy.join(timeout=2)
        return code

    def hit_limit(self) -> bool:
        return bool(LIMIT_TEXT.search(self.failure_text))

    def release_failures(self) -> None:
        if self.invocation.json:
            sys.stdout.writelines(self.failures)
            sys.stdout.flush()
        elif self.failure_text.strip():
            say(self.failure_text.strip())


LEASE: dict = {}  # this job's lease fields besides the account; main() fills them in


def reserve(chosen: dict) -> None:
    """Writes this job's lease for the chosen account while the pool is still locked."""
    write_lease(slot=chosen["slot"], account=who(chosen), **LEASE)


def pool(*args: str, claim: bool = True) -> tuple[int, dict]:
    """pool("pick", "--account", A, "--exclude", "a,b", "--recheck", s) → accounts_pool.pick(…);
    claim=False only looks (the account is checked, not taken)."""
    options = dict(zip(args[1::2], args[2::2]))
    status, chosen = accounts_pool.pick(pinned=options.get("--account"),
                                        exclude=set(filter(None, options.get("--exclude", "").split(","))),
                                        recheck=set(filter(None, options.get("--recheck", "").split(","))),
                                        reserve=reserve if claim else None)
    if chosen.get("reason") == "no_accounts":
        raise SystemExit("cross-agent: no Codex account: run `codex login`, then `cross-agent doctor`")
    return status, chosen


def sign_in_again(slots: list[str]) -> str:
    """The step that signs these accounts back in: `codex login` for account 1, reconnect for the rest."""
    steps = ["account 1: run `codex login` in a terminal" if slot == "1"
             else f"account {slot}: `cross-agent accounts reconnect {slot}`" for slot in slots]
    return "signed out of Codex; sign in again (" + "; ".join(steps) + ")"


def who(chosen: dict) -> str:
    """"email (workspace)": one email can be saved in several workspaces."""
    email = chosen.get("email") or chosen["slot"]
    return f"{email} ({chosen['workspace']})" if chosen.get("workspace") else email


def usable_at(usage: dict) -> int | None:
    """When a limited account frees up: the latest reset among its full windows."""
    full = [window.get("resets") for window in (usage.get("primary"), usage.get("secondary"))
            if isinstance(window, dict) and (window.get("used") or 0) >= 100]
    return max((reset for reset in full if isinstance(reset, int)), default=None)


def has_room(usage: dict) -> bool:
    return accounts_pool.headroom(usage) is not None


def when(stamp: int, now: float) -> str:
    """"3:10 PM (in 1 h 20 min)", with the weekday or date when it is not today."""
    moment, today = time.localtime(stamp), time.localtime(now)
    clock = time.strftime("%-I:%M %p", moment)
    if moment.tm_yday != today.tm_yday or moment.tm_year != today.tm_year:
        clock = time.strftime("%a " if stamp - now < 6 * 86400 else "%b %-d, ", moment) + clock
    minutes = max(1, round((stamp - now) / 60))
    days, hours, rest = minutes // 1440, minutes % 1440 // 60, minutes % 60
    wait = f"{days} d {hours} h" if days else f"{hours} h {rest} min" if hours else f"{rest} min"
    return f"{clock} (in {wait})"


def pool_accounts() -> list[dict]:
    """Every pooled account with its cached usage (reads the cache, never probes)."""
    return accounts_pool.status()["accounts"]


def first_free(accounts: list[dict]) -> int | None:
    return min((stamp for account in accounts if (stamp := usable_at(account.get("usage") or {}))), default=None)


def wait_for_account(thread: str | None, cwd: str, caught: dict) -> tuple[int, dict] | None:
    """When every account is limited but one frees up within SHORT_WAIT, waits for it instead
    of giving up; the caller sees one stderr line and gets its answer a few minutes late.

        all limited ──► first frees up within 10 min? ──no──► None (caller reports exit 75)
                              │ yes
                        "waiting for an account until 2:43 AM"; job listed as waiting
                        sleep until it frees up ──► pick again ──► (status, chosen)
                              ▲                      │ still limited, next one also within 10 min
                              └──────────────────────┘
    A stop during the wait ends it; the caller sees caught["signal"] set."""
    began = time.time()
    while True:
        ready = first_free(pool_accounts())
        if ready is None or ready > began + SHORT_WAIT or time.time() > began + SHORT_WAIT + 60:
            return None
        clock = time.strftime("%-I:%M %p", time.localtime(ready))
        say(f"every pooled account is at its usage limit; waiting for one until {clock}"
            + (f" (stop with `cross-agent stop {thread}`)" if thread else ""))
        write_lease(slot="waiting", account=f"waiting for an account until {clock}", threadId=thread, cwd=cwd,
                    sandbox="", startedAt=int(began))
        until = max(ready + 20, time.time() + 30)  # a little past the reset; never a tight loop on a stale time
        while time.time() < until and not caught["signal"]:
            time.sleep(1)
        if caught["signal"]:
            return None
        status, chosen = pool("pick")
        if status == 0 and chosen.get("ok"):
            return status, chosen


def give_up(chosen: dict, thread: str | None) -> int:
    """No account can take the job: every one signed out (exit 1, with the sign-in step),
    or no signed-in account has room (exit 75, with when they free up)."""
    if chosen.get("reason") == "signed_out":
        say(sign_in_again(chosen["slots"]))
        if thread:
            say(f"thread {thread} paused; it keeps everything done so far")
        return 1
    return report_all_limited(chosen, thread)


def report_all_limited(chosen: dict, thread: str | None) -> int:
    """Says when accounts free up, over the whole pool, and when to try again.

        cross-agent: every pooled account is at its usage limit
        cross-agent: the first frees up at 3:10 PM (in 1 h 20 min); half of them (3 of 5) by Wed 9:00 AM (in 1 d 2 h)
        cross-agent: retry after 2026-12-08T15:10+0530, when the first frees up: cross-agent continue <id> "<prompt>"
    """
    now = time.time()
    accounts = pool_accounts()
    roomy = [account for account in accounts if has_room(account.get("usage") or {})
             and str(account.get("slot")) != str(chosen.get("slot"))]
    if roomy:  # only a pinned --no-swap job ends here while others have room
        others = "1 other account has" if len(roomy) == 1 else f"{len(roomy)} other accounts have"
        say(f"the chosen account is at its usage limit; {others} room now (run without --account or --no-swap)")
    signed_out = [str(slot) for slot in chosen.get("signedOut") or []]
    if not roomy:
        say(f"every {'signed-in' if signed_out else 'pooled'} account is at its usage limit")
    if signed_out:
        say("some accounts are " + sign_in_again(signed_out))
    resets = sorted(stamp for account in accounts if (stamp := usable_at(account.get("usage") or {})))
    unknown = [who(account) for account in accounts if account not in roomy and str(account.get("slot")) not in signed_out
               and not usable_at(account.get("usage") or {})]
    if not resets and isinstance(chosen.get("resetsAt"), int):
        resets = [chosen["resetsAt"]]
    if resets:
        half = (len(accounts) + 1) // 2
        line = f"the first frees up at {when(resets[0], now)}"
        if half > 1 and len(resets) >= half:
            line += f"; half of them ({half} of {len(accounts)}) by {when(resets[half - 1], now)}"
        if unknown:
            line += f"; no reset time known for {', '.join(unknown)}"
        say(line)
        again = f'cross-agent continue {thread} "<prompt>"' if thread else "run the same command again"
        say(f"retry after {time.strftime('%Y-%m-%dT%H:%M%z', time.localtime(resets[0]))}, "
            f"when the first frees up: {again}")
    else:
        say("no account reports when it frees up; check `cross-agent accounts` later")
    if thread:
        say(f"thread {thread} paused; it keeps everything done so far")
    return ALL_LIMITED


def main(argv: list[str]) -> int:
    invocation = Invocation(argv)
    if invocation.passthrough:
        sub = ["resume"] if invocation.resume else ["review"] if invocation.review else []
        os.execv(CODEX, [CODEX, "exec"] + sub + invocation.args)
    if invocation.thread_id and (pid := running_job(invocation.thread_id)):
        say(f"thread {invocation.thread_id} is still running (job {pid}); "
            f"stop it with `cross-agent stop {invocation.thread_id}` or wait for it to finish")
        return BUSY
    if invocation.thread_id and not claim_thread(invocation.thread_id):
        say(f"thread {invocation.thread_id} is being continued by another job right now; "
            f"see `cross-agent jobs`")
        return BUSY
    LEASE.update(threadId=invocation.thread_id, cwd=str(invocation.cwd), sandbox=invocation.mode,
                 startedAt=int(time.time()))

    running: dict = {}
    caught = {"signal": 0}

    def forward(signum, _frame):
        caught["signal"] = signum
        process = running.get("process")
        if process and process.poll() is None:
            process.send_signal(signum)

    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, forward)

    def release_lease() -> None:
        try:
            (RUNS / f"{os.getpid()}.json").unlink()
        except FileNotFoundError:
            pass

    if invocation.account:
        status, chosen = pool("pick", "--account", invocation.account)
        if not chosen.get("ok") and invocation.swap:
            why = "is signed out" if chosen.get("reason") == "signed_out" else "is at its usage limit"
            say(f"{invocation.account} {why}; starting on the account with the most usage left")
            status, chosen = pool("pick")
    else:
        status, chosen = pool("pick")
    if (status != 0 or not chosen.get("ok")) and invocation.swap:
        waited = wait_for_account(invocation.thread_id, str(invocation.cwd), caught)
        if waited:
            status, chosen = waited
        else:
            release_lease()
            if caught["signal"]:
                if invocation.thread_id:
                    say(f"thread {invocation.thread_id} stopped while waiting for an account")
                return 128 + caught["signal"]
    if status != 0 or not chosen.get("ok"):
        return give_up(chosen, invocation.thread_id)

    tried: list[str] = []
    state = {"thread": invocation.thread_id, "who": who(chosen)}
    started_at = int(time.time())

    def lease_now(slot: str) -> Path:
        return write_lease(slot=slot, account=state["who"], threadId=state["thread"], cwd=str(invocation.cwd),
                           sandbox=invocation.mode, startedAt=started_at)

    def on_thread(thread_id: str) -> None:
        state["thread"] = thread_id
        LEASE["threadId"] = thread_id
        claim_thread(thread_id)
        lease_now(chosen["slot"])
        say(f"thread {thread_id} {'continued' if invocation.resume else 'started'} on {state['who']} "
            f"in {invocation.cwd} ({invocation.mode})")

    def finish(word: str) -> None:
        if state["thread"]:
            say(f"thread {state['thread']} {word} on {state['who']}")

    command, stdin_text = invocation.first_command(), invocation.stdin_text
    lease = lease_now(chosen["slot"])
    try:
        while True:
            if caught["signal"]:
                finish("stopped")
                return 128 + caught["signal"]
            slot = chosen["slot"]
            state["who"] = who(chosen)
            tried.append(slot)
            lease_now(slot)
            attempt = Attempt(invocation, command, chosen, stdin_text,
                              continuing=state["thread"] is not None and len(tried) > 1, on_thread=on_thread)
            running["process"] = attempt.process
            code = attempt.run()
            state["thread"] = attempt.thread_id or state["thread"]
            if caught["signal"]:
                finish("stopped")
                return 128 + caught["signal"]
            if code == 0:
                if not invocation.json and attempt.final_message is not None:
                    sys.stdout.write(attempt.final_message.rstrip("\n") + "\n")
                sys.stdout.flush()
                finish("finished")
                if attempt.final_message and NEEDS_PERMISSION_LINE.search(attempt.final_message):
                    say(f"thread {state['thread']} needs permission for the steps listed at the end of its answer")
                    return NEEDS_PERMISSION
                return 0
            limited = attempt.hit_limit()
            if not limited and attempt.failures:
                _, check = pool("pick", "--account", slot, "--recheck", slot, claim=False)  # wording may change; ask the account
                limited = not check.get("ok")
            if limited and not invocation.swap:  # --no-swap: stay on this account and say when it frees up
                attempt.release_failures()
                pool("pick", "--account", slot, "--recheck", slot, claim=False)  # records when it frees up
                return give_up({"ok": False, "reason": "all_limited", "slot": slot}, state["thread"])
            if not limited:
                attempt.release_failures()
                finish("failed")
                return code
            previous = state["who"]
            status, chosen = pool("pick", "--exclude", ",".join(tried), "--recheck", slot)
            if status != 0 or not chosen.get("ok"):
                waited = wait_for_account(state["thread"], str(invocation.cwd), caught)
                if caught["signal"]:
                    attempt.release_failures()
                    finish("stopped")
                    return 128 + caught["signal"]
                if waited:
                    status, chosen = waited
            if status != 0 or not chosen.get("ok"):
                attempt.release_failures()
                return give_up(chosen, state["thread"])
            if state["thread"]:
                say(f"{previous} reached its usage limit; continuing thread {state['thread']} on {who(chosen)}")
                command, stdin_text = invocation.continue_command(state["thread"]), None
            else:
                say(f"{previous} reached its usage limit before the run started; starting on {who(chosen)}")
    finally:
        try:
            lease.unlink()
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
