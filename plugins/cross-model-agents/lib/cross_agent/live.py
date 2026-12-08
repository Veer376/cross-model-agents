"""Control persistent Codex App Server threads from automation.

Commands return one JSON object on stdout. The controller daemon and its App
Server child are started on demand and remain local to the current user.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import queue
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path


VERSION = "0.2.1"
SOURCE = "codex-agent-controller"
DEFAULT_MODEL = None  # None: the model from the user's Codex config
MAX_MESSAGE_BYTES = 1_048_576
START_TIMEOUT_SECONDS = 12
RPC_TIMEOUT_SECONDS = 30


class ControllerError(RuntimeError):
    pass


class RpcError(ControllerError):
    def __init__(self, method: str, error):
        super().__init__(f"{method} failed: {json.dumps(error, ensure_ascii=False)}")
        self.method = method
        self.error = error


def default_state_dir() -> Path:
    configured = os.environ.get("CROSS_AGENT_LIVE_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    return (Path(os.environ.get("CROSS_AGENT_HOME") or Path.home() / ".cross-model-agents") / "live").resolve()
    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    return (codex_home / "codex-agent-controller").resolve()


def state_paths(state_dir: Path) -> dict[str, Path]:
    return {
        "socket": state_dir / "controller.sock",
        "pid": state_dir / "controller.pid",
        "lock": state_dir / "controller.lock",
        "log": state_dir / "controller.log",
        "app_log": state_dir / "app-server.log",
        "threads": state_dir / "threads.json",
    }


def ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)


def read_pid(path: Path) -> int | None:
    try:
        value = int(path.read_text(encoding="utf-8").strip())
        return value if value > 0 else None
    except (OSError, ValueError):
        return None


def process_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def receive_line(stream) -> dict:
    line = stream.readline(MAX_MESSAGE_BYTES + 1)
    if not line:
        raise ControllerError("connection closed before a response was received")
    if len(line) > MAX_MESSAGE_BYTES:
        raise ControllerError("controller message exceeds 1 MiB")
    try:
        value = json.loads(line)
    except json.JSONDecodeError as error:
        raise ControllerError(f"invalid JSON response: {error}") from error
    if not isinstance(value, dict):
        raise ControllerError("controller response is not an object")
    return value


def request_controller(state_dir: Path, payload: dict, timeout: float) -> dict:
    sock_path = state_paths(state_dir)["socket"]
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(timeout)
    try:
        client.connect(str(sock_path))
        stream = client.makefile("rwb", buffering=0)
        stream.write((json.dumps(payload, separators=(",", ":")) + "\n").encode())
        return receive_line(stream)
    finally:
        client.close()


def controller_running(state_dir: Path) -> bool:
    try:
        result = request_controller(state_dir, {"op": "ping"}, 0.5)
        return result.get("ok") is True
    except (OSError, ControllerError, TimeoutError):
        return False


def log_tail(path: Path, lines: int = 20) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


def ensure_controller(state_dir: Path) -> None:
    ensure_private_dir(state_dir)
    paths = state_paths(state_dir)
    with paths["lock"].open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if controller_running(state_dir):
            return

        pid = read_pid(paths["pid"])
        if process_alive(pid):
            deadline = time.monotonic() + START_TIMEOUT_SECONDS
            while time.monotonic() < deadline:
                if controller_running(state_dir):
                    return
                time.sleep(0.1)
            raise ControllerError(f"controller process {pid} is alive but unavailable")

        for stale in (paths["pid"], paths["socket"]):
            try:
                stale.unlink()
            except FileNotFoundError:
                pass

        with paths["log"].open("ab", buffering=0) as log:
            process = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "_serve", "--state-dir", str(state_dir)],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )

        deadline = time.monotonic() + START_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if controller_running(state_dir):
                return
            if process.poll() is not None:
                break
            time.sleep(0.1)
        detail = log_tail(paths["log"])
        suffix = f"\n{detail}" if detail else ""
        raise ControllerError(f"controller failed to start{suffix}")


class AppServer:
    def __init__(self, codex_bin: str, log_path: Path):
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: dict[int, queue.Queue] = {}
        self._next_id = 1
        self._notification = threading.Condition()
        self._generation = 0
        self._closed = False
        self._log = log_path.open("ab", buffering=0)
        self._process = subprocess.Popen(
            [codex_bin, "app-server", "--stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._log,
            text=True,
            bufsize=1,
        )
        if self._process.stdin is None or self._process.stdout is None:
            raise ControllerError("failed to open App Server pipes")
        self._reader = threading.Thread(target=self._read_loop, name="codex-app-server-reader", daemon=True)
        self._reader.start()
        self.call(
            "initialize",
            {
                "clientInfo": {
                    "name": SOURCE,
                    "title": "Codex Agent Controller",
                    "version": VERSION,
                }
            },
        )
        self.notify("initialized", {})

    def _send(self, message: dict) -> None:
        data = json.dumps(message, separators=(",", ":"), ensure_ascii=False) + "\n"
        with self._write_lock:
            if self._closed or self._process.poll() is not None:
                raise ControllerError("App Server is not running")
            self._process.stdin.write(data)
            self._process.stdin.flush()

    def call(self, method: str, params: dict | None = None, timeout: float = RPC_TIMEOUT_SECONDS):
        response_queue: queue.Queue = queue.Queue(maxsize=1)
        with self._pending_lock:
            request_id = self._next_id
            self._next_id += 1
            self._pending[request_id] = response_queue
        try:
            self._send({"method": method, "id": request_id, "params": params or {}})
            try:
                response = response_queue.get(timeout=timeout)
            except queue.Empty as error:
                raise ControllerError(f"{method} timed out after {timeout:g} seconds") from error
        finally:
            with self._pending_lock:
                self._pending.pop(request_id, None)
        if "error" in response:
            raise RpcError(method, response["error"])
        return response.get("result")

    def notify(self, method: str, params: dict | None = None) -> None:
        self._send({"method": method, "params": params or {}})

    def generation(self) -> int:
        with self._notification:
            return self._generation

    def wait_for_event(self, generation: int, timeout: float) -> int:
        with self._notification:
            self._notification.wait_for(lambda: self._generation != generation or self._closed, timeout)
            return self._generation

    def _read_loop(self) -> None:
        try:
            for line in self._process.stdout:
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(message, dict):
                    continue
                if "method" in message and "id" in message:
                    self._reject_server_request(message)
                    continue
                if "id" in message:
                    with self._pending_lock:
                        target = self._pending.get(message["id"])
                    if target:
                        target.put(message)
                    continue
                with self._notification:
                    self._generation += 1
                    self._notification.notify_all()
        finally:
            self._closed = True
            failure = {"error": {"code": -32000, "message": "App Server exited"}}
            with self._pending_lock:
                targets = list(self._pending.values())
            for target in targets:
                try:
                    target.put_nowait(failure)
                except queue.Full:
                    pass
            with self._notification:
                self._generation += 1
                self._notification.notify_all()

    def _reject_server_request(self, request: dict) -> None:
        method = request.get("method", "unknown")
        self._send(
            {
                "id": request["id"],
                "error": {
                    "code": -32001,
                    "message": f"{SOURCE} cannot resolve server request {method}",
                },
            }
        )

    def close(self) -> None:
        self._closed = True
        if self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=5)
        self._log.close()


def text_input(prompt: str) -> list[dict]:
    if not isinstance(prompt, str) or not prompt.strip():
        raise ControllerError("prompt must be non-empty")
    return [{"type": "text", "text": prompt}]


def sandbox_policy(mode: str, cwd: str) -> dict:
    if mode == "read-only":
        return {"type": "readOnly", "networkAccess": False}
    if mode == "workspace-write":
        return {"type": "workspaceWrite", "writableRoots": [cwd], "networkAccess": False}
    raise ControllerError(f"unsupported sandbox: {mode}")


def status_type(thread: dict) -> str:
    value = thread.get("status")
    return value.get("type", "unknown") if isinstance(value, dict) else str(value or "unknown")


def agent_message(turn: dict) -> str | None:
    for item in reversed(turn.get("items") or []):
        if item.get("type") == "agentMessage" and item.get("text"):
            return item["text"]
    return None


def summarize_turn(turn: dict | None) -> dict | None:
    if not turn:
        return None
    result = {
        "turnId": turn.get("id"),
        "status": turn.get("status"),
        "agentMessage": agent_message(turn),
    }
    if turn.get("error") is not None:
        result["error"] = turn["error"]
        if hit_usage_limit(turn["error"]):
            # The thread is intact; `cross-agent continue <threadId>` continues it on
            # another pooled account.
            result["usageLimit"] = True
    return result


def hit_usage_limit(error) -> bool:
    text = json.dumps(error, ensure_ascii=False).lower()
    return "usage limit" in text or "usagelimit" in text or "purchase more credits" in text


def select_turn(thread: dict, turn_id: str | None = None, active_only: bool = False) -> dict:
    turns = thread.get("turns") or []
    if turn_id:
        for turn in turns:
            if turn.get("id") == turn_id:
                return turn
        raise ControllerError(f"turn not found: {turn_id}")
    if active_only:
        for turn in reversed(turns):
            if turn.get("status") == "inProgress":
                return turn
        raise ControllerError("thread has no active turn")
    if not turns:
        raise ControllerError("thread has no turns")
    return turns[-1]


def summarize_thread(thread: dict) -> dict:
    turns = thread.get("turns") or []
    state = {
        "threadId": thread.get("id"),
        "name": thread.get("name"),
        "cwd": thread.get("cwd"),
        "status": status_type(thread),
        "activeFlags": (thread.get("status") or {}).get("activeFlags", [])
        if isinstance(thread.get("status"), dict)
        else [],
        "latestTurn": summarize_turn(turns[-1] if turns else None),
    }
    return state


def find_turn(thread: dict, turn_id: str) -> dict | None:
    for turn in thread.get("turns") or []:
        if turn.get("id") == turn_id:
            return turn
    return None


class Controller:
    def __init__(self, app: AppServer, shutdown: threading.Event, registry_path: Path):
        self.app = app
        self.shutdown = shutdown
        self.registry_path = registry_path
        self.registry_lock = threading.Lock()
        self.registry = self._load_registry()

    def _load_registry(self) -> dict:
        try:
            value = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"threads": {}}
        if not isinstance(value, dict) or not isinstance(value.get("threads"), dict):
            return {"threads": {}}
        return value

    def _save_registry(self) -> None:
        temporary = self.registry_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.registry, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        temporary.chmod(0o600)
        os.replace(temporary, self.registry_path)

    def update_record(self, thread_id: str, **values) -> dict:
        with self.registry_lock:
            record = self.registry["threads"].setdefault(thread_id, {})
            record.update(values)
            record["updatedAt"] = time.time()
            self._save_registry()
            return dict(record)

    def record(self, thread_id: str) -> dict:
        with self.registry_lock:
            return dict(self.registry["threads"].get(thread_id) or {})

    def read_thread(self, thread_id: str) -> dict:
        result = self.app.call("thread/read", {"threadId": thread_id, "includeTurns": True})
        return result["thread"]

    def ensure_loaded(self, thread_id: str) -> dict:
        thread = self.read_thread(thread_id)
        if status_type(thread) == "notLoaded":
            result = self.app.call("thread/resume", {"threadId": thread_id})
            thread = result["thread"]
        return thread

    def start_turn(self, thread_id: str, payload: dict, cwd: str) -> dict:
        params = {
            "threadId": thread_id,
            "input": text_input(payload["prompt"]),
            "approvalPolicy": "never",
        }
        if payload.get("model"):
            params["model"] = payload["model"]
        effort = payload.get("effort")
        if effort:
            params["effort"] = effort
        mode = payload.get("sandbox")
        if mode:
            params["sandboxPolicy"] = sandbox_policy(mode, cwd)
        result = self.app.call("turn/start", params)
        return result["turn"]

    def handle(self, payload: dict) -> dict:
        operation = payload.get("op")
        if operation == "ping":
            return {"ok": True, "operation": "ping", "pid": os.getpid(), "version": VERSION}
        if operation == "server-stop":
            self.shutdown.set()
            return {"ok": True, "operation": operation, "stopping": True}
        if operation == "start":
            return self.start(payload)
        if operation == "follow-up":
            return self.follow_up(payload)
        if operation == "steer":
            return self.steer(payload)
        if operation == "status":
            return self.status(payload)
        if operation == "wait":
            return self.wait(payload)
        if operation == "interrupt":
            return self.interrupt(payload)
        if operation == "list":
            return self.list_threads(payload)
        raise ControllerError(f"unknown operation: {operation}")

    def start(self, payload: dict) -> dict:
        cwd_path = Path(payload["cwd"]).expanduser().resolve()
        if not cwd_path.is_dir():
            raise ControllerError(f"cwd is not a directory: {cwd_path}")
        mode = payload.get("sandbox") or "read-only"
        model = payload.get("model") or DEFAULT_MODEL
        params = {
            "cwd": str(cwd_path),
            "sandbox": mode,
            **({"model": model} if model else {}),
            "approvalPolicy": "never",
            "ephemeral": False,
            "serviceName": SOURCE,
            "threadSource": SOURCE,
        }
        thread = self.app.call("thread/start", params)["thread"]
        turn_payload = dict(payload)
        turn_payload["sandbox"] = mode
        turn_payload["model"] = model
        turn = self.start_turn(thread["id"], turn_payload, str(cwd_path))
        self.update_record(
            thread["id"],
            cwd=str(cwd_path),
            effort=payload.get("effort"),
            sandbox=mode,
            model=model,
            activeTurnId=turn["id"],
            createdAt=time.time(),
        )
        return {
            "ok": True,
            "operation": "start",
            "threadId": thread["id"],
            **(summarize_turn(turn) or {}),
            "cwd": str(cwd_path),
            "sandbox": mode,
            "model": model,
            "effort": payload.get("effort"),
        }

    def follow_up(self, payload: dict) -> dict:
        thread = self.ensure_loaded(payload["threadId"])
        if status_type(thread) == "active":
            raise ControllerError("thread is active; use steer or wait before starting a follow-up")
        cwd = str(Path(payload.get("cwd") or thread["cwd"]).expanduser().resolve())
        previous = self.record(thread["id"])
        model = payload.get("model") or previous.get("model")
        turn_payload = dict(payload)
        if model:
            turn_payload["model"] = model
        turn = self.start_turn(thread["id"], turn_payload, cwd)
        self.update_record(
            thread["id"],
            cwd=cwd,
            effort=payload.get("effort") or previous.get("effort"),
            sandbox=payload.get("sandbox") or previous.get("sandbox"),
            model=model,
            activeTurnId=turn["id"],
        )
        return {
            "ok": True,
            "operation": "follow-up",
            "threadId": thread["id"],
            **(summarize_turn(turn) or {}),
        }

    def steer(self, payload: dict) -> dict:
        thread = self.ensure_loaded(payload["threadId"])
        turn_id = payload.get("turnId") or self.record(thread["id"]).get("activeTurnId")
        if not turn_id:
            turn_id = select_turn(thread, active_only=True)["id"]
        result = self.app.call(
            "turn/steer",
            {
                "threadId": thread["id"],
                "expectedTurnId": turn_id,
                "input": text_input(payload["prompt"]),
            },
        )
        return {
            "ok": True,
            "operation": "steer",
            "threadId": thread["id"],
            "turnId": result.get("turnId", turn_id),
            "accepted": True,
        }

    def status(self, payload: dict) -> dict:
        thread = self.read_thread(payload["threadId"])
        record = self.record(thread["id"])
        preferred_id = record.get("activeTurnId")
        preferred = find_turn(thread, preferred_id) if preferred_id else None
        if preferred and preferred.get("status") != "inProgress":
            self.update_record(thread["id"], activeTurnId=None)
            preferred_id = None
        elif preferred_id and preferred is None and status_type(thread) != "active":
            self.update_record(thread["id"], activeTurnId=None)
            preferred_id = None
        result = summarize_thread(thread)
        if preferred_id:
            result["latestTurn"] = summarize_turn(preferred) or {
                "turnId": preferred_id,
                "status": "inProgress",
                "agentMessage": None,
            }
        return {"ok": True, "operation": "status", **result}

    def wait(self, payload: dict) -> dict:
        timeout = float(payload.get("timeout", 120))
        if timeout < 0:
            raise ControllerError("timeout must be non-negative")
        deadline = time.monotonic() + timeout
        explicit_target = payload.get("turnId")
        target_id = explicit_target or self.record(payload["threadId"]).get("activeTurnId")
        generation = self.app.generation()
        while True:
            thread = self.read_thread(payload["threadId"])
            turn = find_turn(thread, target_id) if target_id else None
            if turn is None and target_id is None:
                turn = select_turn(thread)
                target_id = turn["id"]
            if turn is None and not explicit_target and status_type(thread) != "active":
                if self.record(thread["id"]).get("activeTurnId") == target_id:
                    self.update_record(thread["id"], activeTurnId=None)
                turn = select_turn(thread)
                target_id = turn["id"]
            if turn is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {
                        "ok": True,
                        "operation": "wait",
                        "threadId": thread["id"],
                        "turnId": target_id,
                        "status": "timeout",
                    }
                generation = self.app.wait_for_event(generation, min(remaining, 0.25))
                continue
            if turn.get("status") != "inProgress":
                if self.record(thread["id"]).get("activeTurnId") == turn["id"]:
                    self.update_record(thread["id"], activeTurnId=None)
                return {
                    "ok": True,
                    "operation": "wait",
                    "threadId": thread["id"],
                    **(summarize_turn(turn) or {}),
                }
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {
                    "ok": True,
                    "operation": "wait",
                    "threadId": thread["id"],
                    "turnId": turn["id"],
                    "status": "timeout",
                }
            generation = self.app.wait_for_event(generation, min(remaining, 1.0))

    def interrupt(self, payload: dict) -> dict:
        thread = self.ensure_loaded(payload["threadId"])
        turn_id = payload.get("turnId") or self.record(thread["id"]).get("activeTurnId")
        if not turn_id:
            turn_id = select_turn(thread, active_only=True)["id"]
        self.app.call("turn/interrupt", {"threadId": thread["id"], "turnId": turn_id})
        return {
            "ok": True,
            "operation": "interrupt",
            "threadId": thread["id"],
            "turnId": turn_id,
            "accepted": True,
        }

    def list_threads(self, payload: dict) -> dict:
        limit = int(payload.get("limit", 20))
        if limit < 1 or limit > 100:
            raise ControllerError("limit must be between 1 and 100")
        wanted_cwd = str(Path(payload["cwd"]).expanduser().resolve()) if payload.get("cwd") else None
        with self.registry_lock:
            records = [(thread_id, dict(record)) for thread_id, record in self.registry["threads"].items()]
        records.sort(key=lambda item: item[1].get("updatedAt", 0), reverse=True)
        managed = []
        for thread_id, record in records:
            if wanted_cwd and record.get("cwd") != wanted_cwd:
                continue
            try:
                status = self.status({"threadId": thread_id})
                managed.append({key: value for key, value in status.items() if key not in {"ok", "operation"}})
            except RpcError:
                managed.append(
                    {
                        "threadId": thread_id,
                        "name": None,
                        "cwd": record.get("cwd"),
                        "status": "unavailable",
                        "activeFlags": [],
                        "latestTurn": None,
                    }
                )
            if len(managed) >= limit:
                break
        return {
            "ok": True,
            "operation": "list",
            "threads": managed,
        }


def send_response(connection: socket.socket, response: dict) -> None:
    connection.sendall((json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n").encode())


def handle_connection(connection: socket.socket, controller: Controller) -> None:
    try:
        stream = connection.makefile("rb")
        payload = receive_line(stream)
        try:
            result = controller.handle(payload)
        except Exception as error:  # return operational errors to the calling agent
            result = {"ok": False, "error": str(error), "operation": payload.get("op")}
        send_response(connection, result)
    except Exception as error:
        try:
            send_response(connection, {"ok": False, "error": str(error)})
        except OSError:
            pass
    finally:
        connection.close()


def serve(state_dir: Path) -> int:
    ensure_private_dir(state_dir)
    paths = state_paths(state_dir)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from contract import codex_bin as find_codex, tool_environment
    os.environ["PATH"] = tool_environment()["PATH"]  # codex is a Node script
    codex_bin = os.environ.get("CODEX_AGENT_CODEX_BIN") or find_codex()
    if not codex_bin:
        raise ControllerError("codex is not installed or not on PATH")

    try:
        paths["socket"].unlink()
    except FileNotFoundError:
        pass

    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(paths["socket"]))
    paths["socket"].chmod(0o600)
    server.listen(32)
    server.settimeout(0.5)
    paths["pid"].write_text(f"{os.getpid()}\n", encoding="utf-8")
    paths["pid"].chmod(0o600)

    shutdown = threading.Event()

    def request_shutdown(_signum, _frame):
        shutdown.set()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)
    app = AppServer(codex_bin, paths["app_log"])
    controller = Controller(app, shutdown, paths["threads"])
    workers: list[threading.Thread] = []
    try:
        while not shutdown.is_set():
            try:
                connection, _ = server.accept()
            except socket.timeout:
                continue
            worker = threading.Thread(target=handle_connection, args=(connection, controller), daemon=True)
            worker.start()
            workers.append(worker)
            workers = [item for item in workers if item.is_alive()]
    finally:
        server.close()
        app.close()
        for worker in workers:
            worker.join(timeout=1)
        try:
            if read_pid(paths["pid"]) == os.getpid():
                paths["pid"].unlink()
        except FileNotFoundError:
            pass
        try:
            paths["socket"].unlink()
        except FileNotFoundError:
            pass
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cross-agent live", description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=default_state_dir())
    commands = parser.add_subparsers(dest="command", required=True)

    start = commands.add_parser("start", help="start a thread and its first turn")
    start.add_argument("--cwd", required=True)
    start.add_argument("--effort")
    start.add_argument("--model", default=DEFAULT_MODEL)
    start.add_argument("--sandbox", choices=("read-only", "workspace-write"), default="read-only")
    start.add_argument("prompt")

    follow = commands.add_parser("follow-up", help="start another turn on an idle thread")
    follow.add_argument("thread_id")
    follow.add_argument("prompt")
    follow.add_argument("--cwd")
    follow.add_argument("--effort")
    follow.add_argument("--model")
    follow.add_argument("--sandbox", choices=("read-only", "workspace-write"))

    steer = commands.add_parser("steer", help="append input to an active turn")
    steer.add_argument("thread_id")
    steer.add_argument("prompt")
    steer.add_argument("--turn-id")

    status = commands.add_parser("status", help="read current thread and turn status")
    status.add_argument("thread_id")

    waiter = commands.add_parser("wait", help="wait for a turn to finish without stopping it on timeout")
    waiter.add_argument("thread_id")
    waiter.add_argument("--turn-id")
    waiter.add_argument("--timeout", type=float, default=120)

    interrupt = commands.add_parser("interrupt", help="interrupt an active turn")
    interrupt.add_argument("thread_id")
    interrupt.add_argument("--turn-id")

    listing = commands.add_parser("list", help="list recent controller-owned threads")
    listing.add_argument("--limit", type=int, default=20)
    listing.add_argument("--cwd")

    commands.add_parser("server-status", help="report whether the local controller daemon is running")
    commands.add_parser("server-stop", help="stop the local controller daemon and App Server child")

    internal = commands.add_parser("_serve", help=argparse.SUPPRESS)
    internal.add_argument("--state-dir", type=Path, required=True)
    return parser


def command_payload(args) -> dict:
    payload = {"op": args.command}
    for source, target in (
        ("thread_id", "threadId"),
        ("turn_id", "turnId"),
        ("prompt", "prompt"),
        ("cwd", "cwd"),
        ("effort", "effort"),
        ("model", "model"),
        ("sandbox", "sandbox"),
        ("timeout", "timeout"),
        ("limit", "limit"),
    ):
        value = getattr(args, source, None)
        if value is not None:
            payload[target] = value
    return payload


def print_result(result: dict) -> None:
    json.dump(result, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "_serve":
        return serve(args.state_dir.expanduser().resolve())

    state_dir = args.state_dir.expanduser().resolve()
    try:
        if args.command == "server-status":
            if not controller_running(state_dir):
                print_result({"ok": True, "operation": "server-status", "running": False})
                return 0
            result = request_controller(state_dir, {"op": "ping"}, 2)
            result.update({"operation": "server-status", "running": True})
            print_result(result)
            return 0

        if args.command == "server-stop" and not controller_running(state_dir):
            print_result({"ok": True, "operation": "server-stop", "running": False})
            return 0

        ensure_controller(state_dir)
        payload = command_payload(args)
        timeout = float(payload.get("timeout", RPC_TIMEOUT_SECONDS)) + 10 if args.command == "wait" else RPC_TIMEOUT_SECONDS
        result = request_controller(state_dir, payload, timeout)
        print_result(result)
        return 0 if result.get("ok") else 1
    except (ControllerError, OSError, TimeoutError) as error:
        print_result({"ok": False, "operation": args.command, "error": str(error)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
