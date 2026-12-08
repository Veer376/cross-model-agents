# Providers

A job runs on one of two providers. Every command, exit code and the permission flow are the same on both; this page covers what differs.

| | Codex (default) | Antigravity (`--provider agy`) |
|---|---|---|
| Models | OpenAI GPT | Google Gemini (`agy models`) |
| Accounts | the user's ChatGPT accounts; moves to another at a limit, or waits up to 10 minutes for one | the user's Google accounts; moves to another at a limit, exit 75 when none is left |
| Approve for me | a reviewer model approves or rejects each step outside the sandbox | no reviewer: every step outside the sandbox comes back as exit 3 for the user |
| `--account N` | yes (right after the verb) | yes |
| `review`, fast mode, `--no-swap`, other Codex flags | yes | no; for a review, start a job whose brief asks for one |
| Effort | `-c model_reasoning_effort=…` | the same flag (the only `-c` it takes), passed as agy's `--effort` |

Antigravity jobs take `-C`, `-m`, `-c model_reasoning_effort=…`, `--account N`, `-o`, `--output-schema`, `--json`, `--add-dir` and `-s danger-full-access`; any other flag is rejected. Both account pools are in [accounts.md](accounts.md).

## When to suggest Antigravity

- The user asks for it, or for Gemini.
- An independent opinion from a different model family than the one already used.
- Every Codex account is at its limit (exit 75).

## Approve for me on Antigravity

Reads any file; edits its folder, `--add-dir` folders and `/tmp`; runs commands inside agy's sandbox, which has no internet and cannot write `.git`. A step that leaves the sandbox (the internet, a commit, another app, a command outside the sandbox) is refused; the agent finishes the rest and lists the step under `Needs permission:`. Expect exit 3 more often than on Codex: a commit or a web fetch always needs the user.

A file write outside its folders is refused by agy itself, which ends the run at that step; the runner lists it the same way.

A hook in `~/.gemini/config/hooks.json` (`cross-agent-approve-for-me`) enforces this. It acts only inside `cross-agent` jobs, and the runner registers it again before each job if it is missing or changed. The user's own agy settings are not changed.

## Threads stay on their provider

A thread cannot move between Codex and Antigravity: each stores conversations in its own format and can load only its own. `cross-agent continue` finds the thread's provider by itself.

To carry work across, start a new thread on the other provider. Give it the earlier answer and what is left; the folder already holds the files.
