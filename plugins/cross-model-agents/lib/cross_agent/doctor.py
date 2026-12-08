"""cross-agent doctor — checks the setup and says the one next step for anything missing.
cross-agent link   — puts `cross-agent` on the terminal's PATH (~/.local/bin).

    ✓ Python 3.12                          needed: 3.9+
    ✓ Codex CLI 0.130.0                    needed for Codex jobs
    ✗ Codex login                          → run `codex login` and sign in with ChatGPT
    ✓ 3 Codex accounts                     (checked with Codex: expired sign-ins show here)
    – Antigravity (agy) not installed      optional: Gemini jobs
    ✓ cross-agent on your PATH             or: `cross-agent link`

Exit 0 when Codex jobs can run (the required checks pass), 1 otherwise. Optional
parts never fail the check. `--json` prints the same as data, for the setup guide.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pool
from contract import LAUNCHER, STATE, VERSION, agy_bin, codex_bin, tool_environment

LINK = Path.home() / ".local/bin/cross-agent"


def version_of(binary: str) -> str | None:
    try:
        done = subprocess.run([binary, "--version"], env=tool_environment(), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    words = (done.stdout or done.stderr).split()
    return words[-1] if done.returncode == 0 and words else None


def checks() -> list[dict]:
    """Each check: name, state (ok / missing / warn / optional), what it found, and the next step."""
    found: list[dict] = []

    def add(name: str, state: str, detail: str, step: str = "") -> None:
        found.append({"name": name, "state": state, "detail": detail, "next": step})

    python = "%d.%d" % sys.version_info[:2]
    add("python", "ok" if sys.version_info >= (3, 9) else "missing", f"Python {python}",
        "" if sys.version_info >= (3, 9) else "install Python 3.9 or newer (macOS: `xcode-select --install`)")
    codex = codex_bin()
    codex_version = version_of(codex) if codex else None
    add("codex", "ok" if codex_version else "missing",
        f"Codex CLI {codex_version}" if codex_version else "Codex CLI not found",
        "" if codex_version else "install the Codex CLI: `curl -fsSL https://chatgpt.com/codex/install.sh | sh` "
                                 "(or `brew install --cask codex`, or `npm install -g @openai/codex` with Node.js 18+)")
    if codex_version:
        login_checks(codex, add)
    agy = agy_bin()
    agy_version = version_of(agy) if agy else None
    if not agy_version:
        add("agy", "optional", "Antigravity (agy) not installed",
            "optional, for Gemini jobs: `curl -fsSL https://antigravity.google/cli/install.sh | bash`, "
            "then run `agy` once in a terminal to sign in")
    else:
        import agy_accounts
        entry = agy_accounts.check_all([1]).get("1") or {}
        if entry.get("disabled"):
            add("agy", "warn", f"Antigravity CLI {agy_version}: Google has disabled this account ({entry['disabled']})",
                "Gemini jobs need another Google account: `cross-agent accounts --agy add`")
        elif entry.get("windows"):
            add("agy", "ok", f"Antigravity CLI {agy_version}" + (f": {entry['email']}" if entry.get("email") else ""))
        else:
            add("agy", "optional", f"Antigravity CLI {agy_version}, not signed in (or couldn't check)",
                "optional, for Gemini jobs: run `agy` once in a terminal, sign in with Google, then `/exit`")
    on_path = shutil.which("cross-agent")
    add("path", "ok" if on_path else "optional",
        "cross-agent is on your terminal's PATH" if on_path else "cross-agent is not on your terminal's PATH",
        "" if on_path else "optional, to run it yourself: `cross-agent link`")
    return found


def login_checks(codex: str, add) -> None:
    """Account 1 is the ChatGPT login in ~/.codex/auth.json, checked with Codex itself:
    a login kept in the keychain, an API key or an expired sign-in each get their own step."""
    rows = pool.accounts()
    main = next((row for row in rows if row["main"]), None)
    if not main:
        try:
            done = subprocess.run([codex, "login", "status"], env=tool_environment(), stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=20)
            said = (done.stdout + done.stderr) if done.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            said = ""
        auth = pool.main_home() / "auth.json"
        if "api key" in said.lower():
            add("login", "missing", "Codex is signed in with an API key, which can't be pooled",
                "run `codex login` in a terminal and choose Sign in with ChatGPT")
        elif "chatgpt" in said.lower() and not auth.exists():
            add("login", "missing", "Codex keeps its ChatGPT login in the system keychain; cross-agent needs it in a file",
                f"add `cli_auth_credentials_store = \"file\"` to {pool.main_home() / 'config.toml'}, "
                "then run `codex login` again in a terminal")
        elif auth.exists():
            add("login", "missing", f"Codex's login file {auth} can't be read as a ChatGPT login",
                "run `codex login` in a terminal and sign in with ChatGPT")
        else:
            add("login", "missing", f"No ChatGPT login in {pool.main_home()}",
                "run `codex login` in a terminal and sign in with ChatGPT "
                "(no browser on this machine: `codex login --device-auth`)")
        return
    rows = pool.check_all()["accounts"]  # a real check with Codex: catches expired sign-ins
    usage = next((row["usage"] for row in rows if row["slot"] == main["slot"]), {})
    if usage.get("reason") == "reauth_required":
        add("login", "missing", f"Codex login {pool.label(main)} has expired",
            "run `codex login` in a terminal and sign in again")
    elif usage.get("ok") and pool.headroom(usage) is None:
        free = pool.available_at(usage)
        add("login", "warn", f"Codex login: {pool.label(main, usage)}, at its usage limit"
            + (time.strftime(" until %a %-I:%M %p", time.localtime(free)) if free else ""),
            "jobs use the other accounts meanwhile" if any(pool.headroom(row["usage"]) is not None for row in rows)
            else "no account has room right now: jobs exit 75 until then; more accounts: `cross-agent accounts add`")
    elif usage.get("ok"):
        add("login", "ok", f"Codex login: {pool.label(main, usage)}")
    else:
        add("login", "warn", f"Codex login: {pool.label(main)} (couldn't check its usage just now)",
            "jobs still run; if they fail, check the network and run doctor again")
    signed_out = [row["slot"] for row in rows if not row["active"] and row["usage"].get("reason") == "reauth_required"]
    add("accounts", "warn" if signed_out else "ok",
        f"{len(rows)} Codex account{'s' if len(rows) != 1 else ''}"
        + (f"; signed out: {', '.join(signed_out)}" if signed_out else ""),
        " ".join(f"`cross-agent accounts reconnect {slot}`" for slot in signed_out)
        or "more accounts: `cross-agent accounts add` (optional)")


def doctor(as_json: bool) -> int:
    found = checks()
    ready = all(check["state"] != "missing" for check in found)
    if as_json:
        print(json.dumps({"version": VERSION, "ready": ready, "state": str(STATE), "checks": found}, indent=2))
        return 0 if ready else 1
    marks = {"ok": "✓", "missing": "✗", "warn": "!", "optional": "–"}
    for check in found:
        line = f"{marks[check['state']]} {check['detail']}"
        print(line + (f"\n    → {check['next']}" if check["next"] else ""))
    print(f"\ncross-agent {VERSION}: " + ("ready for Codex jobs." if ready else "fix the ✗ lines above, then run doctor again."))
    print(f"State: {STATE}")
    return 0 if ready else 1


def link() -> int:
    """A small script in ~/.local/bin that runs this install's launcher."""
    LINK.parent.mkdir(parents=True, exist_ok=True)
    if LINK.exists() and "cross-agent launcher link" not in LINK.read_text(errors="replace"):
        print(f"cross-agent: {LINK} exists and isn't ours; leaving it alone", file=sys.stderr)
        return 1
    LINK.write_text("#!/bin/sh\n# cross-agent launcher link (rewritten by `cross-agent link`)\n"
                    f"if [ ! -x '{LAUNCHER}' ]; then\n"
                    "  echo 'cross-agent: this install moved (plugin updated?); run /cross-model-agents:setup again' >&2\n"
                    "  exit 1\nfi\n"
                    f"exec '{sys.executable}' '{LAUNCHER}' \"$@\"\n")
    os.chmod(LINK, 0o755)
    on_path = str(LINK.parent) in os.environ.get("PATH", "").split(":")
    print(f"Linked {LINK}" + ("" if on_path else
          f"\n{LINK.parent} is not on your PATH yet: add `export PATH=\"$HOME/.local/bin:$PATH\"` to your shell profile"))
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["link"]:
        return link()
    return doctor("--json" in argv)
