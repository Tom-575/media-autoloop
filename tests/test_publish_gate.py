from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from media_op.ledger import PublishLedger, TaskStatus  # noqa: E402
from media_op.publish_gate import PublishGate, PublishGateError, PublishGatePermissionError  # noqa: E402
from media_op.publisher import EaselCliBilibiliAdapter, PublishOutcome, PublishRequest  # noqa: E402

UNIT_TMP = ROOT / "test-artifacts" / "harvest" / "unit-tmp"
UNIT_TMP.mkdir(parents=True, exist_ok=True)


def _tmp_dir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(dir=UNIT_TMP)


class FakeReporter:
    def __init__(self) -> None:
        self.cards: list[dict] = []

    def report_card(self, card: dict, *, idempotency_key: str, title: str | None = None) -> dict:
        self.cards.append({"card": card, "title": title, "idempotency_key": idempotency_key})
        return {"runId": f"run_{len(self.cards)}"}

    def report(self, text: str, *, idempotency_key: str, title: str | None = None) -> dict:
        self.cards.append({"card": text, "title": title, "idempotency_key": idempotency_key})
        return {"runId": f"run_{len(self.cards)}"}


class FakeAdapter:
    platform = "bilibili"

    def __init__(self, *, outcome: PublishOutcome | None = None, error: Exception | None = None, preview: dict | None = None) -> None:
        self.outcome = outcome or PublishOutcome(TaskStatus.PUBLISHED, remote_id="BV1xx411c7mD", public_url="https://www.bilibili.com/video/BV1xx411c7mD")
        self.error = error
        self.preview_result = preview or {"ok": True, "issues": [], "preflight": {"ok": True, "issues": []}}
        self.publish_calls: list[PublishRequest] = []
        self.preview_calls: list[PublishRequest] = []

    def preview(self, req: PublishRequest) -> dict:
        self.preview_calls.append(req)
        return self.preview_result

    def publish(self, req: PublishRequest) -> PublishOutcome:
        self.publish_calls.append(req)
        if self.error is not None:
            raise self.error
        return self.outcome


