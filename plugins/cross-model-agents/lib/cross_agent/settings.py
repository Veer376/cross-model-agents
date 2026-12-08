"""Fast mode for Codex jobs: one default, and a choice per account.

    cross-agent fast                              the default and every account's choice
    cross-agent fast on|off                       the default, for every account that follows it
    cross-agent fast --account N on|off|default   one pooled account (number from `cross-agent accounts`)

Fast mode is Codex's "priority" service tier. Some accounts get it free and
others pay for it in usage, so it is off unless the user turns it on, and each
account can follow the default or set its own. Both live in one file:

    ~/.cross-model-agents/fast.json   {"default": false, "accounts": {"<slot>": true | false}}
                              missing file or key: off; a missing slot follows the default

Every job passes its tier explicitly, so jobs never inherit `service_tier` from
~/.codex/config.toml; that file stays the user's own Codex setting:

    account "2" -> true        -c service_tier="priority"
    account "1" -> absent      default false -> -c service_tier="default"
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from contract import STATE  # noqa: E402

SETTINGS = STATE / "fast.json"
USAGE = "Usage: cross-agent fast [on|off] | cross-agent fast --account N on|off|default"
CHANGING = threading.Lock()  # read-modify-write of SETTINGS, for callers on several threads


def write_atomically(target: Path, text: str, mode: int = 0o600) -> None:
    target = target.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=f".{target.stem}.", suffix=target.suffix)
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        out.write(text)
    os.chmod(temporary, target.stat().st_mode & 0o777 if target.exists() else mode)
    os.replace(temporary, target)


def load() -> tuple[bool, dict[str, bool]]:
    """(default, per-account choices); anything unreadable counts as off and no choices."""
    try:
        saved = json.loads(SETTINGS.read_text())
    except (OSError, ValueError):
        saved = {}
    saved = saved if isinstance(saved, dict) else {}
    default = saved.get("default") is True
    accounts = saved.get("accounts") if isinstance(saved.get("accounts"), dict) else {}
    return default, {slot: value for slot, value in accounts.items() if isinstance(value, bool)}


def save(default: bool, accounts: dict[str, bool]) -> None:
    text = json.dumps({"default": default, "accounts": accounts}, indent=2, sort_keys=True) + "\n"
    write_atomically(SETTINGS, text)


def default_fast() -> bool:
    return load()[0]


def account_choices() -> dict[str, bool]:
    return load()[1]


def set_fast_mode(on: bool) -> None:
    with CHANGING:
        save(on, account_choices())


def set_account_fast(slot: str, value: bool | None) -> None:
    """value None: the account follows the default again."""
    with CHANGING:
        default, choices = load()
        if value is None:
            choices.pop(slot, None)
        else:
            choices[slot] = value
        save(default, choices)


def tier_for(slot: str) -> str:
    """The service tier a job on this account runs at."""
    default, choices = load()
    return "priority" if choices.get(slot, default) else "default"


# Command line -------------------------------------------------------------------
def pool_accounts() -> list[dict]:
    import pool
    return pool.status()["accounts"]


def label(account: dict) -> str:
    return f"{account.get('email')} ({account.get('workspace') or 'Personal'})"


def show() -> int:
    default, choices = load()
    print(f"fast mode is {'on' if default else 'off'} by default for jobs")
    for account in pool_accounts():
        choice = choices.get(account.get("slot"))
        state = ("on" if (default if choice is None else choice) else "off") + (" (default)" if choice is None else "")
        print(f"  {account.get('number')}  {label(account)}: {state}")
    return 0


def fast(argv: list[str]) -> int:
    if not argv:
        return show()
    if argv[0] == "--account" and len(argv) == 3 and argv[2] in ("on", "off", "default"):
        account = next((row for row in pool_accounts() if str(row.get("number")) == argv[1]), None)
        if account is None:
            print(f"cross-agent: no pooled account {argv[1]}; see `cross-agent accounts`", file=sys.stderr)
            return 2
        set_account_fast(account["slot"], None if argv[2] == "default" else argv[2] == "on")
        print(f"{label(account)} {'follows the default' if argv[2] == 'default' else 'runs with fast mode ' + argv[2]}")
        return 0
    if argv[0] not in ("on", "off") or len(argv) > 1:
        print(USAGE, file=sys.stderr)
        return 2
    set_fast_mode(argv[0] == "on")
    print(f"fast mode is {argv[0]} by default for jobs (accounts with their own choice keep it)")
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["fast"]:
        return fast(argv[1:])
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
