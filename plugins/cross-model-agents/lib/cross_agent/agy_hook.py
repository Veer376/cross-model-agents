"""Antigravity PreToolUse hook: in a cross-agent job running as Approve for me,
refuse each step that leaves agy's sandbox, so the agent finishes the rest and
lists it under "Needs permission:" for the user.

    refused: run_command with BypassSandbox, and the tools that reach the
             internet or other apps (OUTSIDE_TOOLS)
    allowed: everything else; agy's own permissions for the run still apply

Registered in ~/.gemini/config/hooks.json. It decides only inside cross-agent jobs
(the runner sets CROSS_AGENT_AGY_APPROVE=1); everywhere else it says nothing and
agy's own permissions apply.

    stdin  {"toolCall": {"name": "run_command", "args": {"CommandLine": "curl …", "BypassSandbox": true}}, …}
    stdout {"decision": "deny", "reason": "…"}      or nothing
"""

from __future__ import annotations

import json
import os
import sys

OUTSIDE_TOOLS = {"read_url_content", "search_web", "open_browser_url", "browser_subagent", "call_mcp_tool"}
MATCHER = "run_command|" + "|".join(sorted(OUTSIDE_TOOLS))
REASON = (
    "This job needs the user's permission for steps that leave the sandbox (internet, other apps, "
    "commands outside the sandbox). Do not retry it another way. "
    "Finish everything else, then end your answer with a section that starts with the line "
    "`Needs permission:` and lists this step as `- <what it would do, in plain words>: <why the task needs it>`."
)


def main() -> int:
    if os.environ.get("CROSS_AGENT_AGY_APPROVE") != "1":
        return 0
    try:
        call = json.load(sys.stdin).get("toolCall") or {}
    except ValueError:
        return 0
    args = call.get("args") or {}
    if call.get("name") in OUTSIDE_TOOLS or args.get("BypassSandbox") in (True, "true", "True"):
        print(json.dumps({"decision": "deny", "reason": REASON}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