class AdapterTests(unittest.TestCase):
    def test_stage_media_and_build_command(self) -> None:
        with _tmp_dir() as tmp:
            root = Path(tmp) / "outputs"
            root.mkdir()
            inside = root / "film" / "clip.mp4"
            inside.parent.mkdir()
            inside.write_bytes(b"video")
            outside = Path(tmp) / "outside.mp4"
            outside.write_bytes(b"video2")
            adapter = EaselCliBilibiliAdapter(cli=lambda args: {}, outputs_root=root)
            self.assertEqual(adapter.stage_media(str(inside)), "film/clip.mp4")
            staged = adapter.stage_media(str(outside))
            self.assertTrue(staged.startswith("_publish_media/"))
            self.assertTrue((root / staged).is_file())
            with self.assertRaises(FileNotFoundError):
                adapter.stage_media(str(root / "missing.mp4"))
            req = PublishRequest("k", "c", "main", "bilibili", "main", "标题", staged, description="描述", tags=("AI", "Agent"))
            cmd = adapter.build_command(req)
            self.assertEqual(cmd[:4], ["publish", "submit", "bilibili", "--title"])
            self.assertIn("--body", cmd)
            self.assertIn("--media", cmd)
            self.assertIn("--tags", cmd)
            self.assertEqual(cmd[-1], "--yes")
            self.assertEqual(cmd[cmd.index("--tags") + 1], "AI,Agent")

    def test_preview_reports_preflight_issues(self) -> None:
        calls: list[list[str]] = []

        def cli(args: list[str]):
            calls.append(args)
            return {"dry_run": True, "preflight": {"ok": False, "issues": ["bilibili is not logged in"]}, "request": {"platform": "bilibili"}}

        adapter = EaselCliBilibiliAdapter(cli=cli, outputs_root=UNIT_TMP)
        req = PublishRequest("k", "c", "main", "bilibili", "main", "标题", "clip.mp4")
        preview = adapter.preview(req)
        self.assertFalse(preview["ok"])
        self.assertEqual(preview["issues"], ["bilibili is not logged in"])
        self.assertEqual(calls[0][0], "--dry-run")

    def test_publish_preflight_issues_block_submit(self) -> None:
        calls: list[list[str]] = []
        with _tmp_dir() as tmp:
            root = Path(tmp) / "outputs"
            clip = root / "clip.mp4"
            clip.parent.mkdir(parents=True)
            clip.write_bytes(b"video")

            def cli(args: list[str]):
                calls.append(args)
                if args[:2] == ["publish", "preflight"]:
                    return {"ok": False, "issues": ["bilibili is not logged in"]}
                raise AssertionError("submit must not be called when preflight fails")

            adapter = EaselCliBilibiliAdapter(cli=cli, outputs_root=root)
            outcome = adapter.publish(PublishRequest("k", "c", "main", "bilibili", "main", "标题", str(clip)))
            self.assertEqual(outcome.status, TaskStatus.MANUAL_REQUIRED)
            self.assertIn("preflight failed", outcome.error)
            self.assertEqual(sum(1 for c in calls if c[:2] == ["publish", "submit"]), 0)

    def test_publish_success_parses_bv_from_log(self) -> None:
        calls: list[list[str]] = []
        with _tmp_dir() as tmp:
            root = Path(tmp) / "outputs"
            clip = root / "clip.mp4"
            clip.parent.mkdir(parents=True)
            clip.write_bytes(b"video")

            def cli(args: list[str]):
                calls.append(args)
                if args[:2] == ["publish", "preflight"]:
                    return {"ok": True, "issues": []}
                if args[:2] == ["publish", "submit"]:
                    return {"ok": True, "message": "发布成功", "detail": ""}
                if args[:2] == ["publish", "log"]:
                    return {"tail": ["upload ok", "https://www.bilibili.com/video/BV1xx411c7mD submitted"]}
                raise AssertionError(args)

            adapter = EaselCliBilibiliAdapter(cli=cli, outputs_root=root)
            outcome = adapter.publish(PublishRequest("k", "c", "main", "bilibili", "main", "标题", str(clip)))
            self.assertEqual(outcome.status, TaskStatus.PUBLISHED)
            self.assertEqual(outcome.remote_id, "BV1xx411c7mD")
            self.assertEqual(outcome.public_url, "https://www.bilibili.com/video/BV1xx411c7mD")
            self.assertEqual(sum(1 for c in calls if c[:2] == ["publish", "submit"]), 1)

    def test_publish_failure_returns_failed(self) -> None:
        with _tmp_dir() as tmp:
            root = Path(tmp) / "outputs"
            clip = root / "clip.mp4"
            clip.parent.mkdir(parents=True)
            clip.write_bytes(b"video")

            def cli(args: list[str]):
                if args[:2] == ["publish", "preflight"]:
                    return {"ok": True, "issues": []}
                if args[:2] == ["publish", "submit"]:
                    return {"ok": False, "message": "发布失败", "detail": "上传失败"}
                raise AssertionError(args)

            adapter = EaselCliBilibiliAdapter(cli=cli, outputs_root=root)
            outcome = adapter.publish(PublishRequest("k", "c", "main", "bilibili", "main", "标题", str(clip)))
            self.assertEqual(outcome.status, TaskStatus.FAILED)
            self.assertIn("上传失败", outcome.error)

    def test_publish_async_sms_returns_manual_required(self) -> None:
        with _tmp_dir() as tmp:
            root = Path(tmp) / "outputs"
            clip = root / "clip.mp4"
            clip.parent.mkdir(parents=True)
            clip.write_bytes(b"video")

            def cli(args: list[str]):
                if args[:2] == ["publish", "preflight"]:
                    return {"ok": True, "issues": []}
                if args[:2] == ["publish", "submit"]:
                    return {"async": True, "pending": True, "message": "已启动"}
                if args[:2] == ["publish", "status"]:
                    return {"state": "sms_required", "message": "需要短信验证"}
                raise AssertionError(args)

            adapter = EaselCliBilibiliAdapter(cli=cli, outputs_root=root)
            outcome = adapter.publish(PublishRequest("k", "c", "main", "bilibili", "main", "标题", str(clip)))
            self.assertEqual(outcome.status, TaskStatus.MANUAL_REQUIRED)
            self.assertIn("需要短信验证", outcome.error)


class GateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = _tmp_dir()
        self.tmp = Path(self._tmp.name)
        self.ledger = PublishLedger(":memory:")
        self.feishu = FakeReporter()
        self.adapter = FakeAdapter()
        self.gate = PublishGate(
            self.ledger,
            self.adapter,  # type: ignore[arg-type]
            reporter=self.feishu,  # type: ignore[arg-type]
            payload_dir=self.tmp / "payloads",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _request(self) -> dict[str, Any]:
        return self.gate.request(
            content_id="film-1",
            variant="main",
            platform="bilibili",
            account_id="main",
            title="AI时代的野心",
            media_path=str(self.tmp / "clip.mp4"),
            description="描述",
            tags=["AI", "Agent"],
        )

    def test_request_sends_approval_once_and_binds(self) -> None:
        result = self._request()
        self.assertEqual(result["status"], "awaiting_approval")
        self.assertTrue(result["approval_message_id"].startswith("run_"))
        self.assertEqual(len(self.feishu.cards), 1)
        card_text = str(self.feishu.cards[0]["card"])
        self.assertIn(result["idempotency_key"], card_text)
        self.assertIn("确认发布", card_text)
        self.assertIn("确认提交", card_text)
        self.assertEqual(self.ledger.get_task(result["idempotency_key"]).status, TaskStatus.AWAITING_APPROVAL)
        self.assertTrue(self.gate._payload_path(result["idempotency_key"]).is_file())
        again = self._request()
        self.assertEqual(again["status"], "awaiting_approval")
        self.assertEqual(len(self.feishu.cards), 1)

    def test_execute_before_approval_is_rejected(self) -> None:
        key = self._request()["idempotency_key"]
        with self.assertRaises(PublishGatePermissionError):
            self.gate.execute(key)
        self.assertEqual(self.adapter.publish_calls, [])

    def test_reject_blocks_execute(self) -> None:
        key = self._request()["idempotency_key"]
        result = self.gate.reject(key, rejected_by="ou_user", comment="不行")
        self.assertEqual(result["status"], "rejected")
        with self.assertRaises(PublishGatePermissionError):
            self.gate.execute(key)
        self.assertEqual(self.adapter.publish_calls, [])

    def test_approve_then_execute_publishes_and_notifies(self) -> None:
        key = self._request()["idempotency_key"]
        approved = self.gate.approve(key, approved_by="ou_user", comment="可以")
        self.assertEqual(approved["status"], "approved")
        result = self.gate.execute(key)
        self.assertEqual(result["status"], "published")
        self.assertEqual(result["public_url"], self.adapter.outcome.public_url)
        self.assertTrue(result["notification"]["notified"])
        self.assertEqual(len(self.adapter.publish_calls), 1)
        req = self.adapter.publish_calls[0]
        self.assertEqual(req.title, "AI时代的野心")
        self.assertEqual(req.description, "描述")
        self.assertEqual(req.tags, ("AI", "Agent"))
        self.assertTrue(req.media_path.endswith("clip.mp4"))
        self.assertEqual(len(self.feishu.cards), 2)
        self.assertIn("发布成功", str(self.feishu.cards[1]["card"]))
        self.assertIn(self.adapter.outcome.public_url, str(self.feishu.cards[1]["card"]))

    def test_duplicate_execute_after_published_is_cached(self) -> None:
        key = self._request()["idempotency_key"]
        self.gate.approve(key, approved_by="ou_user")
        self.gate.execute(key)
        cards_after_first = len(self.feishu.cards)
        again = self.gate.execute(key)
        self.assertTrue(again["cached"])
        self.assertEqual(again["status"], "published")
        self.assertEqual(len(self.adapter.publish_calls), 1)
        self.assertEqual(len(self.feishu.cards), cards_after_first)

    def test_failed_outcome_notifies_and_does_not_auto_retry(self) -> None:
        self.adapter.outcome = PublishOutcome(TaskStatus.FAILED, error="上传失败")
        key = self._request()["idempotency_key"]
        self.gate.approve(key, approved_by="ou_user")
        result = self.gate.execute(key)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["notification"]["notified"])
        self.assertEqual(len(self.adapter.publish_calls), 1)
        self.assertEqual(len(self.feishu.cards), 2)
        self.assertIn("上传失败", str(self.feishu.cards[1]["card"]))
        self.assertIn("核对", str(self.feishu.cards[1]["card"]))

    def test_adapter_exception_marks_manual_required_and_blocks_repeat(self) -> None:
        self.adapter.error = RuntimeError("network timeout")
        key = self._request()["idempotency_key"]
        self.gate.approve(key, approved_by="ou_user")
        result = self.gate.execute(key)
        self.assertEqual(result["status"], "manual_required")
        self.assertIn("uncertain publish state", result["error"])
        self.assertEqual(len(self.adapter.publish_calls), 1)
        with self.assertRaises(PublishGatePermissionError):
            self.gate.execute(key)
        self.assertEqual(len(self.adapter.publish_calls), 1)

    def test_dry_run_preview_does_not_claim_or_require_approval(self) -> None:
        key = self._request()["idempotency_key"]
        result = self.gate.execute(key, dry_run=True)
        self.assertTrue(result["dry_run"])
        self.assertTrue(result["ok"])
        self.assertEqual(len(self.adapter.preview_calls), 1)
        self.assertEqual(self.adapter.publish_calls, [])
        self.assertEqual(self.ledger.get_task(key).status, TaskStatus.AWAITING_APPROVAL)

    def test_allowed_operator_enforced(self) -> None:
        gate = PublishGate(
            self.ledger,
            self.adapter,  # type: ignore[arg-type]
            reporter=self.feishu,  # type: ignore[arg-type]
            payload_dir=self.tmp / "payloads",
            allowed_operators={"ou_ok"},
        )
        key = self._request()["idempotency_key"]
        with self.assertRaises(PublishGatePermissionError):
            gate.approve(key, approved_by="ou_bad")
        approved = gate.approve(key, approved_by="ou_ok")
        self.assertEqual(approved["status"], "approved")

    def test_unknown_task_errors(self) -> None:
        with self.assertRaises(PublishGateError):
            self.gate.status("nope")
        with self.assertRaises(PublishGateError):
            self.gate.approve("nope", approved_by="ou")


if __name__ == "__main__":
    unittest.main()
