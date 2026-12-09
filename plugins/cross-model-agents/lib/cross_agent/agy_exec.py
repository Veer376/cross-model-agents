"""Run one job on Antigravity (`agy`) under the same contract as Codex jobs.

    cross-agent start --provider agy [options] "<brief>"
    cross-agent continue <thread-id> "<prompt>"      routed here when the thread is agy's

`cross-agent` maps those onto `agy_exec.main` and `agy_exec.main(['resume', …])`.

Flow:

    account: --account N, else agy_accounts.pick() (the most room; conversations are shared)
    ensure the hook ──► agy -p <brief> --output-format stream-json <access> [--conversation <id>]
                        (cwd = the -C folder; HOME and the login come from the account)
      "init"   ──► thread id: lease, thread record, "thread <id> started on <email> (Antigravity) …"
      tool ERROR from a refused step ──► kept for the list
      "result" ──► response to stdout / -o
    a "Needs permission:" section or a refused step ──► exit 3
    usage limit, or the account disabled by Google (marked; later jobs skip it):
      a step already ran   ──► agy --conversation <thread> <continue prompt> on the next account
      nothing done yet     ──► the same request again on the next account
      no account left      ──► exit 75 with agy's reset times (1 if the last one was disabled)

Access (settings for this run only; the user's agy settings are not changed):

    approve for me   --sandbox --mode accept-edits, and CROSS_AGENT_AGY_APPROVE=1 for the
                     hook. Reads any file; edits its folder, --add-dir folders and /tmp;
                     runs commands inside agy's sandbox (no network, no .git writes).
                     agy has no reviewer here: the hook refuses every step that leaves
                     the sandbox (a command outside it, the internet, other apps), the
                     agent finishes the rest and lists them under "Needs permission:".
                     Anything else these settings do not allow (a write outside those
                     folders) is refused by agy itself, which ends the run at that step.
    full access      --dangerously-skip-permissions   (-s danger-full-access)

The hook (agy_hook.py) is registered in ~/.gemini/config/hooks.json; it decides
only when CROSS_AGENT_AGY_APPROVE=1, so the user's own agy sessions are unaffected.

Differences from Codex jobs: steps that leave the sandbox always go to the
user, and `review` and fast mode are Codex-only. Accounts: agy_accounts.py.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from contract import (  # noqa: E402  (the runner runs with -I)
    PYTHON, agy_bin, claim_thread, ALL_LIMITED, BLOCKED_STEPS, BUSY, CONTINUE_PROMPT, NEEDS_PERMISSION, NEEDS_PERMISSION_LINE, remember_thread,
    running_job, say, thread_record, write_lease,
)
import agy_accounts  # noqa: E402
import agy_hook  # noqa: E402

AGY = agy_bin() or "agy"
HERE = Path(__file__).resolve().parent
HOOKS = Path.home() / ".gemini/config/hooks.json"
HOOK_NAME = "cross-agent-approve-for-me"
HOOK = {"PreToolUse": [{"matcher": agy_hook.MATCHER, "hooks": [
    {"type": "command", "command": f"'{PYTHON}' -I '{HERE / 'agy_hook.py'}'", "timeout": 10}]}]}
FULL_FLAGS = ["--dangerously-skip-permissions"]
EFFORTS = {"low", "medium", "high", "xhigh", "max"}
LIMIT_TEXT = re.compile(r"quota|usage limit|rate limit|resource.?exhausted", re.I)
DISABLED_TEXT = re.compile(r"disabled in this account|violation of Terms of Service", re.I)
ACCOUNT_DISABLED = -1  # finish() → main(): Google refuses this account; never an exit code
USAGE = "Usage: cross-agent start --provider agy [-C dir] [-c model_reasoning_effort=…] [-m model] [--account N] " \
        "[-o file] [--output-schema file] [--json] [--add-dir dir] [-s danger-full-access] \"<brief>\""


def fail(message: str) -> SystemExit:
    return SystemExit(f"cross-agent: {message}")


class Invocation:
    """The caller's start or continue arguments, translated to agy flags."""

    def __init__(self, argv: list[str]):
        self.resume = argv[:1] == ["resume"]
        args = argv[1:] if self.resume else list(argv)
        self.cwd: Path | None = None
        self.model = self.effort = self.output = self.schema = None
        self.full_access = self.json = False
        self.account: int | None = None
        self.add_dirs: list[str] = []
        positionals: list[str] = []
        while args:
            arg = args.pop(0)
            name, _, inline = arg.partition("=") if arg.startswith("--") else (arg, "", "")

            def value() -> str:
                if inline:
                    return inline
                if not args:
                    raise fail(f"{name} needs a value")
                return args.pop(0)

            if name in ("-C", "--cd"):
                self.cwd = Path(value()).expanduser().resolve()
            elif name in ("-m", "--model"):
                self.model = value()
            elif name in ("-c", "--config"):
                key, _, setting = value().partition("=")
                if key.strip() != "model_reasoning_effort":
                    raise fail(f"-c {key.strip()} is a Codex setting; agy jobs take only model_reasoning_effort")
                self.effort = setting.strip().strip('"\'')
                if self.effort not in EFFORTS:
                    raise fail(f"agy efforts are {', '.join(sorted(EFFORTS))}")
            elif name in ("-o", "--output-last-message"):
                self.output = Path(value()).expanduser().resolve()
            elif name == "--output-schema":
                self.schema = str(Path(value()).expanduser().resolve())
            elif name == "--add-dir":
                self.add_dirs.append(str(Path(value()).expanduser().resolve()))
            elif name in ("-s", "--sandbox"):
                if value() != "danger-full-access":
                    raise fail("agy jobs run as Approve for me unless -s danger-full-access is given")
                self.full_access = True
            elif name == "--dangerously-bypass-approvals-and-sandbox":
                self.full_access = True
            elif name == "--json":
                self.json = True
            elif name == "--account":
                number = value()
                if not number.isdigit() or int(number) not in agy_accounts.signed_in():
                    raise fail(f"no Antigravity account {number}; see `cross-agent accounts --agy`")
                self.account = int(number)
            elif name in ("--no-swap", "--ephemeral"):
                raise fail(f"{name} applies to Codex jobs")
            elif arg.startswith("-") and arg != "-":
                raise fail(f"{arg} is not supported on agy jobs\n{USAGE}")
            else:
                positionals.append(arg)

        self.thread_id = positionals.pop(0) if self.resume and positionals else None
        if len(positionals) != 1:
            raise fail(USAGE if not self.resume else 'Usage: cross-agent continue <thread-id> "<prompt>"')
        self.prompt = sys.stdin.read() if positionals[0] == "-" else positionals[0]
        if self.resume:
            self.restore()
        self.cwd = self.cwd or Path.cwd()
        if not self.cwd.is_dir():
            raise fail(f"{self.cwd} is not a folder")

    def restore(self) -> None:
        """Folder, model and effort come back from the thread record; access never does."""
        record = thread_record(self.thread_id or "")
        if record.get("provider") != "agy":
            raise fail(f"could not find agy thread {self.thread_id}")
        folder = Path(record.get("cwd") or "")
        if self.cwd is None:
            if not folder.is_dir():
                raise fail(f"thread {self.thread_id} worked in {folder}, which no longer exists; pass -C <folder>")
            self.cwd = folder
        self.model = self.model or record.get("model")
        self.effort = self.effort or record.get("effort")

    @property
    def mode(self) -> str:
        return "full access" if self.full_access else "approve for me"

    def writable(self) -> list[str]:
        roots = [self.cwd, *map(Path, self.add_dirs), Path("/tmp"), Path(os.environ.get("TMPDIR") or "/tmp")]
        return sorted({str(root.resolve()) for root in roots if root})

    def approve_settings(self) -> str:
        return json.dumps({
            "permissions": {
                "allow": ["read_file(*)", "command(*)"]
                + [f"write_file({root})" for root in self.writable()],
                "ask": [], "deny": [],
            },
            "allowNonWorkspaceAccess": False,
        })

    def brief(self) -> str:
        """agy has no channel for standing instructions: a new thread's brief carries the
        blocked-steps rule, and the conversation keeps it for every continue."""
        if self.resume:
            return self.prompt
        return f"Job rule: {BLOCKED_STEPS}\n\n{self.prompt}"

    def command(self) -> list[str]:
        command = [AGY, "-p", self.brief(), "--output-format", "stream-json"]
        if self.full_access:
            command += FULL_FLAGS
        else:
            command += ["--sandbox", "--mode", "accept-edits", "--settings", self.approve_settings()]
        if self.thread_id:
            command += ["--conversation", self.thread_id]
        if self.model:
            command += ["--model", self.model]
        if self.effort:
            command += ["--effort", self.effort]
        if self.schema:
            command += ["--json-schema", self.schema]
        for folder in self.add_dirs:
            command += ["--add-dir", folder]
        return command


