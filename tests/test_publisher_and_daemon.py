"""Unit tests for PublishOrchestrator, Easel adapters, and Feishu daemon dispatcher."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from media_op.feishu_daemon import dispatch_feishu_payload
from media_op.ledger import PublishLedger, TaskStatus
from media_op.publisher import (
    EaselBilibiliAdapter,
    EaselDouyinAdapter,
    EaselXAdapter,
    PublishOutcome,
    PublishOrchestrator,
    PublishRequest,
)


class FakeReporter:
    def __init__(self) -> None:
        self.sent_cards: list[dict] = []

    def report_card(self, card: dict, *, idempotency_key: str, title: str | None = None) -> dict:
        self.sent_cards.append({"card": card, "title": title, "idempotency_key": idempotency_key})
        return {"runId": "run_fake_card_001"}

    def report(self, text: str, *, idempotency_key: str, title: str | None = None) -> dict:
        self.sent_cards.append({"card": text, "title": title, "idempotency_key": idempotency_key})
        return {"runId": "run_fake_card_002"}


class FakeAdapter:
    def __init__(self, platform: str) -> None:
        self.platform = platform
        self.calls = 0

    def build_command(self, req: PublishRequest) -> list[str]:
        return ["fake", req.platform, req.media_path]

    def publish(self, req: PublishRequest) -> PublishOutcome:
        self.calls += 1
        return PublishOutcome(
            status=TaskStatus.PUBLISHED,
            remote_id=f"{self.platform}_999",
            public_url=f"https://example.com/{self.platform}/999",
        )


class PublisherAndDaemonTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ledger = PublishLedger(":memory:")

    def test_easel_command_builders(self) -> None:
        req = PublishRequest(
            idempotency_key="c1:v1:bilibili:main-test",
            content_id="c1",
            variant="v1",
            platform="bilibili",
            account_id="main-test",
            title="Test Video",
            media_path="C:/video.mp4",
            tags=("ai", "agent"),
        )
        bili_cmd = EaselBilibiliAdapter().build_command(req)
        self.assertIn("upload", bili_cmd)
        self.assertIn("--tag", bili_cmd)

        dy_cmd = EaselDouyinAdapter().build_command(req)
        self.assertIn("publish-video", dy_cmd)

        x_cmd = EaselXAdapter().build_command(req)
        self.assertIn("twitter-x", x_cmd)

    def test_end_to_end_approval_and_idempotent_publish(self) -> None:
        feishu = FakeReporter()
        adapter = FakeAdapter("bilibili")
        orch = PublishOrchestrator(
            ledger=self.ledger,
            adapters={"bilibili": adapter},
            reporter=feishu,  # type: ignore[arg-type]
        )
        req = PublishRequest(
            idempotency_key="ep-100:v1:bilibili:main-test",
            content_id="ep-100",
            variant="v1",
            platform="bilibili",
            account_id="main-test",
            title="Agent Autoloop Demo",
            media_path="C:/demo.mp4",
        )

        pending = orch.submit(req, require_approval=True)
        self.assertEqual(pending.status, TaskStatus.AWAITING_APPROVAL)
        self.assertEqual(len(feishu.sent_cards), 1)

        # Blocked before human approves
        still_waiting = orch.execute_claimed(req)
        self.assertEqual(still_waiting.status, TaskStatus.AWAITING_APPROVAL)
        self.assertEqual(adapter.calls, 0)

        # Feishu card callback approves
        dispatch_feishu_payload(
            {
                "header": {"event_type": "card.action.trigger"},
                "event": {
                    "operator": {"open_id": "ou_owner"},
                    "context": {"open_message_id": "om_fake_card_001"},
                    "action": {
                        "value": {
                            "idempotency_key": req.idempotency_key,
                            "choice_key": "approve",
                            "approved": True,
                        }
                    },
                },
            },
            self.ledger,
            allowed_operators={"ou_owner"},
        )

        # Execute 3 times -> adapter runs exactly once
        for _ in range(3):
            res = orch.execute_claimed(req)
            self.assertEqual(res.status, TaskStatus.PUBLISHED)
        self.assertEqual(adapter.calls, 1)

    def test_daemon_url_verification_and_text_message(self) -> None:
        chal = dispatch_feishu_payload({"type": "url_verification", "challenge": "xyz"}, self.ledger)
        self.assertEqual(chal, {"challenge": "xyz"})

        msg = dispatch_feishu_payload(
            {
                "header": {"event_type": "im.message.receive_v1"},
                "event": {"message": {"content": json.dumps({"text": "status"})}},
            },
            self.ledger,
        )
        self.assertEqual(msg, {"ok": True, "received_text": "status"})


if __name__ == "__main__":
    unittest.main()
