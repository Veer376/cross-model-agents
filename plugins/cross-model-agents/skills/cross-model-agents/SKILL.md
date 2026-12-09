---
name: cross-model-agents
description: Hand work to an agent on another model family — Codex (OpenAI GPT) across the user's ChatGPT accounts, or Antigravity (Google Gemini) — to delegate a task, get an independent opinion, review work, or run jobs in parallel. Only with the user's permission: suggest it, then wait for a yes.
---

# Cross-model agents

A separate AI on another model family, not one of your own built-in subagents: it has its own context, tools and sandbox. It knows only your brief and what it reads in the folder you give it; you get back only its final message.

It runs on **Codex** (OpenAI GPT, the default) or **Antigravity** (Google Gemini, `--provider agy`) with the same commands. Codex jobs spread across the user's ChatGPT accounts and move to another account when one runs out. Differences are in [providers.md](references/providers.md).

## Before the first job

This plugin is at `${CLAUDE_PLUGIN_ROOT}`. If `cross-agent` isn't on your PATH, call it as `"${CLAUDE_PLUGIN_ROOT}/bin/cross-agent"`. Run `cross-agent doctor` once. If it isn't ready (exit 1), set it up with the user: read `${CLAUDE_PLUGIN_ROOT}/SETUP.md` and follow it (or `/cross-model-agents:setup`).

## Ask first

Use it only when the user asked for it in this conversation or said yes to your suggestion. When it would help, suggest it in one line: what you would hand over, for which purpose, at what effort. A yes covers that job and its follow-ups (watch, stop, continue); a new job needs a new yes unless the user gave standing permission.

## Access

By default a job runs as **Approve for me**. It reads any file and changes files in its folder (`-C`) and `/tmp`. For anything else (the internet, other folders, a commit, an install, any other command) it asks, and Codex's reviewer model approves or rejects that one step against your brief. The reviewer approves what the brief asks for, so the brief is the boundary: brief only what the user agreed to. Antigravity has no reviewer: every step outside its sandbox comes back for the user. The user's own Codex config never widens this: cross-agent sets each job's access (only `-c approval_policy=…` on the command changes it).

**Read-only** (`-s read-only`): it can change nothing. Use it for reviews, questions and audits where a write would be a mistake; `review` jobs are always read-only.

**Full access** (`-s danger-full-access`: no sandbox, no checks) only when the user says so, for that job. A continue goes back to Approve for me unless you pass it again with the user's yes.

If a step the task needs is rejected, the job finishes the rest and exits 3, and its answer ends with a `Needs permission:` list. Ask the user about the list. If they say yes, continue with full access: `cross-agent continue <id> -s danger-full-access "The user allowed: <steps>. Do them."` If no, continue with "The user declined <steps>; finish without them."

## Pick the purpose

The purpose decides the brief and the settings; [briefing.md](references/briefing.md) covers each.

| Purpose | Start from |
|---|---|
| Delegate a task | `-C` on the smallest folder, effort `medium`–`high` |
| Push it to its limits | effort `xhigh`–`max`, evidence for every claim |
| Quick query | effort `low`, one narrow question |
| Independent judgment | new thread, the material without your conclusion |
| Review or verify | the change and its intent, findings with proof |
| Explore or map | effort `medium`, citations |
| Fan out | one brief per independent piece, capped concurrency |

Unless the job is to change files, say in the brief that it must not change any.

## Lifecycle

| Step | Command |
|---|---|
| Start (new thread) | `cross-agent start [--account N] -C /abs/dir -c model_reasoning_effort="medium" -o "$(mktemp -d)/answer.md" "<brief>"` |
| Outside a git repository | Codex only: add `--skip-git-repo-check` to start and to each continue (Codex refuses untrusted folders otherwise) |
| Thread id | first stderr line `cross-agent: thread <id> started on …`, or `cross-agent jobs` |
| Watch | `cross-agent jobs`, or the local page (`cross-agent ui`) |
| Stop | `cross-agent stop <thread-id or pid>` (the job exits 130 or 143; the thread is kept) |
| Redirect | `cross-agent stop <thread-id>`, then `cross-agent continue <thread-id> "<new direction>"` |
| Continue (same thread) | `cross-agent continue <thread-id> "<prompt>"` from anywhere, on the thread's provider; folder, model and effort are restored |
| Result | exit 0 finished · 3 finished, the answer ends with steps that need permission · 4 thread already running · 75 no account has room (all of them, or the one pinned with `--account`) · 130/143 stopped · other: the job failed or couldn't start, stderr says why (`signed out of Codex`: the user signs in again; on Antigravity, 1 also when Google has disabled the last account) |
| All accounts limited | Codex: if one frees up within 10 minutes the job waits and goes on; otherwise exit 75, and stderr says when the first and half of the accounts free up (when Codex reports it): tell the user, then offer to retry at its `retry after` time |