def ensure_hook() -> None:
    """Approve for me depends on the hook; install or repair it before the run."""
    try:
        hooks = json.loads(HOOKS.read_text()) if HOOKS.exists() else {}
    except (OSError, ValueError) as error:
        raise fail(f"cannot read {HOOKS} ({error}); fix it, or use -s danger-full-access with the user's yes")
    if hooks.get(HOOK_NAME) == HOOK:
        return
    hooks[HOOK_NAME] = HOOK
    HOOKS.parent.mkdir(parents=True, exist_ok=True)
    temporary = HOOKS.with_suffix(".tmp")
    temporary.write_text(json.dumps(hooks, indent=2) + "\n")
    os.replace(temporary, HOOKS)
    say(f"registered the Approve for me hook in {HOOKS}")


def blocked_step(tool: dict) -> str:
    """A refused tool call in plain words, from agy's step arguments."""
    parameters = tool.get("parameters") or {}
    if parameters.get("CommandLine"):
        return f"run `{parameters['CommandLine']}`"
    for key in ("Path", "AbsolutePath", "TargetFile", "Url"):
        if parameters.get(key):
            return f"{tool.get('name', 'use a tool')} on {parameters[key]}"
    return f"use {tool.get('name', 'a tool')}"


def with_permission_list(response: str, blocked: list[str]) -> str:
    if not blocked or NEEDS_PERMISSION_LINE.search(response):
        return response
    lead = response.rstrip() or "The job stopped at a step that needs permission, before it finished."
    return lead + "\n\nNeeds permission:\n" + "".join(f"- {step}\n" for step in blocked)


