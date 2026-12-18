from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from media_op.feishu_card import build_approval_card, handle_card_callback  # noqa: E402
from media_op.feishu_daemon import process_card_action_payload  # noqa: E402
from media_op.ledger import PublishLedger, TaskStatus  # noqa: E402


class FakeFeishu:
    def __init__(self, *, fail_patch: bool = False) -> None:
        self.patched: list[tuple[str, dict]] = []
        self.fail_patch = fail_patch

    def patch_card(self, message_id: str, card: dict) -> None:
        if self.fail_patch:
            raise RuntimeError("patch failed")
        self.patched.append((message_id, card))


class FakeNotifier:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, prompt: str, key: str) -> dict:
        self.calls.append((prompt, key))
        return {"runId": "run_card_1"}


class CardForwardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ledger = PublishLedger(":memory:")
        self.task = self.ledger.register_task("demo-002", "video-16x9", "bilibili", "main-test", title="演示标题")
        self.ledger.bind_approval_card(self.task.idempotency_key, "om_card_1")
        self.feishu = FakeFeishu()
        self.notifier = FakeNotifier()

    def payload(self, *, choice: str = "approve", other: str = "", operator: str = "ou_owner") -> dict:
        return {
            "source": "dsbot",
            "header": {"event_type": "card.action.trigger"},
            "event": {
                "operator": {"open_id": operator},
                "context": {"open_message_id": "om_card_1", "open_chat_id": "oc_test"},
                "action": {
                    "value": {
                        "action": "media_approval_choice",
                        "idempotency_key": self.task.idempotency_key,
                    },
                    "form_value": {"choice": choice, "other": other},
                },
            },
        }

    def test_form_choice_approve_updates_ledger_patches_card_and_notifies_dsbot(self) -> None:
        result = process_card_action_payload(
            self.payload(choice="approve", other="标题改成 X 再发"),
            self.ledger,
            feishu=self.feishu,
            notifier=self.notifier,
            allowed_operators={"ou_owner"},
        )
        self.assertTrue(result["ok"])
        self.assertTrue(result["patched"])
        self.assertEqual(result["decision"]["choice_key"], "approve")
        self.assertTrue(result["decision"]["approved"])
        self.assertEqual(result["decision"]["comment"], "标题改成 X 再发")
        task = self.ledger.get_task(self.task.idempotency_key)
        assert task is not None
        self.assertEqual(task.status, TaskStatus.APPROVED)
        self.assertEqual(task.approved_by, "ou_owner")
        self.assertEqual(self.feishu.patched[0][0], "om_card_1")
        card = self.feishu.patched[0][1]
        self.assertNotIn("form", str(card))
        self.assertEqual(card["header"]["template"], "green")
        prompt, key = self.notifier.calls[0]
        self.assertIn(self.task.idempotency_key, prompt)
        self.assertIn("标题改成 X 再发", prompt)
        self.assertIn("approve", prompt)
        self.assertTrue(key.startswith("card-action:om_card_1:ou_owner:approve:"))
        self.assertTrue(result["notification"]["notified"])
        self.assertEqual(result["notification"]["run_id"], "run_card_1")

    def test_form_choice_reject_updates_ledger(self) -> None:
        result = process_card_action_payload(
            self.payload(choice="reject"),
            self.ledger,
            feishu=self.feishu,
            notifier=self.notifier,
            allowed_operators={"ou_owner"},
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["decision"]["choice_key"], "reject")
        self.assertFalse(result["decision"]["approved"])
        task = self.ledger.get_task(self.task.idempotency_key)
        assert task is not None
        self.assertEqual(task.status, TaskStatus.REJECTED)
        self.assertEqual(self.feishu.patched[0][1]["header"]["template"], "orange")

    def test_form_choice_draft_only_maps_to_not_approved(self) -> None:
        result = process_card_action_payload(
            self.payload(choice="draft_only"),
            self.ledger,
            feishu=self.feishu,
            notifier=self.notifier,
            allowed_operators={"ou_owner"},
        )
        self.assertTrue(result["ok"])
        self.assertFalse(result["decision"]["approved"])
        self.assertEqual(result["decision"]["choice_key"], "draft_only")
        self.assertEqual(result["decision"]["task_status"], "drafted")
        self.assertEqual(self.feishu.patched[0][1]["header"]["template"], "blue")
        self.assertIn("仅存草稿", self.feishu.patched[0][1]["header"]["title"]["content"])
        task = self.ledger.get_task(self.task.idempotency_key)
        assert task is not None
        self.assertEqual(task.status, TaskStatus.DRAFTED)

    def test_form_other_only_maps_to_custom_and_not_approved(self) -> None:
        payload = self.payload(choice="approve", other="换封面后再发")
        payload["event"]["action"]["form_value"] = {"other": "换封面后再发"}
        result = process_card_action_payload(
            payload,
            self.ledger,
            feishu=self.feishu,
            notifier=self.notifier,
            allowed_operators={"ou_owner"},
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["decision"]["choice_key"], "other")
        self.assertFalse(result["decision"]["approved"])
        self.assertEqual(result["decision"]["comment"], "换封面后再发")
        self.assertIn("其他（自定义指令）", self.feishu.patched[0][1]["header"]["title"]["content"])

    def test_bad_operator_or_message_is_rejected(self) -> None:
        with self.assertRaises(PermissionError):
            process_card_action_payload(
                self.payload(operator="ou_intruder"),
                self.ledger,
                feishu=self.feishu,
                notifier=self.notifier,
                allowed_operators={"ou_owner"},
            )
        self.assertEqual(self.feishu.patched, [])
        self.assertEqual(self.notifier.calls, [])
        bad = self.payload()
        bad["event"]["context"]["open_message_id"] = "om_wrong"
        with self.assertRaises(ValueError):
            process_card_action_payload(bad, self.ledger, feishu=self.feishu, notifier=self.notifier)

    def test_patch_failure_reports_error_and_skips_patch(self) -> None:
        result = process_card_action_payload(
            self.payload(choice="reject"),
            self.ledger,
            feishu=FakeFeishu(fail_patch=True),
            notifier=self.notifier,
            allowed_operators={"ou_owner"},
        )
        self.assertFalse(result["ok"])
        self.assertFalse(result["patched"])
        self.assertIn("patch failed", result["patch_error"])
        self.assertTrue(result["notification"]["notified"])

    def test_build_approval_card_has_choice_other_and_confirm(self) -> None:
        card = build_approval_card(self.task)
        elements = card["body"]["elements"]
        form = next(el for el in elements if el.get("tag") == "form")
        tags = [el["tag"] for el in form["elements"]]
        self.assertEqual(tags, ["select_static", "input", "button"])
        select = form["elements"][0]
        self.assertEqual(select["name"], "choice")
        self.assertEqual([opt["value"] for opt in select["options"]], ["approve", "draft_only", "reject"])
        self.assertEqual(form["elements"][1]["name"], "other")
        button = form["elements"][2]
        self.assertEqual(button["text"]["content"], "确认提交")
        self.assertEqual(button["value"]["idempotency_key"], self.task.idempotency_key)

    def test_raw_feishu_card_action_form_value_is_supported(self) -> None:
        event = {
            "operator": {"open_id": "ou_owner"},
            "context": {"open_message_id": "om_card_1"},
            "action": {
                "value": {"idempotency_key": self.task.idempotency_key},
                "form_value": {"choice": "reject", "other": ""},
            },
        }
        result = handle_card_callback(event, self.ledger, allowed_operators={"ou_owner"})
        self.assertEqual(result["decision"]["choice_key"], "reject")
        self.assertEqual(result["decision"]["task_status"], "rejected")

    def test_form_submit_without_action_value_resolves_task_by_message_id(self) -> None:
        payload = self.payload(choice="draft_only", other="先存草稿")
        payload["event"]["action"]["value"] = {}
        result = process_card_action_payload(
            payload,
            self.ledger,
            feishu=self.feishu,
            notifier=self.notifier,
            allowed_operators={"ou_owner"},
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["decision"]["idempotency_key"], self.task.idempotency_key)
        self.assertEqual(result["decision"]["choice_key"], "draft_only")
        self.assertEqual(result["decision"]["comment"], "先存草稿")
        task = self.ledger.get_task(self.task.idempotency_key)
        assert task is not None
        self.assertEqual(task.status, TaskStatus.DRAFTED)

    def test_chinese_choice_label_is_mapped(self) -> None:
        event = {
            "operator": {"open_id": "ou_owner"},
            "context": {"open_message_id": "om_card_1"},
            "action": {"value": {}, "form_value": {"choice": "暂不发布", "other": ""}},
        }
        result = handle_card_callback(event, self.ledger, allowed_operators={"ou_owner"})
        self.assertEqual(result["decision"]["choice_key"], "reject")
        self.assertEqual(result["decision"]["idempotency_key"], self.task.idempotency_key)


if __name__ == "__main__":
    unittest.main()
