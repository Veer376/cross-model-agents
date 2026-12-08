import importlib.util
import tempfile
import threading
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).parents[1] / "plugins" / "cross-model-agents" / "lib" / "cross_agent" / "live.py"
SPEC = importlib.util.spec_from_file_location("codex_controller", MODULE_PATH)
controller_module = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(controller_module)


def make_turn(turn_id, status, message=None):
    items = [] if message is None else [{"type": "agentMessage", "text": message}]
    return {"id": turn_id, "status": status, "items": items}


def make_thread(status, turns):
    state = {"type": status}
    if status == "active":
        state["activeFlags"] = []
    return {"id": "thread-1", "cwd": "/tmp/project", "name": None, "status": state, "turns": turns}


class FakeApp:
    def __init__(self, reads):
        self.reads = list(reads)
        self.calls = []
        self.event_generation = 0

    def call(self, method, params, timeout=30):
        self.calls.append((method, params))
        if method == "thread/start":
            return {"thread": make_thread("idle", [])}
        if method == "turn/start":
            return {"turn": make_turn("new", "inProgress")}
        if method == "thread/read":
            value = self.reads.pop(0) if len(self.reads) > 1 else self.reads[0]
            return {"thread": value}
        if method == "turn/steer":
            return {"turnId": params["expectedTurnId"]}
        if method == "turn/interrupt":
            return {}
        raise AssertionError(f"unexpected method: {method}")

    def generation(self):
        return self.event_generation

    def wait_for_event(self, generation, timeout):
        self.event_generation += 1
        return self.event_generation


class ControllerTests(unittest.TestCase):
    def build(self, app):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "threads.json"
        return controller_module.Controller(app, threading.Event(), path)

    def test_start_leaves_the_model_to_codex_config_unless_given(self):
        app = FakeApp([make_thread("idle", [])])
        controller = self.build(app)
        controller.start({"cwd": "/tmp", "prompt": "hello"})
        thread_params = next(params for method, params in app.calls if method == "thread/start")
        turn_params = next(params for method, params in app.calls if method == "turn/start")
        self.assertNotIn("model", thread_params)
        self.assertNotIn("model", turn_params)
        self.assertEqual(thread_params["approvalPolicy"], "never")
        self.assertEqual(turn_params["approvalPolicy"], "never")

        app = FakeApp([make_thread("idle", [])])
        controller = self.build(app)
        result = controller.start({"cwd": "/tmp", "prompt": "hello", "model": "model-a"})
        self.assertEqual(result["model"], "model-a")
        self.assertEqual(next(p for m, p in app.calls if m == "thread/start")["model"], "model-a")
        self.assertEqual(next(p for m, p in app.calls if m == "turn/start")["model"], "model-a")

    def test_follow_up_reuses_model_or_accepts_override(self):
        app = FakeApp([make_thread("idle", [])])
        controller = self.build(app)
        controller.update_record("thread-1", cwd="/tmp", model="model-a", sandbox="read-only")

        controller.follow_up({"threadId": "thread-1", "prompt": "second"})
        controller.follow_up({"threadId": "thread-1", "prompt": "third", "model": "model-b"})

        turns = [params for method, params in app.calls if method == "turn/start"]
        self.assertEqual([turn["model"] for turn in turns], ["model-a", "model-b"])
        self.assertEqual(controller.record("thread-1")["model"], "model-b")

    def test_wait_tracks_accepted_turn_before_thread_read_exposes_it(self):
        old = make_turn("old", "completed", "old answer")
        new_active = make_turn("new", "inProgress")
        new_done = make_turn("new", "completed", "new answer")
        app = FakeApp([
            make_thread("active", [old]),
            make_thread("active", [old, new_active]),
            make_thread("idle", [old, new_done]),
        ])
        controller = self.build(app)
        controller.update_record("thread-1", cwd="/tmp/project", activeTurnId="new")

        result = controller.wait({"threadId": "thread-1", "timeout": 1})

        self.assertEqual(result["turnId"], "new")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["agentMessage"], "new answer")

    def test_status_reports_tracked_turn_during_visibility_race(self):
        app = FakeApp([make_thread("active", [make_turn("old", "completed")])])
        controller = self.build(app)
        controller.update_record("thread-1", cwd="/tmp/project", activeTurnId="new")

        result = controller.status({"threadId": "thread-1"})

        self.assertEqual(result["latestTurn"]["turnId"], "new")
        self.assertEqual(result["latestTurn"]["status"], "inProgress")

    def test_steer_and_interrupt_use_tracked_turn_before_it_is_visible(self):
        thread = make_thread("active", [make_turn("old", "completed")])
        app = FakeApp([thread, thread])
        controller = self.build(app)
        controller.update_record("thread-1", cwd="/tmp/project", activeTurnId="new")

        steered = controller.steer({"threadId": "thread-1", "prompt": "new direction"})
        interrupted = controller.interrupt({"threadId": "thread-1"})

        self.assertEqual(steered["turnId"], "new")
        self.assertEqual(interrupted["turnId"], "new")
        self.assertIn(("turn/steer", {
            "threadId": "thread-1",
            "expectedTurnId": "new",
            "input": [{"type": "text", "text": "new direction"}],
        }), app.calls)
        self.assertIn(("turn/interrupt", {"threadId": "thread-1", "turnId": "new"}), app.calls)

    def test_list_uses_controller_registry(self):
        app = FakeApp([make_thread("idle", [make_turn("done", "completed", "answer")])])
        controller = self.build(app)
        canonical_cwd = str(Path("/tmp/project").resolve())
        controller.update_record("thread-1", cwd=canonical_cwd, activeTurnId=None)

        result = controller.list_threads({"cwd": "/tmp/project", "limit": 5})

        self.assertEqual([item["threadId"] for item in result["threads"]], ["thread-1"])

    def test_sandbox_has_no_unrestricted_mode(self):
        self.assertEqual(
            controller_module.sandbox_policy("read-only", "/tmp/project"),
            {"type": "readOnly", "networkAccess": False},
        )
        with self.assertRaises(controller_module.ControllerError):
            controller_module.sandbox_policy("danger-full-access", "/tmp/project")

    def test_public_parser_exposes_effort_and_model_selection(self):
        args = controller_module.build_parser().parse_args(
            ["start", "--cwd", "/tmp/project", "--effort", "high", "inspect"]
        )

        self.assertEqual(args.effort, "high")
        self.assertEqual(args.model, controller_module.DEFAULT_MODEL)

        custom = controller_module.build_parser().parse_args(
            ["start", "--cwd", "/tmp/project", "--model", "model-b", "inspect"])
        self.assertEqual(custom.model, "model-b")

    def test_usage_limit_failure_is_flagged(self):
        limited = controller_module.summarize_turn({
            "id": "turn-1", "status": "failed", "items": [],
            "error": {"message": "You've hit your usage limit. Try again at 8:40 PM."}})
        other = controller_module.summarize_turn({
            "id": "turn-2", "status": "failed", "items": [], "error": {"message": "stream disconnected"}})

        self.assertTrue(limited["usageLimit"])
        self.assertNotIn("usageLimit", other)


if __name__ == "__main__":
    unittest.main()
