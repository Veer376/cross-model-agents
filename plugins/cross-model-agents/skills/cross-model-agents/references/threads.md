# Threads: finding and recovering past work

A Codex run persists as a **session** (rollout file) identified by a `thread_id` UUID. The id is stable across resumes and account moves, so one captured id continues a conversation indefinitely. Every account shares one thread store, so any account can continue any thread. Antigravity threads keep their own record in `~/.cross-model-agents/threads/`; the finding tools below read Codex threads only.

## Capturing the thread id

`cross-agent start` prints it on stderr as soon as the thread exists, and again on the last line:

```
cross-agent: thread <id> started on <account> in <folder> (<access>)
cross-agent: thread <id> finished on <account>
```

`cross-agent jobs` also lists the thread id of every running job.

With `--json`, the first event (`thread.started`) carries it too.

## The resume contract

```bash
cross-agent continue "$THREAD" "<follow-up prompt>"
```

1. **No flags needed.** It restores the thread's folder, model and effort from the thread's last turn, from whatever folder you run it in, and runs as Approve for me. Full access is never carried over.
2. **Flags change one thing.** `-C`, `-m`, effort, or `-s danger-full-access` with the user's yes, override the restored value (plain `codex exec resume` rejects `-C` and `-s`; `cross-agent` translates them). Outside a git repository, Codex needs `--skip-git-repo-check` here too.
3. **One job per thread.** A second continue while a job runs exits 4; `cross-agent stop <id>` first.
4. **One provider per thread.** It continues on the provider the thread started on ([providers.md](providers.md)).

Plain `codex exec resume` (outside `cross-agent`, on account 1) does none of this: it uses the shell's folder, takes the sandbox only as `-c sandbox_mode=…`, and needs `--skip-git-repo-check` outside a git repository.

Plain `codex exec resume --last` resumes the most recent session without an id; it filters to the current cwd unless `--all` is passed. Prefer an explicit id — `--last` is ambiguous whenever more than one run is in flight.

`--ephemeral` runs leave no session file and **cannot be resumed**.

## Finding a past session

Codex has no non-interactive list command (`codex resume` opens a TUI picker). Use `cross-agent threads`:

```bash
cross-agent threads list --limit 10
cross-agent threads list --cwd /abs/path
cross-agent threads find "search text"
cross-agent threads show <id>
cross-agent threads resolve <id>
cross-agent threads context <id>
```

`list` and `find` also take `--archived` to include archived sessions.

### Session ids vs child thread ids

Codex Desktop may expose several ids for one body of work:

- the **session id** is the parent/user conversation and is the preferred handoff id;
- a **child thread id** belongs to one of Codex's own spawned subagents or reviewers and carries only that delegated branch;
- rollout filenames can also contain extra ids used for an individual continuation file.

When collecting context, do not guess which kind of id the user supplied. Run `resolve <id>` first. It accepts any of the above and returns `canonical_session_id`, `input_kind`, the primary user rollouts, and related subthreads.

For a handoff or context import, use:

```bash
cross-agent threads context <any-id>
```

`context` automatically resolves a child thread to its parent session and combines all primary/user rollouts for that session. Add `--include-subthreads` only when the delegated critiques/reviews themselves are relevant. The parser supports both legacy `event_msg` transcripts and current Codex Desktop `response_item/message` records.

**What to ask the user for:** if they can see a `Session` id, ask for that one only. If they only have a `Thread` id, that is sufficient; `resolve`/`context` will recover the parent session automatically. If they paste several ids, resolve all of them and prefer the common parent session as the main context.

Add `--json` to any subcommand for machine-readable output.

Sessions live under `$CODEX_HOME/sessions/YYYY/MM/DD/rollout-<ts>-<uuid>.jsonl` (`CODEX_HOME` defaults to `~/.codex`). The first line is a `session_meta` record carrying `session_id`, `cwd`, `timestamp`, and `cli_version` — this is what `cross-agent threads` reads.

## Lifecycle

| Command | Effect |
|---|---|
| `codex archive <id>` | Move a session out of the active list (reversible) |
| `codex unarchive <id>` | Restore an archived session |
| `codex delete <id>` | **Permanent.** Confirm with the user first |
| `codex fork <id>` | Branch a session — TUI only |

Archived sessions move to `$CODEX_HOME/archived_sessions/` and stop appearing in listings.

`archive`, `delete`, and `resume` also accept a **session name** in place of a UUID; a value that parses as a UUID is always treated as an id.

## When to resume vs. start fresh

Resume when the follow-up depends on context the thread already built — files it read, conclusions it reached, a diff it produced. Resuming is cheaper than re-establishing that context, and cached input tokens make it cheaper still.

Start fresh when the task is unrelated, or when the thread has gone down a wrong path — a long thread carries its mistakes forward, and re-prompting rarely dislodges them.
