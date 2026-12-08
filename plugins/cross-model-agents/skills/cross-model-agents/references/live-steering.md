# Live steering

Rarely needed. To change a job's course, `cross-agent stop` it and continue with new direction ([lifecycle.md](lifecycle.md)). Use `cross-agent live` only to add direction to a turn without stopping it, or to wait on a turn with a timeout from a process that cannot run jobs in the background.

A separate tool: use it only when the user asks for it by name. It runs Codex only, on account 1 (the main Codex login, not the account pool), with approvals off instead of Approve for me, uses its own flags (`--cwd`, `--sandbox`), and allows `read-only` or `workspace-write` only. It owns persistent threads and prints one JSON object per command.

## Start and retain identifiers

```bash
cross-agent live start --cwd /abs/project --effort high \
  --sandbox read-only "Inspect the failing tests and explain the cause."
```

Without `--model`, the thread uses the model from the user's Codex config. Pass `--model <name>` to `start` to choose another; it does not modify `~/.codex/config.toml`.

`start` returns immediately. Retain both `threadId` and `turnId`; use an explicit `turnId` when coordinating more than one operation.

Use `--sandbox workspace-write` only when the delegated turn must edit the assigned workspace. The controller does not expose unrestricted execution.

## Control the active turn

```bash
cross-agent live status "$THREAD_ID"
cross-agent live steer "$THREAD_ID" "Also check the cache invalidation path." --turn-id "$TURN_ID"
cross-agent live wait "$THREAD_ID" --turn-id "$TURN_ID" --timeout 120
cross-agent live interrupt "$THREAD_ID" --turn-id "$TURN_ID"
```

- `status` is a snapshot.
- `steer` adds direction to the current turn; it does not start another turn.
- `wait` returns when the selected turn finishes or the timeout expires. A timeout does not cancel the turn.
- `interrupt` requests cancellation. Call `wait` or `status` afterward to observe the terminal state.

## Continue an idle thread

```bash
cross-agent live follow-up "$THREAD_ID" "Implement the agreed fix." --sandbox workspace-write
```

Follow-ups retain the selected thread model by default. Pass `--model <name>` to change it for subsequent turns.

Use `follow-up` only after the prior turn is terminal. If the turn is still active, use `steer`.

List controller-owned threads or stop the local controller deliberately:

```bash
cross-agent live list --cwd /abs/project
cross-agent live server-status
cross-agent live server-stop
```

The controller starts on demand and survives individual command exits. A running controller can report completion to a concurrent `wait` call, but it cannot wake an orchestrating agent whose own turn has already ended.

## Failure rules

- Check `ok`, `status`, `error`, `threadId`, and `turnId`; do not infer success from process exit alone.
- Preserve the returned identifiers instead of rediscovering the latest thread.
- Never retry a mutating operation blindly after an ambiguous transport failure; inspect `status` first.
- If a turn requires approval or user input, report it rather than widening permissions.
- A turn that stopped at the account's usage limit reports `"usageLimit": true`. Continue that thread with `cross-agent continue <threadId> "<prompt>"`, which runs on the account with the most usage left, and keep using `cross-agent continue` for it afterward. See [accounts.md](accounts.md).

## Options

`follow-up` also takes `--cwd` and `--effort` to change them for that turn; `list` takes `--limit N` and `--cwd`. State (threads, the server's socket) lives in `~/.cross-model-agents/live`, or `--state-dir` / `CROSS_AGENT_LIVE_DIR`. Every subcommand has `--help`.
