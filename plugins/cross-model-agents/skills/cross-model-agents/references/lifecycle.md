# Lifecycle: a job end to end

One command, `cross-agent`, covers a job's whole life. A job is one run of the agent; a thread is its conversation, which survives the job and can be continued by later jobs.

```
ask the user ─► start ─► (watch) ─► result
                  │         │
                  │         └─► stop ─► continue with new direction (= redirect)
                  └─► thread id ─────► continue later, from any folder
```

## 1. Ask first

Use it only when the user asked for it in this conversation or said yes to your suggestion. Suggest it in one line: what you would hand over, for which purpose, at what effort. A yes covers that job and its follow-ups (watch, stop, continue). A new job needs a new yes unless the user gave standing permission. Full access needs the user to say so for that job (section 8).

## 2. Start

```bash
cross-agent start -C /abs/project -c model_reasoning_effort="medium" -o "$(mktemp -d)/answer.md" "<brief>"
```

| Flag | Meaning | If omitted |
|---|---|---|
| `--provider agy` | run on Antigravity instead of Codex ([providers.md](providers.md)) | Codex |
| `-C /abs/dir` | folder it works in | the current folder |
| `-s danger-full-access` | full access, only when the user says so (section 8) | Approve for me |
| `-c model_reasoning_effort="…"` | `low` … `max` | the user's config (may be slow and costly) |
| `-o <file>` | write the final message to a file | the final message goes to stdout |
| `--output-schema <file>` | force a JSON answer of that shape | free text |
| `--json` | stream events to stdout; a failure is held back until the job knows it will not continue on another account | final message only |
| `--account N` | start on that account ([accounts.md](accounts.md)); on Codex, right after the verb | the account with the most usage left |
| `--skip-git-repo-check` | needed outside a git repository (Codex only; also on `continue`) | Codex refuses an untrusted folder |

Every `cross-agent start` starts a new thread; `cross-agent continue` continues an existing one.

The `cross-agent` command itself writes under `~/.cross-model-agents` and `~/.codex` and uses the internet. If your own shell runs in a sandbox, run `cross-agent` outside it with your own approval; otherwise it fails before a thread exists. That is separate from the job's own access (section 8).

Run it in the foreground to wait for the answer, or in the background to keep working. In the background, send the answer to a file with `-o`, and stderr plus the exit code to a log that any later command can read:

```bash
job=$(mktemp -d)
{ cross-agent start -C /abs/dir -c model_reasoning_effort="medium" \
    -o "$job/answer.md" "<brief>" 2> "$job/log"
  echo "exit $?" >> "$job/log"; } &
```

- The thread id is in the first line, `cross-agent: thread <id> started on …`, once the thread exists.
- The job has ended when the log's last line is `exit <code>`; then read the answer.
- A log that ends in `exit` with no `started` line failed before a thread existed; the lines above say why.
- If your own tool runs commands in the background and reports their exit code, use it instead of `&`.

`cross-agent jobs` lists every running job; find yours by its thread id. stderr lines, all prefixed `cross-agent:`:

| Line | When |
|---|---|
| `thread <id> started on <account> in <folder> (approve for me)` | the thread exists (a continue says `continued`; full access says `full access`) |
| `<account> reached its usage limit; continuing thread <id> on <account>` | the job moved to another account |
| `thread <id> finished on <account>` | done (or `stopped`, `failed`) |
| `thread <id> needs permission for the steps listed at the end of its answer` | last line when a step stayed blocked (exit 3) |
| `every pooled account is at its usage limit; waiting for one until <time>` | an account frees up within 10 minutes: the job waits, then goes on (`cross-agent jobs` shows it as waiting; `cross-agent stop` ends it) |
| `every pooled account is at its usage limit`, then when the first and half of the accounts free up, and `retry after <ISO time> …` with the command to run | every Codex account is limited (exit 75) |
| `thread <id> paused; it keeps everything done so far` | the thread waits for that retry |

`<account>` is `email (workspace)` on Codex and `email (Antigravity)` on agy. Keep the thread id; everything after this uses it.

## 3. Watch

```bash
cross-agent jobs            # thread, account, folder, access, minutes, pid of every running job
cross-agent jobs --json
```

A job that is no longer listed has ended. For step-by-step progress, start with `--json` redirected to a file and read the file. The local page (`cross-agent ui`) shows the same jobs and can stop them.

## 4. Result

| Exit | Meaning | What to do |
|---|---|---|
| 0 | finished | read the answer, then verify it |
| 3 | finished, but the reviewer rejected steps it needed | ask the user, then continue (section 8) |
| 4 | that thread is already running in another job | wait, or `cross-agent stop` it first |
| 75 | no account has room: every account, or the one pinned with `--account … --no-swap` | tell the user when the first and half the accounts free up, and offer to retry at the `retry after` time (section 9) |
| 130 / 143 | stopped (Ctrl-C, `cross-agent stop`, or terminated) | continue the thread when ready |
| other | the job failed or couldn't start | stderr says why: the provider's own error, or `signed out of Codex` with the sign-in step for the user |

