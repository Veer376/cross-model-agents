# Accounts

Codex jobs run on a pool of the user's ChatGPT accounts, so delegated work does not stop at one account's usage limit. Antigravity jobs have a pool of Google accounts that works the same way. Using several accounts must follow OpenAI's and Google's terms for the user's plans; that is the user's responsibility, so mention it when they add accounts.

## Codex accounts

**Account 1** is the main Codex login in `~/.codex` (or `$CODEX_HOME`), the one plain `codex` and the Codex app use. Jobs may run on it, but it is never removed, replaced or copied here. If it expires, the user signs in again with `codex login`.

**Accounts 2, 3, …** are extra ChatGPT logins the user adds. Each lives in `~/.cross-model-agents/codex/homes/<N>/` with its own `auth.json`; every other entry there links to `~/.codex`, so all accounts share one config, one set of skills and one thread store.

An account is one email signed in to one workspace: Personal, or a team workspace. Each has its own usage limits, so one email signed in to Personal and to a team workspace is two accounts, and adding the same email and workspace again is refused. Always name an account as `email (workspace)`.

## What happens on a run

1. `cross-agent start` picks the account with the most usage left. Each account counts by its tighter window (5 hours or week); ties go to the account running fewer jobs. Usage older than five minutes is checked again first.
2. Codex runs on that account. Every account shares the same threads, so which account ran a turn does not matter to the thread.
3. If the account hits its limit mid-run, the same thread continues on the next best account with a short note telling Codex to check what was already done before repeating anything. The caller sees one job and one result.
4. If every account is limited and one frees up within 10 minutes, the job waits for it. Otherwise it exits 75 and stderr says when the first account and half of them free up ([lifecycle.md](lifecycle.md#9-accounts-and-limits)).

A step that was running when the limit hit can run again after the move. Codex is told to check first, but treat non-idempotent commands (deploys, sends, migrations) as possibly repeated.

## Account options on a job

The full job contract is in [lifecycle.md](lifecycle.md). Two options concern accounts; on Codex they go right after the verb (`cross-agent start --account 2 -C …`, `cross-agent continue --account 2 <thread> …`):

- `--account N` (or an email) picks the starting account; an email signed in to several workspaces needs the number. If that account is limited, the job starts on the best account instead.
- `--no-swap` keeps the job on one account and never waits: if the account is limited at the start the job exits 75; if it hits the limit mid-run the job fails with Codex's own error instead of moving.

Jobs also stay on one account, the same way, with `--ephemeral`, `--worktree`, or `-p` without `-s`. `--oss`, `--local-provider` and `--remote` bypass the pool and go straight to Codex.

A [live-steering](live-steering.md) thread runs on account 1 only. One that stops at a limit reports `"usageLimit": true`; continue it with `cross-agent continue <threadId> "<prompt>"` and keep using `cross-agent` for that thread, since the live server still holds the old copy in memory.

## Seeing the accounts

```bash
cross-agent accounts          # one line per account: email (workspace), usage left, age, running jobs
cross-agent accounts check    # check every account's usage now (a few seconds), then list
cross-agent accounts --json   # number, slot, email, workspace, accountID, active, running, usage
```

The plain list reads a cache and never checks; every job refreshes stale accounts before it picks. The local page (`cross-agent ui`, Accounts › ChatGPT) shows the same accounts with usage left, which one is the main Codex login, and running jobs.

## Adding an account

Only the user can sign in. Run it in the background; it waits up to seven minutes:

```bash
cross-agent accounts add
```

It runs `codex login` in a fresh private folder and opens the sign-in page in a separate, throwaway Chrome window (Chrome or Chromium). Without Chrome it opens the default browser and prints a link to open in a private window if that browser is already signed in to another account. Tell the user, as the last thing in the reply: which email to sign in with, which workspace to choose when that email has more than one, and where the sign-in page is. It prints `Account N added: email (Personal or Workspace)`; run `cross-agent accounts check` to see the workspace's name.

The user can also add, sign in again or remove an account themselves on the local page (Accounts › ChatGPT).

## Reconnecting

When an account shows "needs sign-in again" (`reauth_required` in `--json`) its login expired, and jobs skip it. Ask the user to sign in again:

```bash
cross-agent accounts reconnect N
```

It works for extra accounts only, and only with the same account: signing in as someone else changes nothing. For account 1, the user runs `codex login`.

## Removing an account

Ask first, naming the account as `email (workspace)`. Then:

```bash
cross-agent accounts remove N
```

It deletes that account's login and folder here; the user would have to sign in again to get it back. It refuses account 1 and an account with running jobs (stop them first). The account's past threads stay, because they live in the shared store.

## Antigravity accounts

Every Antigravity account is cross-agent's own sign-in, in `~/.cross-model-agents/agy/<N>/` with its own login file and shared agy settings and conversations, so any account can continue any thread. The login the Antigravity app and plain `agy` share is never used: signing out there doesn't delete these files, and removing one here leaves the app signed in.

```bash
cross-agent accounts --agy            # every account: email, usage left in both windows, when checked
cross-agent accounts --agy check      # check every account's usage now (~10 s)
cross-agent accounts --agy login     # sign in one more Google account on agy's own screen
cross-agent accounts --agy login N   # sign account N in again
cross-agent accounts --agy add       # the same as login, with the command relaying the code
cross-agent accounts --agy remove N  # sign account N out of cross-agent; its folder is set aside
```

`login` runs agy's own sign-in screen: the user picks Google OAuth, signs in on the browser page, pastes the code it shows and quits with `/exit`. `add` does the same but asks for the code itself, and waits up to seven minutes. Both must run where the user can type, such as their own terminal; the local page shows Antigravity accounts but cannot add or remove them.

A job starts on the account with the most room (or on `--account N`, a number) and moves to another at a limit, like Codex, but does not wait for one to free up. When Google disables Antigravity on an account, the job says so and later jobs skip it.

## Rules

- Never copy, print or edit login files (`auth.json`, agy's token file). They are private files (`auth.json` is 0600) and never copied between accounts: each login has exactly one copy, because a copy makes the next token renewal sign one of them out.
- Add, remove or reconnect an account only when the user asks about that account.
- Codex account 1 is the user's own login: leave it alone.

## Troubleshooting

| Symptom | Check |
|---|---|
| `the account pool is busy` | another add, remove or check is running; try again in a moment |
| one account always skipped | `cross-agent accounts check`: it may be limited, need sign-in again, or be temporarily unavailable |
| `no Codex account` | account 1 is not signed in: `codex login`, then `cross-agent doctor` |
| run fails with `model_not_found` | that account cannot use the configured model; pass `-m` with a model it supports |

Files: `~/.cross-model-agents/codex/homes/<N>/` holds each extra Codex account, `codex/usage.json` the usage cache, `agy/` the Antigravity accounts, and `runs/<pid>.json` one entry per running job. Set `CROSS_AGENT_HOME` to move the whole folder.
