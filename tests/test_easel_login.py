from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from media_op.easel_login import (  # noqa: E402
    EaselLoginManager,
    LoginInProgressError,
    normalize_status,
)

UNIT_TMP = ROOT / "test-artifacts" / "harvest" / "unit-tmp"
UNIT_TMP.mkdir(parents=True, exist_ok=True)


class FakeReporter:
    def __init__(self) -> None:
        self.uploads: list[str] = []
        self.reports: list[dict] = []

    def report(self, text: str, *, idempotency_key: str, title: str | None = None, image_path: str | Path | None = None) -> dict:
        if image_path:
            self.uploads.append(str(image_path))
        self.reports.append(
            {"text": text, "title": title, "image_path": image_path, "idempotency_key": idempotency_key}
        )
        return {"runId": f"run_{len(self.reports)}"}


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class LoginManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(dir=UNIT_TMP)
        self.tmp = Path(self._tmp.name)
        self.png = self.tmp / "qr.png"
        self.png.write_bytes(b"fake-png")
        self.state_dir = self.tmp / "state"
        self.reporter = FakeReporter()
        self.clock = FakeClock()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def manager(self, cli, *, feishu=True, timeout=5.0, poll_interval=1.0) -> EaselLoginManager:
        return EaselLoginManager(
            cli=cli,
            reporter=self.reporter if feishu else None,
            state_dir=self.state_dir,
            poll_interval=poll_interval,
            timeout=timeout,
            sleep=self.clock.sleep,
            clock=self.clock,
        )

    def test_begin_qr_ready_sends_qr_and_rejects_duplicate(self) -> None:
        calls: list[list[str]] = []

        def cli(args: list[str]):
            calls.append(args)
            if args[:2] == ["accounts", "login"]:
                return {"state": "starting", "message": "启动中"}
            if args[:2] == ["accounts", "qr"]:
                return {"state": "qr_ready", "qr_ts": 42, "qr_path": str(self.png), "qr_ready": True}
            raise AssertionError(args)

        mgr = self.manager(cli)
        session = mgr.begin("bilibili")
        self.assertEqual(session["state"], "qr_ready")
        self.assertTrue(session["qr_sent"])
        self.assertEqual(len(self.reporter.uploads), 1)
        self.assertEqual(len(self.reporter.reports), 1)
        self.assertIn("run_1", json.dumps(mgr._load_marker("bilibili")))
        with self.assertRaises(LoginInProgressError):
            mgr.begin("bilibili")
        self.assertEqual(sum(1 for c in calls if c[:2] == ["accounts", "login"]), 1)

    def test_wait_sequence_notifies_qr_sms_success_once(self) -> None:
        statuses = [
            {"state": "starting"},
            {"state": "qr_ready", "qr_ts": 7, "qr_path": str(self.png), "qr_ready": True},
            {"state": "qr_ready", "qr_ts": 7, "qr_path": str(self.png), "qr_ready": True},
            {"state": "sms_required", "message": "需要短信验证码"},
            {"state": "success", "message": "登录成功"},
        ]

        def cli(args: list[str]):
            if args[:2] == ["accounts", "qr"]:
                return statuses.pop(0) if statuses else {"state": "success"}
            if args[:2] == ["accounts", "whoami"]:
                return {"loggedIn": True, "name": "测试账号", "avatar": ""}
            raise AssertionError(args)

        mgr = self.manager(cli, timeout=20)
        result = mgr.wait_for_login("bilibili")
        self.assertTrue(result["ok"])
        self.assertEqual(result["state"], "success")
        self.assertEqual(result["whoami"]["name"], "测试账号")
        self.assertEqual(len(self.reporter.uploads), 1)
        report_titles = [r["title"] for r in self.reporter.reports]
        self.assertIn("请扫码登录 · bilibili", report_titles)
        self.assertIn("登录验证码 · bilibili", report_titles)
        self.assertIn("登录成功 · bilibili", report_titles)
        self.assertEqual(len(self.reporter.reports), 3)

    def test_qr_resends_only_when_qr_ts_changes(self) -> None:
        statuses = [
            {"state": "qr_ready", "qr_ts": 1, "qr_path": str(self.png), "qr_ready": True},
            {"state": "qr_ready", "qr_ts": 1, "qr_path": str(self.png), "qr_ready": True},
            {"state": "qr_ready", "qr_ts": 2, "qr_path": str(self.png), "qr_ready": True},
            {"state": "expired", "message": "二维码过期"},
        ]

        def cli(args: list[str]):
            if args[:2] == ["accounts", "qr"]:
                return statuses.pop(0)
            raise AssertionError(args)

        mgr = self.manager(cli)
        for _ in range(4):
            mgr.status("bilibili", notify=True)
        self.assertEqual(len(self.reporter.uploads), 2)
        titles = [r["title"] for r in self.reporter.reports]
        self.assertEqual(titles.count("请扫码登录 · bilibili"), 2)
        self.assertEqual(titles.count("登录未完成 · bilibili"), 1)

    def test_watch_reports_terminal_state_once(self) -> None:
        def cli(args: list[str]):
            if args[:2] == ["accounts", "qr"]:
                return {"state": "success", "message": "登录成功"}
            raise AssertionError(args)

        mgr = self.manager(cli)
        mgr.status("bilibili", notify=True)
        mgr.status("bilibili", notify=True)
        titles = [r["title"] for r in self.reporter.reports]
        self.assertEqual(titles.count("登录成功 · bilibili"), 1)

    def test_submit_sms_and_empty_code(self) -> None:
        calls: list[list[str]] = []

        def cli(args: list[str]):
            calls.append(args)
            return {"ok": True}

        mgr = self.manager(cli)
        result = mgr.submit_sms("bilibili", " 123456 ")
        self.assertTrue(result["ok"])
        self.assertEqual(calls, [["accounts", "sms", "bilibili", "--code", "123456"]])
        with self.assertRaises(ValueError):
            mgr.submit_sms("bilibili", "   ")

    def test_timeout_releases_lock_and_notifies_once(self) -> None:
        def cli(args: list[str]):
            if args[:2] == ["accounts", "login"]:
                return {"state": "starting"}
            if args[:2] == ["accounts", "qr"]:
                return {"state": "starting"}
            raise AssertionError(args)

        mgr = self.manager(cli, timeout=3, poll_interval=2)
        mgr.begin("bilibili")
        self.assertTrue(mgr.is_locked("bilibili"))
        result = mgr.wait_for_login("bilibili")
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "expired")
        self.assertFalse(mgr.is_locked("bilibili"))
        self.assertEqual(len(self.reporter.reports), 1)
        self.assertIn("登录未完成 · bilibili", self.reporter.reports[0]["title"])

    def test_error_state_releases_lock(self) -> None:
        qr_states = [{"state": "starting"}, {"state": "error", "message": "浏览器启动失败"}]

        def cli(args: list[str]):
            if args[:2] == ["accounts", "login"]:
                return {"state": "starting"}
            if args[:2] == ["accounts", "qr"]:
                return qr_states.pop(0)
            raise AssertionError(args)

        mgr = self.manager(cli)
        mgr.begin("bilibili")
        result = mgr.wait_for_login("bilibili")
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "error")
        self.assertFalse(mgr.is_locked("bilibili"))
        self.assertEqual(len(self.reporter.reports), 1)

    def test_success_with_failed_whoami_returns_error(self) -> None:
        def cli(args: list[str]):
            if args[:2] == ["accounts", "qr"]:
                return {"state": "success"}
            if args[:2] == ["accounts", "whoami"]:
                return {"loggedIn": False, "name": "", "avatar": ""}
            raise AssertionError(args)

        mgr = self.manager(cli)
        result = mgr.wait_for_login("bilibili")
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "error")
        self.assertFalse(mgr.is_locked("bilibili"))

    def test_no_feishu_skips_notifications(self) -> None:
        def cli(args: list[str]):
            if args[:2] == ["accounts", "login"]:
                return {"state": "starting"}
            if args[:2] == ["accounts", "qr"]:
                return {"state": "qr_ready", "qr_ts": 1, "qr_path": str(self.png), "qr_ready": True}
            raise AssertionError(args)

        mgr = self.manager(cli, feishu=False)
        session = mgr.begin("bilibili")
        self.assertFalse(session["qr_sent"])
        self.assertEqual(self.reporter.uploads, [])
        self.assertEqual(self.reporter.reports, [])

    def test_stale_lock_is_cleaned(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        lock = self.state_dir / "bilibili.lock"
        lock.write_text(json.dumps({"pid": 1, "started_at": 0}), encoding="utf-8")
        self.clock.now = 100.0

        def cli(args: list[str]):
            if args[:2] == ["accounts", "login"]:
                return {"state": "starting"}
            if args[:2] == ["accounts", "qr"]:
                return {"state": "starting"}
            raise AssertionError(args)

        mgr = self.manager(cli, timeout=5)
        self.assertFalse(mgr.is_locked("bilibili"))
        mgr.begin("bilibili")

    def test_verify_normalizes_fields(self) -> None:
        mgr = self.manager(lambda args: {"loggedIn": True, "name": "Kivi", "avatar": "https://a"})
        result = mgr.verify("bilibili")
        self.assertEqual(result, {"platform": "bilibili", "loggedIn": True, "name": "Kivi", "avatar": "https://a"})

    def test_normalize_status_uses_existing_qr_path(self) -> None:
        result = normalize_status("bilibili", {"state": "qr_ready", "qr_path": str(self.png), "qrTs": 9})
        self.assertTrue(result["qr_ready"])
        self.assertEqual(result["qr_ts"], 9)


if __name__ == "__main__":
    unittest.main()