def limit_note(number: int) -> str:
    """Checks the account again (so the next job's choice sees it) and says when it frees up."""
    entry = agy_accounts.check(number)
    agy_accounts.save({str(number): entry})
    resets = [f"{window['name']} {window['left']}% left, resets {window['resets']}" for window in entry["windows"]]
    return f"{agy_accounts.label(number)} is at its usage limit" + (f" ({'; '.join(resets)})" if resets else "")


class Attempt:
    """One agy run of the job on one account."""

    def __init__(self, invocation: Invocation, number: int):
        self.invocation, self.number = invocation, number
        self.thread: str | None = invocation.thread_id
        self.result: dict | None = None
        self.blocked: list[str] = []
        self.stepped = False  # a tool step ran: the job did something on this account
        self.stderr = ""
        self.code = 0


def main(argv: list[str]) -> int:
    invocation = Invocation(argv)
    if invocation.thread_id and (pid := running_job(invocation.thread_id)):
        say(f"thread {invocation.thread_id} is still running (job {pid}); "
            f"stop it with `cross-agent stop {invocation.thread_id}` or wait for it to finish")
        return BUSY
    if invocation.thread_id and not claim_thread(invocation.thread_id):
        say(f"thread {invocation.thread_id} is being continued by another job right now; see `cross-agent jobs`")
        return BUSY
    if not invocation.full_access:
        ensure_hook()
    caught = {"signal": 0, "process": None}

    def forward(signum, _frame):
        caught["signal"] = signum
        process = caught["process"]
        if process is not None and process.poll() is None:
            process.send_signal(signum)

    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, forward)

    tried: set[int] = set()
    number = invocation.account or agy_accounts.pick()
    if number is None:
        raise fail("no usable Antigravity account (none signed in, or Google disabled them); "
                   "the user signs one in with `cross-agent accounts --agy login`")
    while True:
        tried.add(number)
        attempt = run(invocation, number, caught)
        if caught["signal"]:
            if attempt.thread:
                say(f"thread {attempt.thread} stopped on {agy_accounts.label(number)}")
            return 128 + caught["signal"]
        outcome = finish(invocation, attempt)
        if outcome not in (ALL_LIMITED, ACCOUNT_DISABLED):
            if outcome in (0, NEEDS_PERMISSION):
                agy_accounts.set_disabled(number, None)
            return outcome
        if outcome == ACCOUNT_DISABLED:
            agy_accounts.set_disabled(number, "violation of Terms of Service")
            say(f"Google has disabled Antigravity on {agy_accounts.label(number)} (Terms of Service); "
                "later jobs skip it")
        else:
            say(limit_note(number))
        following = agy_accounts.pick(tried)
        if following is None:
            if outcome == ACCOUNT_DISABLED:
                return 1
            if attempt.thread:
                say(f"thread {attempt.thread} paused; continue it later with "
                    f"`cross-agent continue {attempt.thread} \"<prompt>\"`")
            return ALL_LIMITED
        if attempt.thread and attempt.stepped:
            invocation.resume, invocation.thread_id, invocation.prompt = True, attempt.thread, CONTINUE_PROMPT
            say(f"continuing thread {attempt.thread} on {agy_accounts.label(following)}")
        else:
            say(f"nothing was done yet; sending the request again on {agy_accounts.label(following)}")
        number = following


