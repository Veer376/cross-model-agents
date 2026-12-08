from __future__ import annotations

"""The Codex account pool, the out-of-accounts messages and command routing, on invented
accounts in temporary folders (no real login, no network, no Codex process)."""

import base64
import contextlib
import importlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

LIB = Path(__file__).parents[1] / "plugins" / "cross-model-agents" / "lib" / "cross_agent"
LAUNCHER = Path(__file__).parents[1] / "plugins" / "cross-model-agents" / "bin" / "cross-agent"


def jwt(claims: dict) -> str:
    part = lambda value: base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")
    return f"{part({'alg': 'none'})}.{part(claims)}.sig"


def write_login(path: Path, email: str, workspace: str, user: str, plan: str = "plus") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"auth_mode": "chatgpt", "tokens": {
        "account_id": workspace, "refresh_token": "r", "access_token": jwt({"https://api.openai.com/auth": {"chatgpt_plan_type": plan}}),
        "id_token": jwt({"email": email, "https://api.openai.com/auth": {"chatgpt_user_id": user}})}}))


def usage(used5: int, used_week: int, resets: int | None = None) -> dict:
    now = int(time.time())
    return {"ok": True, "allowed": used5 < 100 and used_week < 100, "plan": "plus", "workspace": None,
            "primary": {"used": used5, "minutes": 300, "resets": resets or now + 3600},
            "secondary": {"used": used_week, "minutes": 10080, "resets": now + 86400 * 3}, "at": now}


class PoolCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.codex = root / "codex-home"
        self.state = root / "state"
        (self.codex / "sessions").mkdir(parents=True)
        (self.codex / "config.toml").write_text("")
        (self.codex / "state_5.sqlite").write_text("")
        self.env = {"CODEX_HOME": str(self.codex), "CROSS_AGENT_HOME": str(self.state), "CODEX_SQLITE_HOME": ""}
        self.saved = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)
        os.environ.pop("CODEX_SQLITE_HOME")
        sys.path.insert(0, str(LIB))
        for name in ("contract", "pool", "settings", "codex_exec", "cli", "jobs"):
            sys.modules.pop(name, None)
        self.pool = importlib.import_module("pool")
        self.probed = []
        self.answers = {}
        self.pool.probe_all = lambda targets: {t["slot"]: self.answers.get(t["slot"], {"ok": False}) for t in targets
                                               if not self.probed.append(t["slot"])}

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        sys.path.remove(str(LIB))

    def extra(self, number: int, email: str, workspace: str, user: str) -> Path:
        home = self.state / "codex" / "homes" / str(number)
        write_login(home / "auth.json", email, workspace, user)
        return home


class AccountsTests(PoolCase):
    def test_main_login_is_account_one_and_duplicates_are_skipped(self):
        write_login(self.codex / "auth.json", "a@example.com", "ws-a", "u1")
        self.extra(2, "b@example.com", "ws-team", "u2")
        self.extra(3, "a@example.com", "ws-a", "u1")  # the same login as the main one
        self.extra(4, "a@example.com", "ws-team", "u1")  # the same email in another workspace: its own account
        found = self.pool.accounts()
        self.assertEqual([a["slot"] for a in found], ["1", "2", "4"])
        self.assertTrue(found[0]["main"])
        self.assertNotIn("refresh_token", json.dumps(found, default=str))

    def test_api_key_login_is_not_poolable(self):
        (self.codex / "auth.json").write_text(json.dumps({"auth_mode": "apikey", "OPENAI_API_KEY": "k"}))
        self.assertEqual(self.pool.accounts(), [])

    def test_extra_home_links_shared_entries_but_never_logins_or_databases(self):
        write_login(self.codex / "auth.json", "a@example.com", "ws-a", "u1")
        home = self.extra(2, "b@example.com", "ws-b", "u2")
        account = next(a for a in self.pool.accounts() if a["slot"] == "2")
        self.pool.prepare_home(account)
        self.assertTrue((home / "sessions").is_symlink())
        self.assertTrue((home / "config.toml").is_symlink())
        self.assertFalse((home / "auth.json").is_symlink())
        self.assertFalse((home / "state_5.sqlite").exists())

    def test_remove_refuses_the_main_login_and_never_follows_links(self):
        write_login(self.codex / "auth.json", "a@example.com", "ws-a", "u1")
        home = self.extra(2, "b@example.com", "ws-b", "u2")
        self.pool.prepare_home(next(a for a in self.pool.accounts() if a["slot"] == "2"))
        ok, message = self.pool.remove("1")
        self.assertFalse(ok)
        self.assertIn("main Codex login", message)
        ok, _ = self.pool.remove("2", "wrong-id")
        self.assertFalse(ok)
        ok, message = self.pool.remove("2")
        self.assertTrue(ok, message)
        self.assertFalse(home.exists())
        self.assertTrue((self.codex / "sessions").is_dir())
        self.assertTrue((self.codex / "auth.json").exists())


