# Codex Cloud

`codex cloud` runs a task on OpenAI's infrastructure instead of this machine, then brings the resulting diff back. A separate tool outside the account pool and Approve for me: it runs on account 1, the main Codex login in `~/.codex`. Use it only when the user asks for it by name, and applying its diff to local files needs its own yes. Marked **experimental** by the CLI; verified reachable in 0.147.0.

Use it when the work should not run locally: long jobs that would tie up the machine, tasks needing a clean environment, or several attempts at the same problem in parallel. For anything you want to watch, iterate on, or keep in a local thread, `cross-agent start` is the better tool.

## Subcommands

All are non-interactive when given their arguments; `codex cloud exec` without a prompt, and `codex cloud` with no subcommand (browsing environments), open a terminal UI and hang your shell.

| Command | Purpose |
|---|---|
| `codex cloud exec --env <ENV_ID> "<prompt>"` | Submit a task |
| `codex cloud list [--env <ENV_ID>] [--limit N]` | List tasks (limit 1–20) |
| `codex cloud status <TASK_ID>` | Check one task |
| `codex cloud diff <TASK_ID> [--attempt N]` | Print the unified diff |
| `codex cloud apply <TASK_ID> [--attempt N]` | Apply the diff to the working tree |

`codex apply <TASK_ID>` is the top-level shorthand for applying the latest diff as a `git apply`.

## Lifecycle

```bash
codex cloud list --limit 5                     # discover tasks and env ids
codex cloud exec --env <ENV_ID> "<task>"       # submit; returns a task id
codex cloud status <TASK_ID>                   # poll until complete
codex cloud diff <TASK_ID>                     # review BEFORE applying
codex cloud apply <TASK_ID>                    # writes to the working tree
```

`No tasks found.` with exit 0 means the account is reachable and simply has no tasks — not a failure.

`--env` is required for `exec`, and environment ids are listed by `codex cloud list` or the TUI. Ask the user for the environment rather than guessing when no task history exists to read one from.

## Best-of-N attempts

`codex cloud exec --attempts N` runs N independent attempts at the same task. `diff` and `apply` then take `--attempt N` to select one (1-based).

This multiplies cost by N. Use it for a genuinely hard problem where you intend to compare attempts and pick one — not as a default, and not as a retry mechanism for a task that failed for a fixable reason.

## Applying safely

`cloud apply` writes into the local working tree, and the diff was produced somewhere you did not watch. Treat it exactly like a patch from an outside contributor:

```bash
cd "$PROJ"
git status --porcelain          # must be clean
git switch -c codex/<task-slug>
codex cloud diff <TASK_ID>      # read it
codex cloud apply <TASK_ID>
git --no-pager diff             # confirm what actually landed
```

Never apply onto dirty state or a shared branch, and never report a cloud change as reviewed unless you read the diff.
