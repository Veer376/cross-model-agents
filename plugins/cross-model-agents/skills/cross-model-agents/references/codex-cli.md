# Codex CLI reference

The raw `codex` CLI that `cross-agent` runs underneath. Plain `codex` runs on account 1 only; `cross-agent start` takes the same `exec` flags and adds the account pool. Verified against `codex-cli 0.147.0`. Re-check with `codex <subcommand> --help` when behavior differs.

## Subcommand map

| Subcommand | Interactive? | Use |
|---|---|---|
| `codex` (no subcommand) | **TUI** | Human use only. Never call from automation. |
| `codex exec` | No | The primary automation entry point. |
| `codex exec resume` | No | Continue an existing thread. |
| `codex exec review` | No | Structured code review of a diff. |
| `codex resume` / `fork` | **TUI picker** | Human use. Even `--last` needs a terminal. |
| `codex archive` / `unarchive` / `delete` | No | Session lifecycle by id or name. |
| `codex doctor` | No | Diagnose install, config, auth, runtime health. |
| `codex sandbox` | No | Run an arbitrary command under the Codex sandbox. |
| `codex apply <TASK_ID>` | No | `git apply` a diff produced by a Codex cloud task. |

## Flag support differs per subcommand

This is the most common source of failed invocations. A flag valid on `exec` may be rejected on `exec resume`.

| Flag | `exec` | `exec resume` | interactive |
|---|:--:|:--:|:--:|
| `-s, --sandbox` | ✅ | ❌ | ✅ |
| `-C, --cd` | ✅ | ❌ | ✅ |
| `--add-dir` | ✅ | ❌ | ✅ |
| `-p, --profile` | ✅ | ❌ | ✅ |
| `--approve-for-me` | ✅ | ❌ (`cross-agent` passes it as config) | — |
| `-a, --ask-for-approval` | ❌ | ❌ | ✅ |
| `--search` | ❌ | ❌ | ✅ |
| `--skip-git-repo-check` | ✅ | ✅ | ❌ |
| `--json` | ✅ | ✅ | ❌ |
| `-o, --output-last-message` | ✅ | ✅ | ❌ |
| `--output-schema` | ✅ | ✅ | ❌ |
| `--ephemeral` | ✅ | ✅ | ❌ |
| `--ignore-user-config` | ✅ | ✅ | ❌ |
| `--ignore-rules` | ✅ | ✅ | ❌ |
| `-c, --config` | ✅ | ✅ | ✅ |
| `-i, --image` | ✅ | ✅ | ✅ |

Anything unavailable as a flag is usually reachable through `-c key=value`.

## Verified gotchas

1. **`exec` rejects `-a/--ask-for-approval` and `--search`.** Both are interactive-only. No person can approve a step mid-run; `--approve-for-me` hands those approvals to a reviewer model instead. On `exec resume` the same mode is `-c approval_policy="on-request" -c approvals_reviewer="auto_review"`.
2. **`exec resume` rejects `-s`, `-C`, `--add-dir`.** Set the sandbox with `-c sandbox_mode="read-only"`. There is no cwd flag, so the **shell's cwd governs the resumed run** — `cd` into the right directory first. (`cross-agent continue` takes these flags and translates them.)
3. **`exec resume` re-runs the trusted-directory check.** Outside a git repo it fails with `Not inside a trusted directory` unless you pass `--skip-git-repo-check`, even if the original run succeeded.
4. **stdin is read even when a prompt argument is given.** It prints `Reading additional input from stdin...` and can block on an open pipe. Always pass `< /dev/null` in automation.
5. **`read-only` blocks network egress as well as writes.** Commands that resolve DNS fail inside the sandbox. If a task legitimately needs network, `read-only` is the wrong mode — reconsider the task, not the sandbox.
6. **The agent can inherit user config, `AGENTS.md`, and project skills.** `--ignore-user-config` disables the user's `config.toml`, while `--ignore-rules` disables execpolicy `.rules` files. Neither suppresses `AGENTS.md` or project skills. Use a controlled workspace when isolation matters; the flags alone do not guarantee determinism.
7. **A failed task exits non-zero** and prints the error to stderr. Check `$?`.
8. **Interactive subcommands fail fast without a TTY.** `codex resume --last` exits 1 with `Error: stdin is not a terminal`. If you see that message, you reached for a TUI command — switch to `codex exec resume`.

