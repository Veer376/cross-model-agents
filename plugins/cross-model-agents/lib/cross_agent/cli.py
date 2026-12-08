"""cross-agent — hand work to an agent on another model family: Codex (OpenAI GPT) on
your ChatGPT accounts (the default), or Antigravity (Google Gemini) with --provider agy.

    cross-agent start [options] "<brief>"           start a new thread
    cross-agent continue <thread-id> "<prompt>"     continue a thread, from any folder, on its provider
    cross-agent review --uncommitted | --base B | --commit SHA | "<instructions>"   (Codex, read-only;
                                                    one of them: a target or your own instructions)
    cross-agent jobs [--json]                       running jobs: thread, account, folder, access
    cross-agent stop <thread-id|pid>                end a running job like Ctrl-C; the thread is kept
    cross-agent accounts [check|add|reconnect N|remove N|--json]   Codex accounts and their usage
    cross-agent accounts --agy [check|add|remove N|login N]       Antigravity accounts
    cross-agent fast [on|off] | fast --account N on|off|default    fast mode for Codex jobs
    cross-agent ui [--port 47613] [--no-open]       a local page: jobs, accounts, fast mode
    cross-agent threads list|find|show|resolve|context    find and recover past Codex threads
    cross-agent live start|follow-up|steer|status|wait|interrupt|list|server-status|server-stop
                                                    a persistent Codex thread you can steer (advanced)
    cross-agent doctor [--json]                     check the setup and say what to do next
    cross-agent link                                put `cross-agent` on your terminal's PATH
    cross-agent --version

Options for start and continue:
    --provider codex|agy                start on Codex (default) or Antigravity
    -C /abs/dir                         folder it works in (default: the current folder)
    -c model_reasoning_effort="…"       low, medium, high, xhigh, max
    -m <model>                          a model of that provider
    -o <file>                           write the final answer to a file
    --output-schema <file>              force a JSON answer of that shape
    --json                              stream the provider's events to stdout
    -s danger-full-access               full access, only when the user says so
    --skip-git-repo-check               Codex outside a git repository (start and continue)
    --account N | --no-swap             right after the verb (before the thread id on continue):
                                        start on one account; --no-swap stays on it at its limit

A job runs as Approve for me unless -s read-only or -s danger-full-access is given; a
continue never inherits full access, and takes the thread's folder, model and
effort. A thread stays on the provider it started on. Exit codes: 0 finished,
3 finished but steps need permission (listed at the end of the answer), 4 thread
already running, 75 usage limit reached everywhere, 130/143 stopped, other: the job failed or
couldn't start (stderr says why, e.g. a signed-out account).

Routing (this file only maps verbs; the modules do the work, in this process):
    start / continue / review ──► codex_exec.main      agy_exec.main with --provider agy or an agy thread
    jobs / stop                ──► jobs.main            (both runners write the same job leases)
    accounts                   ──► pool.main            agy_accounts.main with --agy
    fast                       ──► settings.main
    ui                         ──► ui.main
    threads                    ──► threads.main         (reads Codex's session files)
    live                       ──► live.main            (a persistent Codex app server, its own daemon)
    doctor / link              ──► doctor.main
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from contract import THREAD_ID, VERSION, thread_record  # noqa: E402


def take_provider(args: list[str]) -> tuple[str | None, list[str]]:
    """--provider before the prompt; the prompt itself is never inspected."""
    rest, provider = list(args), None
    for index, arg in enumerate(rest[:-1] if rest else []):
        if arg == "--provider" and index + 1 < len(rest):
            provider = rest[index + 1]
            del rest[index:index + 2]
            break
        if arg.startswith("--provider="):
            provider = arg.split("=", 1)[1]
            del rest[index]
            break
    return provider, rest


def run_job(verb: str, args: list[str]) -> int:
    provider, args = take_provider(args)
    if provider not in (None, "codex", "agy"):
        print(f"cross-agent: unknown provider {provider!r}; use codex or agy", file=sys.stderr)
        return 2
    if verb == "continue":
        thread = next((arg for arg in args if THREAD_ID.match(arg)), "")
        owner = thread_record(thread).get("provider", "codex") if thread else None
        if provider and owner and provider != owner:
            print(f"cross-agent: thread {thread} runs on {owner}; a thread stays on the provider it started on",
                  file=sys.stderr)
            return 2
        provider = owner
    if verb == "review" and provider == "agy":
        print("cross-agent: review runs on Codex; for agy, start a job whose brief asks for a review",
              file=sys.stderr)
        return 2
    prefix = {"start": [], "continue": ["resume"], "review": ["review"]}[verb]
    if provider == "agy":
        import agy_exec
        return agy_exec.main(prefix + args)
    import codex_exec
    return codex_exec.main(prefix + args)


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help", "help") or (
            argv[0] in ("start", "continue", "review") and set(argv[1:]) & {"-h", "--help"}):
        print(__doc__.split("\nRouting")[0].rstrip())
        return 0 if argv else 2
    verb, args = argv[0], argv[1:]
    if verb in ("jobs", "stop", "accounts", "fast", "ui", "doctor", "link") and set(args) & {"-h", "--help"}:
        usage = [line for line in __doc__.split("\nRouting")[0].splitlines() if line.strip().startswith(f"cross-agent {verb}")]
        print("\n".join(usage) + "\n\nAll commands: `cross-agent --help`")
        return 0
    if verb in ("--version", "version"):
        print(f"cross-agent {VERSION}")
        return 0
    if verb in ("start", "continue", "review"):
        return run_job(verb, args)
    if verb in ("jobs", "stop"):
        import jobs
        return jobs.main([verb, *args])
    if verb == "accounts":
        if args[:1] == ["--agy"]:
            import agy_accounts
            return agy_accounts.main(args[1:])
        import pool
        return pool.main(args)
    if verb == "fast":
        import settings
        return settings.main(["fast", *args])
    if verb == "ui":
        import ui
        return ui.main(args)
    if verb == "threads":
        import threads
        return threads.main(args) or 0
    if verb == "live":
        import live
        return live.main(args)
    if verb in ("doctor", "link"):
        import doctor
        return doctor.main([verb, *args])
    print(f"cross-agent: unknown command {verb!r}; see `cross-agent --help`", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
