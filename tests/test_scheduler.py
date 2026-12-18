from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from media_op.easel_cli import EaselCliError  # noqa: E402
from media_op.scheduler import MediaScheduler, SchedulerLockError  # noqa: E402

UNIT_TMP = ROOT / "test-artifacts" / "harvest" / "unit-tmp"
UNIT_TMP.mkdir(parents=True, exist_ok=True)


def _tmp_dir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(dir=UNIT_TMP)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class SchedulerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = _tmp_dir()
        self.tmp = Path(self._tmp.name)
        self.state_dir = self.tmp / "state"
        self.state_dir.mkdir()
        self.clock = FakeClock()
        self.notifier_calls: list[tuple[str, str]] = []
        self.notifier_error: Exception | None = None
        self.poll_events: dict[int, dict] = {}
        self.upcoming: list[dict] = []
        self.logged_in: list[str] = ["bilibili"]
        self.poll_error: Exception | None = None

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def cli(self, args: list[str], **kwargs):
        if args[:2] == ["events", "poll"]:
            if self.poll_error is not None:
                raise self.poll_error
            since = int(args[args.index("--since") + 1])
            return self.poll_events.get(since, {"cursor": since, "events": []})
        if args[:2] == ["schedule", "upcoming"]:
            return {"items": list(self.upcoming)}
        if args[:2] == ["accounts", "patrol"]:
            return {"accounts": [], "logged_in": list(self.logged_in), "logged_out": []}
        raise AssertionError(args)

    def notifier(self, prompt: str, key: str) -> dict:
        self.notifier_calls.append((prompt, key))
        if self.notifier_error is not None:
            raise self.notifier_error
        return {"runId": "run_test"}

    def scheduler(self) -> MediaScheduler:
        return MediaScheduler(
            state_dir=self.state_dir,
            cli=self.cli,
            notifier=self.notifier,
            clock=self.clock,
            wall_now=lambda: "2026-12-18T14:00:00+0800",
        )

    def _baseline(self) -> dict:
        self.poll_events[0] = {"cursor": 5, "events": [{"seq": 1, "type": "old.event", "data": {}}]}
        return self.scheduler().tick()

    def test_first_tick_baselines_without_wake(self) -> None:
        self.poll_events[0] = {"cursor": 5, "events": [{"seq": 1, "type": "old.event", "data": {}}]}
        result = self.scheduler().tick()
        self.assertTrue(result["ok"])
        self.assertTrue(result["initialized"])
        self.assertTrue(result["wake"]["baseline"])
        self.assertEqual(result["events_count"], 0)
        self.assertEqual(self.notifier_calls, [])
        state = json.loads((self.state_dir / "scheduler_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["cursor"], 5)
        self.assertTrue(state["initialized"])
        self.assertEqual(state["logged_in"], ["bilibili"])

    def test_tick_processes_new_event_and_wakes_once(self) -> None:
        self._baseline()
        event = {"seq": 9, "type": "schedule.due", "subject": "bilibili", "data": {"title": "测试内容"}}
        self.poll_events[5] = {"cursor": 9, "events": [event]}
        result = self.scheduler().tick()
        self.assertTrue(result["ok"])
        self.assertTrue(result["wake"]["sent"])
        self.assertEqual(len(self.notifier_calls), 1)
        prompt, key = self.notifier_calls[0]
        self.assertIn("schedule.due", prompt)
        self.assertIn("skills/cli-anything-easel/SKILL.md", prompt)
        self.assertTrue(key.startswith("scheduler:9:"))
        state = json.loads((self.state_dir / "scheduler_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["cursor"], 9)
        self.assertEqual(state["last_wake"]["key"], key)
        self.poll_events[9] = {"cursor": 9, "events": []}
        second = self.scheduler().tick()
        self.assertTrue(second["ok"])
        self.assertFalse(second["wake"]["sent"])
        self.assertEqual(len(self.notifier_calls), 1)

    def test_no_events_no_upcoming_is_silent(self) -> None:
        self._baseline()
        result = self.scheduler().tick()
        self.assertTrue(result["ok"])
        self.assertTrue(result["wake"]["skipped"])
        self.assertEqual(self.notifier_calls, [])

    def test_upcoming_wakes_once_and_rewakes_when_changed(self) -> None:
        self._baseline()
        self.upcoming = [{"id": "s1", "title": "B站视频", "date": "2026-12-19", "platform": "bilibili", "status": "idea"}]
        first = self.scheduler().tick()
        self.assertTrue(first["wake"]["sent"])
        self.assertEqual(len(self.notifier_calls), 1)
        self.assertIn("B站视频", self.notifier_calls[0][0])
        second = self.scheduler().tick()
        self.assertTrue(second["wake"]["skipped"])
        self.assertEqual(len(self.notifier_calls), 1)
        self.upcoming = [{"id": "s1", "title": "B站视频（改期）", "date": "2026-12-20", "platform": "bilibili", "status": "idea"}]
        third = self.scheduler().tick()
        self.assertTrue(third["wake"]["sent"])
        self.assertEqual(len(self.notifier_calls), 2)
        self.assertIn("改期", self.notifier_calls[1][0])

    def test_lost_login_wakes_and_clears_after_state_update(self) -> None:
        self.logged_in = ["bilibili", "douyin"]
        self._baseline()
        self.logged_in = ["bilibili"]
        result = self.scheduler().tick()
        self.assertTrue(result["wake"]["sent"])
        self.assertEqual(result["lost_logins"], ["douyin"])
        self.assertIn("douyin", self.notifier_calls[0][0])
        self.assertEqual(len(self.notifier_calls), 1)
        next_result = self.scheduler().tick()
        self.assertFalse(next_result["wake"]["sent"])
        self.assertEqual(len(self.notifier_calls), 1)

    def test_poll_failure_does_not_advance_cursor_or_wake(self) -> None:
        self._baseline()
        self.poll_error = EaselCliError("events poll failed")
        result = self.scheduler().tick()
        self.assertFalse(result["ok"])
        self.assertIn("events poll failed", result["error"])
        self.assertEqual(self.notifier_calls, [])
        state = json.loads((self.state_dir / "scheduler_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["cursor"], 5)

    def test_notify_failure_keeps_cursor_and_retries(self) -> None:
        self._baseline()
        event = {"seq": 9, "type": "schedule.due", "subject": "bilibili", "data": {}}
        self.poll_events[5] = {"cursor": 9, "events": [event]}
        self.notifier_error = RuntimeError("dsbot down")
        first = self.scheduler().tick()
        self.assertFalse(first["ok"])
        self.assertIn("notify failed", first["error"])
        self.assertEqual(len(self.notifier_calls), 1)
        state = json.loads((self.state_dir / "scheduler_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["cursor"], 5)
        self.notifier_error = None
        second = self.scheduler().tick()
        self.assertTrue(second["ok"])
        self.assertTrue(second["wake"]["sent"])
        self.assertEqual(len(self.notifier_calls), 2)
        state = json.loads((self.state_dir / "scheduler_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["cursor"], 9)

    def test_duplicate_wake_key_is_skipped(self) -> None:
        self._baseline()
        event = {"seq": 9, "type": "schedule.due", "subject": "bilibili", "data": {}}
        self.poll_events[5] = {"cursor": 9, "events": [event]}
        self.scheduler().tick()
        state = json.loads((self.state_dir / "scheduler_state.json").read_text(encoding="utf-8"))
        state["cursor"] = 5
        (self.state_dir / "scheduler_state.json").write_text(json.dumps(state), encoding="utf-8")
        again = self.scheduler().tick()
        self.assertTrue(again["ok"])
        self.assertTrue(again["wake"]["skipped"])
        self.assertEqual(again["wake"]["reason"], "duplicate wake key")
        self.assertEqual(len(self.notifier_calls), 1)

    def test_single_instance_lock_rejects_concurrent(self) -> None:
        self.clock.now = 100.0
        (self.state_dir / "scheduler.lock").write_text(json.dumps({"pid": 1, "started_at": 100.0}), encoding="utf-8")
        with self.assertRaises(SchedulerLockError):
            self.scheduler().tick()
        self.assertEqual(self.notifier_calls, [])

    def test_stale_lock_is_cleaned(self) -> None:
        self.clock.now = 1000.0
        (self.state_dir / "scheduler.lock").write_text(json.dumps({"pid": 1, "started_at": 0.0}), encoding="utf-8")
        result = self.scheduler().tick()
        self.assertTrue(result["ok"])
        self.assertFalse((self.state_dir / "scheduler.lock").exists())

    def test_dry_run_does_not_send_or_save_state(self) -> None:
        self._baseline()
        event = {"seq": 9, "type": "schedule.due", "subject": "bilibili", "data": {}}
        self.poll_events[5] = {"cursor": 9, "events": [event]}
        result = self.scheduler().tick(dry_run=True)
        self.assertTrue(result["ok"])
        self.assertFalse(result["wake"]["sent"])
        self.assertIn("prompt_preview", result["wake"])
        self.assertEqual(self.notifier_calls, [])
        state = json.loads((self.state_dir / "scheduler_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["cursor"], 5)

    def test_wake_prompt_contains_all_sections(self) -> None:
        self.logged_in = ["bilibili", "douyin"]
        self._baseline()
        self.logged_in = ["bilibili"]
        self.upcoming = [{"id": "s1", "title": "排期A", "date": "2026-12-19", "platform": "bilibili", "status": "idea"}]
        self.poll_events[5] = {"cursor": 8, "events": [{"seq": 8, "type": "schedule.due", "subject": "bilibili", "data": {"x": 1}}]}
        self.scheduler().tick()
        prompt, key = self.notifier_calls[0]
        self.assertIn("新事件", prompt)
        self.assertIn("登录失效", prompt)
        self.assertIn("临近排期", prompt)
        self.assertIn("排期A", prompt)
        self.assertIn("publish_gate", prompt)
        self.assertTrue(key.startswith("scheduler:"))


if __name__ == "__main__":
    unittest.main()