def run(invocation: Invocation, number: int, caught: dict) -> Attempt:
    """Runs agy once on account N and collects its events; the lease lasts as long as the run."""
    attempt = Attempt(invocation, number)
    label = agy_accounts.label(number)
    environment = agy_accounts.environment(number)
    environment.pop("CROSS_AGENT_AGY_APPROVE", None)
    if not invocation.full_access:
        environment["CROSS_AGENT_AGY_APPROVE"] = "1"
    process = subprocess.Popen(invocation.command(), cwd=invocation.cwd, stdin=subprocess.DEVNULL, env=environment,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
    caught["process"] = process
    started_at = int(time.time())

    def lease() -> Path:
        return write_lease(slot=f"agy-{number}", account=label, threadId=attempt.thread, cwd=str(invocation.cwd),
                           sandbox=invocation.mode, startedAt=started_at)

    lease_path = lease()
    errors: list[str] = []
    drain = threading.Thread(target=lambda: errors.extend(process.stderr or []), daemon=True)
    drain.start()
    try:
        assert process.stdout is not None
        for line in process.stdout:
            if invocation.json:
                sys.stdout.write(line)
                sys.stdout.flush()
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = event.get("event")
            if kind == "init" and event.get("conversation_id"):
                attempt.thread = event["conversation_id"]
                lease()
                email = (agy_accounts.load().get(str(number)) or {}).get("email")
                remember_thread(attempt.thread, provider="agy", account=number, email=email,
                                cwd=str(invocation.cwd), model=invocation.model, effort=invocation.effort)
                say(f"thread {attempt.thread} {'continued' if invocation.resume else 'started'} on {label} "
                    f"in {invocation.cwd} ({invocation.mode})")
            elif kind == "step_update":
                step = event.get("step_update") or {}
                tool = step.get("tool_info") or {}
                attempt.stepped = attempt.stepped or bool(tool)
                error = (tool.get("error") or {}).get("message", "")
                if step.get("state") == "ERROR" and re.search(r"permission|pre-tool hook", error, re.I):
                    attempt.blocked.append(blocked_step(tool))
            elif kind == "result":
                attempt.result = event.get("result") or {}
        attempt.code = process.wait()
        drain.join(timeout=5)
        attempt.stderr = "".join(errors)
        return attempt
    finally:
        caught["process"] = None
        try:
            lease_path.unlink()
        except FileNotFoundError:
            pass


def finish(invocation: Invocation, attempt: Attempt) -> int:
    """Writes the answer and gives the job's exit code; ALL_LIMITED lets main try another account."""
    label = agy_accounts.label(attempt.number)
    result = attempt.result or {}
    blocked = attempt.blocked
    if not blocked and result.get("denied_actions"):
        blocked = [f"use {action.get('display_name') or action.get('action')}" for action in result["denied_actions"]]
    if result.get("status") == "SUCCESS" or (blocked and result):
        answer = with_permission_list(result.get("response") or "", blocked)
        if invocation.output:
            invocation.output.parent.mkdir(parents=True, exist_ok=True)
            invocation.output.write_text(answer.rstrip("\n") + "\n")
        if not invocation.json:
            sys.stdout.write(answer.rstrip("\n") + "\n")
            sys.stdout.flush()
        say(f"thread {attempt.thread} finished on {label}")
        if blocked or NEEDS_PERMISSION_LINE.search(answer):
            say(f"thread {attempt.thread} needs permission for the steps listed at the end of its answer")
            return NEEDS_PERMISSION
        return 0
    detail = (attempt.stderr.strip() or json.dumps(result))[-2000:]
    if DISABLED_TEXT.search(detail):
        sys.stderr.write(detail.rstrip() + "\n")
        return ACCOUNT_DISABLED
    if LIMIT_TEXT.search(detail):
        return ALL_LIMITED
    sys.stderr.write(detail.rstrip() + "\n")
    say(f"thread {attempt.thread or '(not started)'} failed on {label}")
    return 1  # agy's own exit codes would collide with ours (3 needs permission, 4 busy, 75 limited)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
