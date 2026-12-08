"""cross-agent ui — a local page for jobs, accounts and settings.

    cross-agent ui [--port 47613] [--no-open]

Serves http://127.0.0.1:<port>/ to this computer only and opens it in the browser.
If a page is already running on that port, it just opens that one.

    browser ── GET  /                         ui.html, carrying this launch's token
            ── GET  /icons/codex.png          the installed app's own icon (ChatGPT, Antigravity);
            ── GET  /icons/agy.png            404 when the app isn't installed, and the page draws its own
            ── GET  /api/state                jobs, Codex accounts, Antigravity accounts, fast mode,
                                              add-account progress
            ── POST /api/fast     {"on": true}                           the default for every account
            ── POST /api/fast     {"slot": "2", "value": false}          one account: true, false, or null (default)
            ── POST /api/stop     {"thread": "<id>"} | {"pid": N}   `cross-agent stop`, in the background
            ── POST /api/refresh  {}                           check every account's usage, in the background
            ── POST /api/accounts/add {"slot": null|"2"}       pool.add() (sign in one more, or again), in the background
            ── POST /api/accounts/remove {"slot": "2", "id": "<accountID>"}   pool.remove()

Every /api call needs the token (X-Cross-Agent-Token) and a Host of 127.0.0.1 or
localhost, so other websites can neither read nor drive it. The page reads the
same commands a terminal would; it keeps no state of its own beyond this run.
"""

from __future__ import annotations

import json
import os
import plistlib
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import agy_accounts  # noqa: E402
import jobs as job_list  # noqa: E402
import pool  # noqa: E402
import settings  # noqa: E402
from contract import THREAD_ID, agy_bin, self_command  # noqa: E402

PAGE = HERE / "ui.html"
DEFAULT_PORT = 47613  # uncommon, so the address stays the same between launches
AGY_EVERY = 300  # seconds between Antigravity usage checks; one check takes ~10 s
SLOT = re.compile(r"^[0-9]{1,4}$")
ACCOUNT_ID = re.compile(r"^[A-Za-z0-9:_-]{1,200}$")  # "<workspace id>:<user id>"
# Where each provider's own app usually lives; the first one installed gives the icon.
APPS = {
    "codex": ["/Applications/ChatGPT.app", "/Applications/Codex.app", "~/Applications/ChatGPT.app"],
    "agy": ["/Applications/Antigravity.app", "~/Applications/Antigravity.app"],
}