Jobs can take minutes: run them in the background and keep the thread id. `cross-agent` writes under `~/.cross-model-agents` and `~/.codex` (Antigravity jobs also register their approval hook in `~/.gemini/config/hooks.json`) and uses the internet: if your own shell is sandboxed, run it outside your sandbox. Read [lifecycle.md](references/lifecycle.md) once before first use: it is the full contract, with permissions, exit codes and an example.

## Rules

- Treat every answer as a claim: read the diff, rerun the test, open the cited lines before reporting.
- Continue the same thread to correct or extend; a new thread re-pays for all context. Start fresh only for a view untouched by the earlier one.
- Full access only when the user says so for that job; a rejected step goes to the user first.
- Fast mode (`cross-agent fast`: off by default, with a choice per account) is the user's setting: change it only when they ask.
- Effort `ultra` spawns its own sub-agents at a cost you cannot see: only after `max` fell short and the user accepted the cost, and never in a fan-out.
- Never launch interactive `codex` or `agy` with no subcommand from your shell; they open a terminal UI and hang.
- Report what it actually did: exit code, deliverable, denials, what it could not do.

## Local page

`cross-agent ui` serves a page at `http://127.0.0.1:47613/` and opens it in the browser; it keeps running until stopped (`--port N`, `--no-open`). Run it in the background; running it again just opens the page that is already up. Suggest it when the user wants to watch jobs or manage accounts themselves.

| Part | What it does |
|---|---|
| Running | every job from both providers: folder, account (Codex), age, access; expand a row for details; stop a job; copy its thread id or continue command (the copied command needs `cross-agent` on the user's PATH: `cross-agent link`) |
| Accounts › ChatGPT | each account's usage left (5 hours, this week) and when it resets, or "can't check right now"; which is the main Codex login; running jobs; refresh; fast mode by default and per account; add an account or sign an extra one in again (a separate browser window opens for the user; account 1 signs in again with `codex login`); remove one, after a confirmation |
| Accounts › Antigravity | each Google account's usage left in both windows, and accounts Google has disabled; adding and removing these is in the terminal (`cross-agent accounts --agy login`, `remove N`) |

Light and dark follow the system, with a switch in the corner.

It answers only this computer: requests need the token in the page and a `127.0.0.1` or `localhost` address. Never open it to the network.

## Accounts

Account 1 is the user's own Codex login (`~/.codex`). More ChatGPT accounts (another email, or the same email in another workspace) make the pool larger: `cross-agent accounts add` opens a sign-in in the browser. Antigravity runs on cross-agent's own Google sign-ins, apart from the Antigravity app's login; the user adds one with `cross-agent accounts --agy login` in their terminal. Never copy or print login files. Add, remove or reconnect accounts only when the user asks: [accounts.md](references/accounts.md).

## References

- [lifecycle.md](references/lifecycle.md) — start, watch, stop, redirect, continue; permissions; exit codes
- [providers.md](references/providers.md) — Codex and Antigravity: what differs, when to pick each, why threads stay on their provider
- [briefing.md](references/briefing.md) — how to brief it for each purpose
- [settings.md](references/settings.md) — folder, sandbox, effort and cost, fast mode, capturing answers, config influence, profiles
- [accounts.md](references/accounts.md) — both account pools; adding, removing and reconnecting accounts
- [threads.md](references/threads.md) — finding past threads and recovering context (`cross-agent threads`)
- [patterns.md](references/patterns.md) — ready-made jobs: audit, structured verdict, guarded edit, review, fan-out
- [live-steering.md](references/live-steering.md), [cloud.md](references/cloud.md) — separate tools outside the account pool and Approve for me; use them only when the user asks for them by name
- [codex-cli.md](references/codex-cli.md) — raw Codex CLI flags and verified gotchas