Once a thread exists, stderr names its outcome: `cross-agent: thread <id> finished | stopped | failed on <account>`, followed by the `needs permission` line for exit 3, or `paused` when every account is limited. A job that fails before a thread exists prints only the error.

## 5. Stop

```bash
cross-agent stop <thread-id>
```

Also takes a job's pid (from `cross-agent jobs`) for a job whose thread doesn't exist yet. Works like Ctrl-C: the turn ends, the job exits 130 (143 if it had to be terminated), and the thread stays intact. `stop` itself exits 0 when it stopped the job; if no job is running that thread, it says `no running job for <id>` and exits 1.

Files it already changed stay changed; check `git status` and `git diff` in its folder to see them. A command that was running when it stopped may run again when the thread continues.

## 6. Redirect

To change course while a job runs, stop it and continue with the new direction:

```bash
cross-agent stop <thread-id>
cross-agent continue <thread-id> "Change of plan: …"
```

The thread keeps everything it learned.

## 7. Continue

```bash
cross-agent continue <thread-id> "<next instruction>"
```

From any folder, with no other flags, the job continues where the thread was: the same folder, model and effort, as Approve for me. If that folder no longer exists it refuses; pass `-C` with the folder to use. Full access is never carried over; pass `-s danger-full-access` again only with the user's yes. `-o` and `--output-schema` belong to the job they were given to; pass them again if this job's answer should go to a file. Pass any other flag only to change it; outside a git repository, Codex also needs `--skip-git-repo-check` again. One thread runs in one job at a time. If every account is limited (exit 75), continue later with the same command.

## 8. Permissions

A job cannot ask the user while it runs, so a reviewer model stands in for the user.

| | Approve for me (the default) | Read-only | Full access |
|---|---|---|---|
| How | no flag | `-s read-only` | `-s danger-full-access` |
| Without asking | read any file; change files in the `-C` folder and `/tmp` | read any file | anything |
| Anything else (internet, other folders, commits, installs, other commands) | the agent asks; the reviewer approves or rejects that step against the brief; an approved step runs outside the sandbox | refused | allowed, unchecked |
| When | most jobs | reviews, questions, audits; `review` jobs always | only when the user says so, for that job |

The user's own Codex config doesn't change this table: cross-agent sets each job's sandbox and approvals itself. Read-only and full-access jobs run with approvals off, so nothing escalates. Only `-c approval_policy=…` or `-c approvals_reviewer=…` on the command changes it for that job.

The reviewer approves what the brief asks for, even a risky command, so the brief is the boundary: brief only what the user agreed to. Never add `--dangerously-bypass-approvals-and-sandbox`.

Antigravity has no reviewer: every step outside its sandbox is refused and comes back in the list below ([providers.md](providers.md)).

### When the reviewer rejects a step

The agent does not work around it. It finishes everything else, ends its answer with the steps it still needs, and the job exits 3:

```
Needs permission:
- <what it would do, in plain words>: <why the task needs it>
```

1. Ask the user once for the whole list, in their terms: what each step would do and why.
2. If they say yes, continue the thread with full access for that job:

   ```bash
   cross-agent continue <thread-id> -s danger-full-access "The user allowed: <steps>. Do them, then finish."
   ```

   The next continue is Approve for me again.
3. If they say no, continue with `"The user declined <steps>; finish without them."`, or leave the thread.

## 9. Accounts and limits

Every Codex job runs on the account with the most usage left and moves to another account mid-thread if one hits its limit; the caller does not need to do anything. stderr notes each move.

When every Codex account is limited and one frees up within 10 minutes, the job waits for it and goes on by itself: the answer just comes later. Otherwise the job exits 75 and stderr gives the times: when the first account frees up, when half of them have, and a `retry after <ISO time>` line with the exact command (`cross-agent continue <id> "<prompt>"`, or the same command again when no thread was created). Tell the user both times, then offer to try again at the retry time yourself: a scheduled wakeup or timer if you have one, otherwise a reminder for the user. One free account is enough to continue. Antigravity moves between its accounts the same way but does not wait: when none is left it exits 75 with each account's reset times, or 1 when the last account was disabled by Google.

See [accounts.md](accounts.md) for the pool and for adding or removing accounts.

## 10. Finding past work

`cross-agent threads` lists and searches past Codex threads and recovers context from a Codex Desktop Session or Thread id; see [threads.md](threads.md).

## Example

```bash
dir=$(mktemp -d)
cross-agent start -C /abs/app -c model_reasoning_effort="high" -o "$dir/fix.md" \
  "Fix the failing login test. Done means: npm test passes. Report what you changed." &
# stderr: cross-agent: thread 0199… started on a@example.com (Personal) in /abs/app (approve for me)
cross-agent jobs                                # still running
cross-agent stop 0199…                          # it went the wrong way
cross-agent continue 0199… "Leave the session code alone; the bug is in the token parser."
# exit 0 → read "$dir/fix.md", then read the diff and run the test yourself
```
