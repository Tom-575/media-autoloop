"""Unit tests proving idempotency (3x trigger -> 0 duplicate publishes) and Feishu card callbacks."""

from __future__ import annotations

import unittest
from pathlib import Path

from media_op.feishu_card import build_approval_card, handle_card_callback, load_env
from media_op.ledger import PublishLedger, TaskStatus


class LedgerAndFeishuTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ledger = PublishLedger(":memory:")

    def test_triple_trigger_causes_zero_duplicate_publishes(self) -> None:
        publish_calls = 0

        for _ in range(3):
            task = self.ledger.register_task(
                content_id="ep-20261217",
                variant="vertical-9x16",
                platform="douyin",
                account_id="acc-test-01",
                title="第一性原理聊自动化",
            )
            claim = self.ledger.claim_for_publish(task.idempotency_key)
            if claim.acquired:
                publish_calls += 1
                self.ledger.complete_publish(
                    task.idempotency_key,
                    TaskStatus.PUBLISHED,
                    remote_id="dy_998877",
                    public_url="https://www.douyin.com/video/998877",
                )

        self.assertEqual(publish_calls, 1)
        final_task = self.ledger.get_task("ep-20261217:vertical-9x16:douyin:acc-test-01")
        assert final_task is not None
        self.assertEqual(final_task.status, TaskStatus.PUBLISHED)
        self.assertEqual(final_task.attempt_count, 1)

    def test_failed_task_can_retry_and_converge(self) -> None:
        task = self.ledger.register_task("ep-02", "article", "wordpress", "site-1", title="长文测试")
        first = self.ledger.claim_for_publish(task.idempotency_key)
        self.assertTrue(first.acquired)
        self.ledger.complete_publish(task.idempotency_key, TaskStatus.FAILED, error="timeout")

        retry = self.ledger.claim_for_publish(task.idempotency_key)
        self.assertTrue(retry.acquired)
        self.ledger.complete_publish(
            task.idempotency_key,
            TaskStatus.PUBLISHED,
            remote_id="wp_42",
            public_url="https://example.com/posts/42",
        )
        blocked = self.ledger.claim_for_publish(task.idempotency_key)
        self.assertFalse(blocked.acquired)

    def test_feishu_card_approval_and_security_checks(self) -> None:
        task = self.ledger.register_task("ep-03", "video", "youtube", "yt-test", title="Agent Loop")
        card = build_approval_card(task)
        self.assertEqual(card["schema"], "2.0")
        self.ledger.bind_approval_card(task.idempotency_key, "om_card_123")

        bad_operator_event = {
            "operator": {"open_id": "ou_intruder"},
            "context": {"open_message_id": "om_card_123"},
            "action": {"value": {"idempotency_key": task.idempotency_key, "choice_key": "approve", "approved": True}},
        }
        with self.assertRaises(PermissionError):
            handle_card_callback(bad_operator_event, self.ledger, allowed_operators={"ou_owner"})

        bad_msg_event = {
            "operator": {"open_id": "ou_owner"},
            "context": {"open_message_id": "om_wrong_card"},
            "action": {"value": {"idempotency_key": task.idempotency_key, "choice_key": "approve", "approved": True}},
        }
        with self.assertRaises(ValueError):
            handle_card_callback(bad_msg_event, self.ledger, allowed_operators={"ou_owner"})

        ok_event = {
            "operator": {"open_id": "ou_owner"},
            "context": {"open_message_id": "om_card_123"},
            "action": {"value": {"idempotency_key": task.idempotency_key, "choice_key": "approve", "approved": True}},
        }
        resp = handle_card_callback(ok_event, self.ledger, allowed_operators={"ou_owner"})
        self.assertEqual(resp["card"]["data"]["header"]["template"], "green")

        approved_task = self.ledger.get_task(task.idempotency_key)
        assert approved_task is not None
        self.assertEqual(approved_task.status, TaskStatus.APPROVED)
        self.assertEqual(approved_task.approved_by, "ou_owner")

    def test_load_env_reads_pairs(self) -> None:
        parsed = load_env(Path(".env.example"))
        self.assertIn("FEISHU_APP_ID", parsed)
        self.assertEqual(parsed["FEISHU_RECEIVE_ID_TYPE"], "chat_id")


if __name__ == "__main__":
    unittest.main()