class Board:
    """Everything the page shows that is slow or long-running, owned by this process."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.agy: dict | None = None
        self.refreshing = False
        self.stopping: set[str] = set()
        self.adding: dict | None = None
        self.icons: dict[str, bytes | None] = {}

    # Antigravity usage ----------------------------------------------------
    def check_agy(self) -> None:
        """Usage of every Antigravity account (`cross-agent accounts --agy check`), ~10 s."""
        if not agy_bin():
            return
        try:
            cache = agy_accounts.check_all()
        except (OSError, ValueError) as error:
            with self.lock:
                self.agy = {"accounts": [], "checkedAt": int(time.time()), "error": str(error)}
            return
        with self.lock:
            self.agy = {"accounts": agy_view(cache), "checkedAt": int(time.time()), "error": None}

    def agy_loop(self) -> None:
        while True:
            self.check_agy()
            time.sleep(AGY_EVERY)

    def refresh(self) -> None:
        with self.lock:
            if self.refreshing:
                return
            self.refreshing = True

        def run() -> None:
            try:
                pool.check_all()
                self.check_agy()
            finally:
                with self.lock:
                    self.refreshing = False

        threading.Thread(target=run, daemon=True).start()

    # Jobs -----------------------------------------------------------------
    def stop(self, thread: str) -> None:
        with self.lock:
            if thread in self.stopping:
                return
            self.stopping.add(thread)

        def run() -> None:
            try:
                subprocess.run(self_command("stop", thread), stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
            finally:
                with self.lock:
                    self.stopping.discard(thread)

        threading.Thread(target=run, daemon=True).start()

    # Adding and reconnecting accounts ---------------------------------------
    def add_account(self, slot: str | None) -> bool:
        with self.lock:
            if self.adding and self.adding.get("running"):
                return False
            self.adding = {"running": True, "slot": slot, "startedAt": int(time.time()), "result": None, "ok": None}

        def told(how: str, url: str) -> None:
            with self.lock:
                self.adding = {**(self.adding or {}), "opened": how, "link": url if how != "chrome" else None}

        def run() -> None:
            try:
                ok, result = pool.add(slot, told)
            except (OSError, SystemExit) as error:
                ok, result = False, str(error)
            with self.lock:
                self.adding = {**(self.adding or {}), "running": False, "ok": ok, "link": None,
                               "result": result or ("Done" if ok else "Sign-in did not finish")}

        threading.Thread(target=run, daemon=True).start()
        return True

    def icon(self, provider: str) -> bytes | None:
        with self.lock:
            if provider in self.icons:
                return self.icons[provider]
        image = app_icon(provider)  # outside the lock: sips takes a moment
        with self.lock:
            return self.icons.setdefault(provider, image)

    # Snapshot for the page ----------------------------------------------------
    def state(self) -> dict:
        with self.lock:
            agy, refreshing = self.agy, self.refreshing
            stopping, adding = sorted(self.stopping), dict(self.adding) if self.adding else None
        return {
            "jobs": [job_view(job, stopping) for job in job_list.jobs()],
            "accounts": accounts(),
            # None only when agy is not installed; before the first check it has the cached numbers.
            "agy": (agy or {"accounts": agy_view(agy_accounts.load()), "checkedAt": None, "error": None})
                   if agy_bin() else None,
            "fast": fast_view(),
            "refreshing": refreshing,
            "adding": adding,
            "now": int(time.time()),
        }


def app_icon(provider: str) -> bytes | None:
    """The provider app's own icon as a 128 px PNG, converted from its .icns with sips."""
    for candidate in APPS.get(provider, []):
        app = Path(candidate).expanduser()
        try:
            with open(app / "Contents/Info.plist", "rb") as handle:
                name = plistlib.load(handle).get("CFBundleIconFile") or ""
        except (OSError, plistlib.InvalidFileException):
            continue
        source = app / "Contents/Resources" / (name if name.endswith(".icns") else f"{name}.icns")
        if not source.exists():
            continue
        with tempfile.TemporaryDirectory() as scratch:
            target = Path(scratch) / "icon.png"
            if not shutil.which("sips"):
                return None  # macOS converts .icns with sips; elsewhere the page draws its own marks
            done = subprocess.run(["sips", "-s", "format", "png", "-Z", "128", str(source), "--out", str(target)],
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
            if done.returncode == 0 and target.exists():
                return target.read_bytes()
    return None


def job_view(job: dict, stopping: list[str]) -> dict:
    thread = job.get("threadId")
    return {
        "thread": thread,
        "pid": job["pid"],
        "provider": "agy" if str(job.get("slot") or "").startswith("agy") else "codex",  # agy-<account>
        "account": job.get("account") or job.get("slot"),
        "folder": job.get("cwd"),
        "access": job.get("sandbox"),
        "startedAt": job.get("startedAt"),
        "stopping": thread in stopping or str(job["pid"]) in stopping,
    }


def accounts() -> dict:
    rows = pool.status()["accounts"]
    if not rows:
        return {"rows": [], "error": "No Codex login yet. Run `codex login` in a terminal, then reload this page."}
    choices = settings.account_choices()
    return {"rows": [account_view(row, choices) for row in rows], "error": None}


def agy_view(cache: dict) -> list[dict]:
    """Antigravity accounts for the page: usage windows, email, disabled-by-Google state."""
    rows = []
    for number in agy_accounts.signed_in():
        entry = cache.get(str(number)) or {}
        rows.append({"number": number, "email": entry.get("email"), "windows": entry.get("windows") or [],
                     "checkedAt": entry.get("checkedAt"), "error": entry.get("error"),
                     "disabled": entry.get("disabled")})
    return rows


def account_view(row: dict, choices: dict[str, bool]) -> dict:
    usage = row.get("usage") or {}
    windows = []
    for key, name in (("primary", "5 hours"), ("secondary", "week")):
        window = usage.get(key)
        if isinstance(window, dict) and isinstance(window.get("used"), (int, float)):
            windows.append({"name": name, "left": max(0, 100 - int(window["used"])), "resets": window.get("resets")})
    return {
        "number": row.get("number"),
        "slot": row.get("slot"),
        "email": row.get("email") or usage.get("email"),
        "workspace": row.get("workspace") or usage.get("workspace") or "Personal",
        "plan": usage.get("plan"),
        "id": row.get("accountID"),
        "appLogin": bool(row.get("active")),
        "running": int(row.get("running") or 0),
        "fast": choices.get(row.get("slot")),  # None: follows the default
        "ok": usage.get("ok", False),
        "reason": usage.get("reason"),
        "checkedAt": usage.get("at"),
        "windows": windows,
    }


def fast_view() -> dict:
    return {"on": settings.default_fast()}


def remove_account(slot: object, account_id: object) -> tuple[HTTPStatus, dict]:
    """Removes one extra account (pool.remove checks the id again, refuses the main
    login and an account with running jobs, and leaves threads alone)."""
    rows = {row["slot"]: row for row in accounts()["rows"]}
    row = rows.get(slot) if isinstance(slot, str) and SLOT.match(slot) else None
    if row is None or not isinstance(account_id, str) or not ACCOUNT_ID.match(account_id):
        return HTTPStatus.BAD_REQUEST, {"error": "unknown account"}
    if row["appLogin"]:
        return HTTPStatus.CONFLICT, {"error": "This is your main Codex login (~/.codex); it stays."}
    if row["running"]:
        return HTTPStatus.CONFLICT, {"error": "Jobs are running on this account. Stop them first."}
    ok, message = pool.remove(slot, account_id)
    if not ok:
        return HTTPStatus.CONFLICT, {"error": message}
    try:
        settings.set_account_fast(slot, None)  # a later account with this number starts on the default
    except OSError:
        pass
    return HTTPStatus.OK, {"ok": True, "removed": f"{row['email']} ({row['workspace']})"}


class Handler(BaseHTTPRequestHandler):
    server_version = "cross-agent-ui"
    board: Board
    token: str
    port: int

    def log_message(self, *_args) -> None:  # quiet: the terminal is not the place for request logs
        pass

    def trusted_host(self) -> bool:
        return self.headers.get("Host", "") in (f"127.0.0.1:{self.port}", f"localhost:{self.port}")

    def send(self, status: HTTPStatus, body: bytes, kind: str, cache: str = "no-store") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                         "img-src 'self' data:; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def reply(self, payload: dict, status: HTTPStatus = HTTPStatus.OK) -> None:
        self.send(status, json.dumps(payload).encode(), "application/json")

    def api_allowed(self) -> bool:
        if not self.trusted_host() or not secrets.compare_digest(self.headers.get("X-Cross-Agent-Token", ""), self.token):
            self.reply({"error": "forbidden"}, HTTPStatus.FORBIDDEN)
            return False
        return True

    def do_GET(self) -> None:
        if not self.trusted_host():
            self.reply({"error": "forbidden"}, HTTPStatus.FORBIDDEN)
        elif self.path == "/":
            page = PAGE.read_text(encoding="utf-8").replace("__CROSS_AGENT_TOKEN__", self.token)
            self.send(HTTPStatus.OK, page.encode(), "text/html; charset=utf-8")
        elif self.path in ("/icons/codex.png", "/icons/agy.png"):
            image = self.board.icon(self.path.split("/")[-1].removesuffix(".png"))
            if image:
                self.send(HTTPStatus.OK, image, "image/png", "private, max-age=3600")
            else:
                self.reply({"error": "not installed"}, HTTPStatus.NOT_FOUND)
        elif self.path == "/api/ping":
            self.reply({"app": "cross-agent-ui"})
        elif self.path == "/api/state":
            if self.api_allowed():
                self.reply(self.board.state())
        else:
            self.reply({"error": "not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if not self.api_allowed():
            return
        try:
            length = min(int(self.headers.get("Content-Length") or 0), 4096)
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            self.reply({"error": "bad request"}, HTTPStatus.BAD_REQUEST)
            return
        if self.path == "/api/fast" and isinstance(body.get("on"), bool):
            settings.set_fast_mode(body["on"])
            self.reply(fast_view())
        elif self.path == "/api/fast" and isinstance(body.get("slot"), str) and "value" in body \
                and (body["value"] is None or isinstance(body["value"], bool)):
            if body["slot"] not in {row["slot"] for row in accounts()["rows"]}:
                self.reply({"error": "unknown account"}, HTTPStatus.BAD_REQUEST)
                return
            settings.set_account_fast(body["slot"], body["value"])
            self.reply({"ok": True})
        elif self.path == "/api/stop" and isinstance(body.get("thread"), str) and THREAD_ID.match(body["thread"]):
            self.board.stop(body["thread"])
            self.reply({"ok": True}, HTTPStatus.ACCEPTED)
        elif self.path == "/api/stop" and isinstance(body.get("pid"), int) and body["pid"] > 0:
            self.board.stop(str(body["pid"]))  # a job whose thread doesn't exist yet: `cross-agent stop <pid>`
            self.reply({"ok": True}, HTTPStatus.ACCEPTED)
        elif self.path == "/api/refresh":
            self.board.refresh()
            self.reply({"ok": True}, HTTPStatus.ACCEPTED)
        elif self.path == "/api/accounts/add":
            slot = body.get("slot")
            known = {row["slot"] for row in accounts()["rows"]}
            if slot is not None and not (isinstance(slot, str) and SLOT.match(slot) and slot in known):
                self.reply({"error": "unknown account"}, HTTPStatus.BAD_REQUEST)
            elif self.board.add_account(slot):
                self.reply({"ok": True}, HTTPStatus.ACCEPTED)
            else:
                self.reply({"error": "a sign-in is already open"}, HTTPStatus.CONFLICT)
        elif self.path == "/api/accounts/remove":
            if self.board.adding and self.board.adding.get("running"):
                self.reply({"error": "Finish the open sign-in first."}, HTTPStatus.CONFLICT)
                return
            status, payload = remove_account(body.get("slot"), body.get("id"))
            self.reply(payload, status)
        else:
            self.reply({"error": "bad request"}, HTTPStatus.BAD_REQUEST)


def already_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1) as response:
            return json.load(response).get("app") == "cross-agent-ui"
    except (OSError, ValueError):
        return False


def main(argv: list[str]) -> int:
    port, open_page = DEFAULT_PORT, True
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg == "--port" and args and args[0].isdigit():
            port = int(args.pop(0))
        elif arg == "--no-open":
            open_page = False
        else:
            print("Usage: cross-agent ui [--port 47613] [--no-open]", file=sys.stderr)
            return 2
    if already_running(port):
        url = f"http://127.0.0.1:{port}/"
        print(f"cross-agent: the page is already running at {url}")
        if open_page:
            webbrowser.open(url)
        return 0
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)  # the port belongs to something else
    board = Board()
    Handler.board, Handler.token, Handler.port = board, secrets.token_urlsafe(24), server.server_address[1]
    threading.Thread(target=board.agy_loop, daemon=True).start()
    url = f"http://127.0.0.1:{Handler.port}/"
    print(f"cross-agent: page running at {url} (Ctrl-C to close it)")
    sys.stdout.flush()
    if open_page:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
