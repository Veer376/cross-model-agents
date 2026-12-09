# Setting up cross-model-agents

For the agent doing the setup. Walk the user through it one step at a time: run every check yourself, and ask the user only for what needs them (installing something, signing in). Keep each message short and end it with the one thing they need to do.

`CA` below means the command: `cross-agent` when it is on your PATH, otherwise the full path to `bin/cross-agent` in this plugin (the setup skill gives it to you; from a clone it is `<repo>/plugins/cross-model-agents/bin/cross-agent`).

Never run interactive commands yourself (`codex login`, `agy`, `CA accounts --agy login`, installers that ask questions): ask the user to run them in their own terminal, and wait for them to say it's done. After anything is installed, it may only be on the PATH of a new terminal; if a check still can't find it, ask the user to open a new terminal, or restart Claude Code.

## 0. Before anything: Python

`CA` is a Python 3.9+ script with no packages to install. If `python3 --version` fails or is older than 3.9:

- macOS: `xcode-select --install` (gives `/usr/bin/python3`), or python.org, or `brew install python`.
- Linux: the distro's package, e.g. `sudo apt install python3` or `sudo dnf install python3`.

## 1. Check what is there

Run `CA doctor --json` (about 10 seconds: it asks Codex for each account's usage). Each check has a `state`:

- `ok`: fine.
- `missing`: blocks Codex jobs; fix it in step 2.
- `warn`: works, with a caveat in `detail` and a step in `next`; mention it.
- `optional`: an extra the user may want; offer it in step 4.

`ready: true` means Codex jobs can run: go to step 3.

## 2. Fix what is missing, in this order

Ask before installing anything. Run `CA doctor` again after each fix until it says ready.

| Check | What to do |
|---|---|
| `python` | Step 0. |
| `codex` | The Codex CLI: `curl -fsSL https://chatgpt.com/codex/install.sh \| sh`, or `brew install --cask codex`, or `npm install -g @openai/codex` (needs Node.js 18+). Then a new terminal, and `codex --version`. |
| `login`, no login | The user runs `codex login` in their terminal and signs in with ChatGPT (a ChatGPT plan includes Codex). On a machine with no browser: `codex login --device-auth`. |
| `login`, API key | An API-key login can't be pooled: the user runs `codex login` and picks Sign in with ChatGPT. |
| `login`, keychain | Their Codex keeps its login in the system keychain. Ask before editing their config: add `cli_auth_credentials_store = "file"` to `~/.codex/config.toml`, then they run `codex login` again. |
| `login`, expired | The user runs `codex login` again. |

## 3. Show it working

1. Start the local page in the background: `CA ui`. It prints `page running at http://127.0.0.1:<port>/` and opens the browser; give the user the address it printed. The page shows running jobs, every account's usage left and when it resets, fast mode, and Add / Sign in again / Remove account.
2. With the user's yes, run one small read-only job so they see the round trip, in a folder they choose:
   `CA start -s read-only --skip-git-repo-check -C "<folder>" -c model_reasoning_effort="low" "List the top-level files here and say in one line what this project is."`
   `-s read-only` means it cannot change anything. The job appears on the page while it runs. Report the exit code and the answer.

## 4. Optional parts: offer them, don't push

- **More ChatGPT accounts.** Each extra account (another email, or the same email in another workspace) adds its own usage limits, and jobs move to the next account when one runs out. The user runs `CA accounts add` in their terminal, or clicks **Add account** on the page. A separate browser window opens, and they sign in there. Repeat for each account. Using several accounts must follow OpenAI's terms for their plans; all accounts share one thread store, so use only accounts that are all theirs.
- **Antigravity (Gemini).** A second model family. The user installs the CLI: `curl -fsSL https://antigravity.google/cli/install.sh | bash` (into `~/.local/bin/agy`). Then they sign in for cross-agent in their terminal: `CA accounts --agy login`, pick Google OAuth, sign in, paste the code the browser shows, and quit with `/exit`. This login is cross-agent's own, in its own file: the login the Antigravity app and plain `agy` share is never used, and signing out there doesn't delete it. `CA doctor` then shows the account. More Google accounts: run `CA accounts --agy login` again.
- **The command in their own terminal.** `CA link` writes `~/.local/bin/cross-agent`. If `~/.local/bin` isn't on their PATH, it prints the line to add to their shell profile. Inside Claude Code the plugin already puts `cross-agent` on your PATH (from the next session after install).

## 5. Tell the user what they now have

Say it in a few lines, in plain words:

- You can ask me to hand work to Codex (GPT) or Gemini: "get a second opinion from Codex on this", "have Gemini review this diff", "split this into three jobs and run them in parallel".
- I ask before starting a job. Jobs run in a sandbox: they change files only in their folder. On Codex, other steps go to a reviewer that checks them against my brief; on Gemini they come back to you. Full access only when you say so.
- Jobs spread across your ChatGPT accounts and move to the next one when one runs out. If all of them are out, a job waits up to 10 minutes; otherwise I'll tell you when they free up and can retry then.
- Watch and stop jobs, and manage accounts, on the local page (`cross-agent ui`). Fast mode is off by default; switch it on there.

## Where things live

| What | Where |
|---|---|
| State, jobs, settings | `~/.cross-model-agents/` (move with `CROSS_AGENT_HOME`) |
| Account 1 | the user's own `~/.codex` login (or `$CODEX_HOME`) |
| Extra Codex logins | `~/.cross-model-agents/codex/homes/<N>/auth.json`, private files; never copied |
| Threads | Codex's own store in `~/.codex` (`sessions/`, and its database in `$CODEX_SQLITE_HOME` or `~/.codex`), shared by every account |
| Antigravity logins | `~/.cross-model-agents/agy/<N>/`, one folder each, apart from the Antigravity app's login |
| Antigravity approval hook | `cross-agent-approve-for-me` in `~/.gemini/config/hooks.json`, added by the first Antigravity job |

Tool overrides: `CROSS_AGENT_CODEX` and `CROSS_AGENT_AGY` (binary paths), `CROSS_AGENT_SHORT_WAIT` (seconds a job waits for an account; default 600).

## Removing it

1. Stop running jobs (`CA jobs`, then `CA stop <id>`), the local page (`pkill -f "cross-agent ui"`) and any `cross-agent live` server (`CA live server-stop`).
2. `CA accounts remove N` for each extra account, and `CA accounts --agy remove N` for each Google account.
3. `/plugin uninstall cross-model-agents`.
4. Delete `~/.cross-model-agents` (or the `CROSS_AGENT_HOME` folder) and `~/.local/bin/cross-agent` if linked.
5. If Antigravity jobs ran, delete the `cross-agent-approve-for-me` entry from `~/.gemini/config/hooks.json`.

The user's own `~/.codex` login and settings stay as they are; threads that jobs created stay in `~/.codex` like any Codex thread.

## When something fails

| Symptom | Fix |
|---|---|
| `Not inside a trusted directory` | add `--skip-git-repo-check`, or run in a git repository |
| exit 75 | no account has room; stderr says when the first frees up. Offer to retry then |
| `signed out of Codex` | account 1: the user runs `codex login`; account N: `CA accounts reconnect N` (or **Sign in again** on the page) |
| doctor: `couldn't check its usage` | usually the network; jobs still run. Check again later |
| `cross-agent: command not found` in a terminal | `CA link`, and add `~/.local/bin` to PATH |
| the page says it can't reach the server | `CA ui` stopped; start it again |
| `this install moved` from the linked command | the plugin updated: run `CA link` again |