class PickTests(PoolCase):
    def setUp(self):
        super().setUp()
        write_login(self.codex / "auth.json", "a@example.com", "ws-a", "u1")
        self.extra(2, "b@example.com", "ws-b", "u2")
        self.extra(3, "c@example.com", "ws-c", "u3")

    def test_picks_most_room_and_only_probes_stale_accounts(self):
        self.answers = {"1": usage(80, 20), "2": usage(10, 30), "3": usage(50, 50)}
        status, chosen = self.pool.pick()
        self.assertEqual((status, chosen["slot"], chosen["headroom"]), (0, "2", 70))
        self.assertEqual(sorted(self.probed), ["1", "2", "3"])
        self.probed.clear()
        self.pool.pick()
        self.assertEqual(self.probed, [])  # fresh cache: no probe

    def test_exclude_pin_and_all_limited(self):
        now = int(time.time())
        self.answers = {"1": usage(100, 20, now + 600), "2": usage(10, 30), "3": usage(100, 40, now + 1200)}
        self.assertEqual(self.pool.pick(exclude={"2"}),
                         (75, {"ok": False, "reason": "all_limited", "resetsAt": now + 600, "signedOut": []}))
        self.assertEqual(self.pool.pick(pinned="3")[0], 75)
        self.assertEqual(self.pool.pick(pinned="c@example.com")[0], 75)
        self.assertEqual(self.pool.pick(exclude={"1", "3"})[1]["slot"], "2")

    def test_unknown_usage_is_tried_last_and_signed_out_is_not_a_limit(self):
        self.answers = {"1": {"ok": False, "reason": "temporarily_unavailable"}, "2": {"ok": True},
                        "3": {"ok": False, "reason": "reauth_required"}}
        status, chosen = self.pool.pick()
        self.assertEqual((status, chosen["headroom"]), (0, 0))  # a failed check never reads as "at its limit"
        self.assertIn(chosen["slot"], {"1", "2"})
        self.assertEqual(self.pool.pick(pinned="3"), (2, {"ok": False, "reason": "signed_out", "slots": ["3"]}))


class MessageTests(PoolCase):
    def test_all_limited_report_gives_first_half_and_retry(self):
        codex_exec = importlib.import_module("codex_exec")
        now = int(time.time())
        rows = [{"slot": str(n), "email": f"{n}@example.com", "workspace": "Personal",
                 "usage": usage(100, 10, now + minutes * 60)} for n, minutes in ((1, 80), (2, 240), (3, 1560))]
        codex_exec.pool_accounts = lambda: rows
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = codex_exec.report_all_limited({}, "01a2b3c4-0000-7000-8000-00000000000a")
        text = stderr.getvalue()
        self.assertEqual(code, 75)
        self.assertIn("the first frees up at", text)
        self.assertIn("half of them (2 of 3)", text)
        self.assertIn("retry after", text)
        self.assertIn('cross-agent continue 01a2b3c4-0000-7000-8000-00000000000a "<prompt>"', text)

    def test_short_wait_skips_resets_further_than_the_limit(self):
        codex_exec = importlib.import_module("codex_exec")
        far = int(time.time()) + 3 * 3600
        codex_exec.pool_accounts = lambda: [{"slot": "1", "usage": usage(100, 10, far)}]
        self.assertIsNone(codex_exec.wait_for_account(None, "/tmp", {"signal": 0}))

    def test_signed_out_gives_the_sign_in_step_not_a_limit(self):
        codex_exec = importlib.import_module("codex_exec")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = codex_exec.give_up({"ok": False, "reason": "signed_out", "slots": ["1", "3"]}, None)
        self.assertEqual(code, 1)
        self.assertIn("codex login", stderr.getvalue())
        self.assertIn("cross-agent accounts reconnect 3", stderr.getvalue())
        self.assertNotIn("usage limit", stderr.getvalue())

    def test_read_only_and_full_access_turn_approvals_off(self):
        codex_exec = importlib.import_module("codex_exec")
        for argv, expected in ((["-s", "read-only", "hi"], 'approval_policy="never"'),
                               (["-s", "danger-full-access", "hi"], 'approval_policy="never"'),
                               (["hi"], "--approve-for-me")):
            self.assertIn(expected, codex_exec.Invocation(argv).first_command(), argv)


class CommandTests(unittest.TestCase):
    def run_cli(self, *args: str) -> tuple[int, str]:
        import subprocess
        done = subprocess.run([sys.executable, str(LAUNCHER), *args], capture_output=True, text=True, timeout=60,
                              env=dict(os.environ, CROSS_AGENT_HOME=tempfile.mkdtemp()))
        return done.returncode, done.stdout + done.stderr

    def test_help_version_and_unknown(self):
        self.assertEqual(self.run_cli("--help")[0], 0)
        code, text = self.run_cli("--version")
        self.assertEqual(code, 0)
        self.assertIn("cross-agent", text)
        self.assertEqual(self.run_cli("bogus")[0], 2)
        code, text = self.run_cli("doctor", "--help")
        self.assertEqual(code, 0)
        self.assertNotIn("Python", text)  # help only; the checks don't run
        code, text = self.run_cli("start", "--provider", "nope", "hi")
        self.assertEqual(code, 2)
        self.assertIn("unknown provider", text)

    def test_every_verb_in_help_is_routed(self):
        cli_text = (LIB / "cli.py").read_text()
        for verb in ("start", "continue", "review", "jobs", "stop", "accounts", "fast", "ui", "threads", "live",
                     "doctor", "link"):
            self.assertIn(f'"{verb}"', cli_text, verb)


if __name__ == "__main__":
    unittest.main()
