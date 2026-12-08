"""Codex app-server account/rateLimits/read over local stdio JSON-RPC.

CODEX_HOME selects an account. Never prints authentication or account IDs.
Prints a bounded, validated JSON snapshot for the account pool.
"""
import json
import os
import select
import subprocess
import sys
import time


def read_account_answer(proc, buffer, deadline):
    """Waits for the account/read answer (id 3); empty when it does not come."""
    while time.monotonic() < deadline:
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            try:
                message = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if message.get("id") == 3:
                found = (message.get("result") or {}).get("account") or {}
                if found.get("type") != "chatgpt":
                    return {}
                return {"email": found.get("email"), "plan": found.get("planType"),
                        "workspace": found.get("workspaceName")}
        ready, _, _ = select.select([proc.stdout], [], [], max(0, deadline - time.monotonic()))
        if not ready:
            return {}
        chunk = os.read(proc.stdout.fileno(), 65536)
        if not chunk:
            return {}
        buffer += chunk
    return {}


def main():
    binary, options = sys.argv[1], sys.argv[2:]  # options: Codex -c overrides for this login
    proc = subprocess.Popen([binary, *options, "app-server", "--stdio"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    requests = [
        {"method": "initialize", "id": 1, "params": {
            "clientInfo": {"name": "cross-agent", "version": "1.0"},
            "capabilities": {}}},
        {"method": "initialized", "params": {}},
        {"method": "account/rateLimits/read", "id": 2, "params": None},
        {"method": "account/read", "id": 3, "params": {}},
    ]
    account = {}  # email, plan and workspace name of the signed-in login
    try:
        for request in requests:
            proc.stdin.write((json.dumps(request) + "\n").encode())
        proc.stdin.flush()
        deadline = time.monotonic() + 30  # a first run creates Codex's databases
        buffer = b""
        while time.monotonic() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], max(0, deadline-time.monotonic()))
            if not ready:
                break
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                break
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                try:
                    message = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if message.get("id") == 3:
                    found = (message.get("result") or {}).get("account") or {}
                    if found.get("type") == "chatgpt":
                        account = {"email": found.get("email"), "plan": found.get("planType"),
                                   "workspace": found.get("workspaceName")}
                    continue
                if message.get("id") != 2:
                    continue
                if "error" in message:
                    error = message.get("error") or {}
                    # Never print remote error strings, URLs or tokens. Only
                    # emit one of the known, actionable local states.
                    details = (str(error.get("code", "")) + " " + str(error.get("message", ""))).lower() if isinstance(error, dict) else ""
                    auth_markers = (
                        "invalid_grant", "refresh_token_reused", "refresh_token_expired",
                        "refresh token is invalid", "refresh token expired", "refresh token revoked",
                        "refresh token was already used", "not logged in", "login required",
                        "authentication required", "please sign in", "please log in",
                        "unauthorized", "not authenticated",
                    )
                    reason = "reauth_required" if any(marker in details for marker in auth_markers) else "temporarily_unavailable"
                    print(json.dumps({"ok": False, "reason": reason}))
                    return
                result = message.get("result") or {}
                limits = (result.get("rateLimitsByLimitId") or {}).get("codex") or result.get("rateLimits") or {}

                def window(value):
                    if not isinstance(value, dict):
                        return None
                    used = value.get("usedPercent")
                    if not isinstance(used, (int, float)):
                        return None
                    return {
                        "used": max(0, min(100, int(used))),
                        "minutes": value.get("windowDurationMins"),
                        "resets": value.get("resetsAt"),
                    }

                primary = window(limits.get("primary"))
                secondary = window(limits.get("secondary"))
                if not account:
                    account = read_account_answer(proc, buffer, deadline)
                print(json.dumps({
                    **account,
                    "ok": bool(primary or secondary),
                    "reason": None if (primary or secondary) else "temporarily_unavailable",
                    "accountId": result.get("accountId"),
                    "allowed": result.get("ordinaryUsageAllowed"),
                    "primary": primary,
                    "secondary": secondary,
                    "at": int(time.time()),
                }, separators=(",", ":")))
                return
        print(json.dumps({"ok": False, "reason": "temporarily_unavailable"}))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)


if __name__ == "__main__":
    main()
