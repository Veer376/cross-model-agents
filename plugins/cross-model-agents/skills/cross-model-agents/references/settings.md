# Settings in detail

Every command here is `cross-agent start` on Codex; it takes the same flags as `codex exec` and runs on the pooled accounts ([accounts.md](accounts.md)). Antigravity takes only the flags in [providers.md](providers.md). Treat installed `--help` output as authoritative when it disagrees with this file; flags differ per subcommand ([codex-cli.md](codex-cli.md)).

## Preflight

```bash
cross-agent doctor          # Python, Codex CLI, account 1, extra accounts, agy, PATH; the next step for each
codex doctor --summary      # install, config, auth, sandbox, connectivity
cross-agent accounts        # accounts, usage left, running jobs
```

If `cross-agent doctor` exits 1, follow the step it prints, or `${CLAUDE_PLUGIN_ROOT}/SETUP.md`. Do not install or update `codex` or `agy` without explicit authorization. Run `codex doctor --summary` whenever a run fails for an unclear reason: it separates a broken environment from a bad invocation.

A signed-in account can still reject a model named in `~/.codex/config.toml` (`model_not_found`). Pass `-m` with a model that account supports, and verify model names against the actual account before relying on them.

## Where it works

The run uses the current shell directory unless told otherwise. Always pass `-C` with an absolute path.

- `-C` sets the folder it may change without asking; anything outside goes to the reviewer.
- Outside a git repository (or an untrusted directory) a Codex run aborts unless you add `--skip-git-repo-check`, on `start` and on `continue`. Antigravity needs no such flag and rejects it.

## Whether it may change files

Every job runs as Approve for me; full access only when the user says so. Both, and what happens to a rejected step, are in [lifecycle.md](lifecycle.md#8-permissions). (Plain `codex exec` would inherit whatever access the user's own Codex config sets, which may be full access.)

How it works, verified on Codex 0.173:

- `--approve-for-me` is Codex's own mode: the `workspace-write` sandbox plus `approval_policy="on-request"` and `approvals_reviewer="auto_review"`. The sandbox allows writing the `-C` folder, `/tmp` and `$TMPDIR`, blocks the internet and keeps `.git` read-only. The agent marks a command that needs more with a justification; the reviewer approves or rejects it; an approved command runs outside the sandbox.
- `codex exec` cannot ask a person. Every job is given `developer_instructions` to list rejected steps under `Needs permission:` instead of working around them, and `cross-agent` exits 3 when the answer has that list.
- `codex exec resume` takes neither `-s` nor `--approve-for-me`; `cross-agent` passes both as `-c` config.

## How hard it thinks

Effort is set through config; there is no dedicated flag. Without it the user's config decides, which may be slow and costly, so set it on every run.

```bash
cross-agent start -c model_reasoning_effort="medium" -C /abs/path "<task>"
```

`low` → `medium` → `high` → `xhigh` → `max` → `ultra`. Start with the lowest effort likely to succeed, then raise it on the same thread.

**`ultra` delegates.** It is maximum reasoning with automatic task delegation: the run may spawn its own sub-agents (multi-agent delegation is on by default), so one invocation can become many billed runs whose cost you cannot see in advance. Use it only when the task genuinely splits into independent parts, a `max` run has already fallen short, and the user has accepted an open-ended cost. Never use it as a first attempt or inside a fan-out.

**Cost.** Every run is a full agent run with its own context; cost scales with effort × delegation × invocations.

- Triage at `low` before escalating; continue on the same thread so the first pass is not repeated.
- Cap fan-out concurrency explicitly.
- Scope the prompt to one deliverable; a vague prompt spends the budget deciding what to do.
- Read `turn.completed` usage from `--json` when you need actual token counts.

## Fast mode

Fast mode runs Codex jobs on the priority tier: faster answers, and more usage spent per job. Some accounts get it free and others pay for it, so it is off by default and each account can choose for itself. Both are the user's; change them only when they ask. The local page (`cross-agent ui`) has the same switches.

```bash
cross-agent fast                           # the default, and each account's choice
cross-agent fast on                        # or off: the default
cross-agent fast --account 2 off           # one account: on, off, or default (follow the default)
```

| Setting | Stored in | Applies to |
|---|---|---|
| Default (off) | `"default"` in `~/.cross-model-agents/fast.json` | jobs on every account that follows it |
| One account | `"accounts"` in the same file | jobs on that account |

Every job passes its tier: the runner adds `-c service_tier="priority"` (on) or `"default"` (off) for whichever account runs it, also after a move to another account at a limit. So jobs never inherit `service_tier` from `~/.codex/config.toml`, which stays the user's own Codex setting. A `-c service_tier=…` you pass on a job wins over both. Antigravity has no fast mode.

## How the answer comes back

Prefer `-o`: it writes only the final message.

```bash
cross-agent start -C /abs/path -o "$(mktemp -d)/answer.txt" "<task>"
```

For a machine-readable answer, constrain the final message with a closed JSON Schema:

```bash
cross-agent start --output-schema schema.json -o out.json -C /abs/path "<task>"
```

Use `--json` (JSONL events) only when you need per-step tool visibility. Without it, stdout is the final message and stderr carries the job's status lines; [lifecycle.md](lifecycle.md) lists them.

`cross-agent start` reads stdin only when the prompt is `-`. Plain `codex exec` reads stdin even with a prompt argument, so redirect `< /dev/null` when calling it directly.

Check the exit code; do not judge success by output text. `cross-agent start` exits 3 when steps need permission, 4 when the thread is already running, 75 when every account is at its limit (stderr names when they free up) and 130 when stopped; any other non-zero exit is the provider's own failure.

## Continuing a thread

The thread id is stable across resumes and account swaps. Continue with:

```bash
cross-agent continue "$THREAD" "<follow-up>"
```

It restores the thread's folder, model and effort and runs as Approve for me (full access is never carried over); pass `-C`, `-m` or effort only to change one. Outside a git repository add `--skip-git-repo-check` here too (Codex). One thread runs in one job at a time. See [threads.md](threads.md) for the resume contract, discovery and lifecycle.

When the user gives a Codex Desktop Session id or Thread ids and asks to recover prior context, run `cross-agent threads resolve <id>`, then `cross-agent threads context <id>`. A Session id is preferred because it is the parent conversation; child Thread ids resolve back to it automatically. Add `--include-subthreads` only when the delegated branches matter.

## Reducing configuration influence (not isolation)

A run can inherit `~/.codex/config.toml`, `AGENTS.md` and project skills. To ignore the user config and execpolicy `.rules` only:

```bash
cross-agent start --ignore-user-config --ignore-rules -C /abs/path "<task>"
```

These flags do not disable `AGENTS.md` or project skills (verified with a controlled workspace). For strict instruction isolation, use a separately controlled workspace and check which instructions load. `--ephemeral` skips the session file, which forfeits resume and keeps the run on one account.

## Reusable roles (profiles)

A recurring invocation shape can be a profile: `$CODEX_HOME/<name>.config.toml`, layered over the base config by `-p <name>`. The run banner reports the profile's effort and sandbox.

- A profile is a default, not a guarantee; an explicit flag still overrides it. Keep `-s` on the command line when it matters (a run with `-p` and no `-s` also stays on one account).
- Creating or editing a profile writes into the user's Codex config. Ask first and name what it will contain.
