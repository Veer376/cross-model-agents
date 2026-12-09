---
name: setup
description: Set up cross-model-agents step by step — check Python, the Codex CLI and the login, open the local page, run a first read-only job, offer extra accounts and Gemini — then tell the user what they can do with it. Use right after installing the plugin, when `cross-agent doctor` is not ready, or when the user asks to set it up or add accounts.
---

# Set up cross-model-agents

This plugin is installed at `${CLAUDE_PLUGIN_ROOT}`.

1. Read `${CLAUDE_PLUGIN_ROOT}/SETUP.md` and follow it from step 0.
2. Where it says `CA`, run `cross-agent` if it is on your PATH, else `"${CLAUDE_PLUGIN_ROOT}/bin/cross-agent"`.
3. Work with the user one step at a time. Run every check yourself, and ask them only to install things or sign in. Never run interactive commands (`codex login`, `agy`, `cross-agent accounts --agy login`) from your own shell: ask the user to run them in their terminal, and wait.
4. Finish with step 5 of SETUP.md: a few plain lines on what they can now ask you to do.

$ARGUMENTS
