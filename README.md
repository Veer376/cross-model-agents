<p align="center">
  <img src="docs/assets/handoff.gif" width="280" alt="Illustration: a task moves to the next account when one runs out"><br>
  <sub>Illustration</sub>
</p>

<h1 align="center">Cross-model agents</h1>

<p align="center">
  <b>Claude, with GPT and Gemini on call.</b><br>
  A Claude Code plugin that hands work to Codex (OpenAI GPT) and Antigravity (Google Gemini) agents,<br>
  spread across every account you have, and moves on when one runs out.
</p>

<p align="center"><a href="https://veer376.github.io/cross-model-agents/">Website</a> · <a href="#install">Install</a> · <a href="#how-it-works">How it works</a> · <a href="plugins/cross-model-agents/SETUP.md">Setup guide</a></p>

---

## Install

In Claude Code:

```
/plugin marketplace add Veer376/cross-model-agents
/plugin install cross-model-agents@cross-model-agents
```

Then say **"set up cross-model-agents"** (or run `/cross-model-agents:setup`). Claude checks what you have, tells you what's missing, opens the local page and runs a first small job with you.

<details>
<summary>Or paste this prompt into Claude Code</summary>

```
Install the cross-model-agents plugin from https://github.com/Veer376/cross-model-agents
(run: claude plugin marketplace add Veer376/cross-model-agents, then
claude plugin install cross-model-agents@cross-model-agents), then set it up with me
by following plugins/cross-model-agents/SETUP.md from that repository.
```
</details>

## What you can ask Claude

- "Get a second opinion from Codex on this design."
- "Have Gemini review my uncommitted changes."
- "Split this refactor into three parts and run them in parallel."
- "Hand the flaky-test investigation to Codex at high effort."

Claude suggests a job, waits for your yes, writes the brief, and reads the answer back critically before reporting.

## How it works

```
Claude ──► cross-agent start "<brief>"
             │
             ├─ Codex (default)  picks the ChatGPT account with the most usage left
             │                   ├─ limit hit mid-task? the same thread continues on the next account
             │                   └─ all out? waits up to 10 min, else tells you when they free up
             └─ Antigravity      --provider agy, on your Google account(s)
             │
             ▼
           one answer back to Claude (exit code + final message)
```

- **It asks first, and runs sandboxed by default.** Claude suggests a job and waits for your yes. A Codex job runs as *Approve for me*: it changes files only in its own folder and `/tmp`; any other step (internet, other folders, installs) is approved or rejected by Codex's reviewer against the brief, and rejected steps come back to you. Antigravity has no reviewer, so those steps come back to you. Full access only when you say so, for one job. Your own Codex config never widens a job's access: cross-agent sets it for each job.
- **Accounts.** Account 1 is your own Codex login (`~/.codex`). Add more with `cross-agent accounts add`; each signs in through the browser and keeps its own private login file. Threads live in one shared store (`~/.codex/sessions`), so any account can continue any thread.
- **A local page.** `cross-agent ui` opens <http://127.0.0.1:47613/>: running jobs (stop one, copy its continue command), the usage left on every account and when it resets, fast mode, add, reconnect and remove accounts, light and dark. It answers only your computer.

<p align="center"><img src="docs/assets/page-light.png" width="560" alt="The local page with running jobs and account usage"></p>

## Requirements

| | |
|---|---|
| Claude Code | to install the plugin (the `cross-agent` command also works on its own) |
| Python 3.9+ | macOS or Linux; standard library only, nothing to `pip install` |
| [Codex CLI](https://github.com/openai/codex) | `curl -fsSL https://chatgpt.com/codex/install.sh \| sh` (or `brew install --cask codex`, or `npm install -g @openai/codex`), signed in with a ChatGPT plan: `codex login` |
| [Antigravity CLI](https://antigravity.google/docs/cli/getting-started) | optional, for Gemini jobs: `curl -fsSL https://antigravity.google/cli/install.sh \| bash`, then `cross-agent accounts --agy login` to sign in |

`cross-agent doctor` checks all of this and says the one next step for anything missing.

## Commands

```
cross-agent start [-C dir] [-c model_reasoning_effort=high] [--provider agy] "<brief>"
cross-agent continue <thread-id> "<prompt>"
cross-agent review --uncommitted | --base main | --commit <sha> | "<instructions>"   # one of them
cross-agent jobs | stop <thread-id | pid>
cross-agent accounts [check | add | reconnect N | remove N]
cross-agent accounts --agy [check | login [N] | add | remove N]
cross-agent fast [on | off] | fast --account N on|off|default
cross-agent ui [--port N] [--no-open] | doctor [--json] | link | --version
cross-agent threads list|find|show|context      # find past Codex threads
cross-agent live start|steer|status|wait         # steer a running turn (advanced)
```

Every command takes `--help`. Claude's full guide is in [the skill](plugins/cross-model-agents/skills/cross-model-agents/SKILL.md) and its [references](plugins/cross-model-agents/skills/cross-model-agents/references/).

Exit codes: `0` done · `3` done, the answer lists steps that need your permission · `4` thread already running · `75` no account has room (every account, or the one you pinned; stderr says when they free up) · `130`/`143` stopped · anything else: failed or couldn't start, and stderr says why.

## Privacy and accounts

- Extra logins stay on your computer as private files (`0600`) and are never copied, printed or uploaded by this package. Antigravity accounts get their own login files too, apart from the login the Antigravity app uses; signing out of the app doesn't delete them. The package makes no network calls of its own; your briefs and the agents' work go to OpenAI or Google through their own CLIs, as with plain `codex` or `agy`.
- All accounts share one thread store, so any account can read and continue any thread. Use accounts that are all yours.
- Your own `~/.codex` login and settings are left as they are; jobs add threads to `~/.codex` like plain `codex`. State lives in `~/.cross-model-agents/` (move it with `CROSS_AGENT_HOME`).
- Use accounts you own, within each provider's terms for your plan. Pooling is your choice and your responsibility.

## Uninstall

```
cross-agent accounts remove N      # for each extra account (and accounts --agy remove N for each Google account)
/plugin uninstall cross-model-agents
rm -rf ~/.cross-model-agents ~/.local/bin/cross-agent      # or your CROSS_AGENT_HOME
```

First stop running jobs (`cross-agent jobs`, then `cross-agent stop …`), the local page (`pkill -f "cross-agent ui"`) and any live server (`cross-agent live server-stop`). If you ran Antigravity jobs, also delete the `cross-agent-approve-for-me` entry from `~/.gemini/config/hooks.json`.

## Layout

```
.claude-plugin/marketplace.json        the marketplace (this repo)
plugins/cross-model-agents/
  bin/cross-agent                      the command (on Claude's PATH while the plugin is on)
  lib/cross_agent/                     pure-Python modules: pool, runners, page, doctor
  skills/cross-model-agents/           the skill Claude uses, with references/
  skills/setup/                        /cross-model-agents:setup
  SETUP.md                             the guided setup Claude follows
docs/                                  the website (GitHub Pages)
tests/                                 python3 -m unittest discover -s tests
```

MIT licensed. Not affiliated with Anthropic, OpenAI or Google.