## Config overrides

`-c` takes a dotted path; the value is parsed as TOML, falling back to a literal string.

| Override | Effect |
|---|---|
| `-c model_reasoning_effort="high"` | Reasoning effort (no dedicated flag) |
| `-c sandbox_mode="read-only"` | Sandbox where `-s` is unavailable |
| `-c web_search="live"` | Enable live web search where `--search` is unavailable |
| `-c shell_environment_policy.inherit=all` | Pass the full environment through |

Validate overrides before a real run — `--strict-config` turns an unknown key into an error instead of a silent no-op:

```bash
codex exec --strict-config -c web_search="live" -C /abs/path "ping" < /dev/null
# unknown key => Error loading config.toml: unknown configuration field ...
```

## Profiles

`-p <name>` layers `$CODEX_HOME/<name>.config.toml` over the base config. Precedence is verified:

```
explicit flag  >  -c override  >  profile (-p)  >  ~/.codex/config.toml
```

A profile carrying `model_reasoning_effort` and `sandbox_mode` is reported back in the startup banner, so it can hold that execution posture. An explicit `-s` still wins, and any key the profile omits falls through to the base config — a profile narrows nothing on its own.

Profiles are ordinary files in the user's Codex home. Ask before creating or modifying one.

## Health and diagnostics

```bash
codex doctor --summary        # grouped check rows + counts
codex doctor                  # full detail
codex doctor --json           # redacted machine-readable report
codex doctor --all            # expand truncated lists
```

Checks install consistency, config parse, auth, MCP servers, sandbox policy, proxy/network, endpoint reachability, and thread-state health. The trailing line counts `ok / idle / notes / warn / fail`.

Use it to separate environment failures from invocation failures:

| Symptom | Check | Likely cause |
|---|---|---|
| Every run fails to start | `config`, `auth` | bad `config.toml`, expired login |
| Network unreachable in-agent | `sandbox` | expected under `read-only`; not a fault |
| Resume cannot find a session | `threads`, `state` | rollout files missing from the state DB |
| Hangs with no output | — | an interactive subcommand was used; see gotcha 8 |

A `warn` on `threads` (rollout files missing from the state DB, duplicate inventory entries) affects the TUI picker, not `codex exec resume` by id — resume reads the rollout file directly.

## Multi-agent delegation

`codex features list` reports delegation state. Verified in 0.147.0:

| Feature | Stage | Default |
|---|---|---|
| `multi_agent` | stable | **enabled** |
| `multi_agent_v2` | stable | disabled |
| `enable_fanout` | **removed** | — |
| `multi_agent_mode` | **removed** | — |

Do not write `--enable enable_fanout` or `multi_agent_mode`; both are removed and configure nothing.

Delegation is reached through the `ultra` reasoning effort ("maximum reasoning with automatic task delegation"), not through a flag. An `orchestrator` config table exists but its fields are not settable in this version — `-c orchestrator.*` is rejected as an unknown field. Do not invent keys for it; control cost through effort and your own concurrency cap instead.

## JSONL event stream

`--json` emits one JSON object per line:

| Event | Carries |
|---|---|
| `thread.started` | `thread_id` — the resume handle |
| `turn.started` | turn boundary |
| `item.started` / `item.completed` | `agent_message`, `command_execution` (with `command`, `exit_code`, `aggregated_output`) |
| `turn.completed` | `usage` token counts |

Extract the final answer with `-o` rather than filtering `agent_message` events — `-o` is unambiguous when a run emits several messages.
