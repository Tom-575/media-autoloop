"""Unit tests for autonomous manifest fan-out and cookie health patrol."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from media_op.autopilot import (
    PlatformRule,
    build_platform_request,
    check_bilibili_cookie_health,
    run_manifest,
)
from media_op.ledger import PublishLedger, TaskStatus
from media_op.publisher import PublishOutcome, PublishOrchestrator, PublishRequest


class StubAdapter:
    def __init__(self, platform: str) -> None:
        self.platform = platform
        self.requests: list[PublishRequest] = []

    def build_command(self, req: PublishRequest) -> list[str]:
        return ["stub", req.platform]

    def publish(self, req: PublishRequest) -> PublishOutcome:
        self.requests.append(req)
        return PublishOutcome(
            status=TaskStatus.PUBLISHED,
            remote_id=f"{self.platform}_ok",
            public_url=f"https://example.com/{self.platform}/1",
        )


class AutopilotTests(unittest.TestCase):
    def test_build_platform_request_and_overrides(self) -> None:
        manifest = {
            "content_id": "addy-90",
            "title": "默认标题",
            "summary": "核心摘要",
            "source_url": "https://x.com/addyosmani/article/1",
            "media_path": "E:/video.mp4",
            "tags": ["AI", "Agent"],
            "platforms": {"douyin": {"title": "抖音专属标题"}},
        }
        dy_req = build_platform_request(manifest, PlatformRule("douyin", "acc1", "9x16", False))
        self.assertEqual(dy_req.title, "抖音专属标题")
        self.assertIn("https://x.com/addyosmani/article/1", dy_req.description)

    def test_manifest_fanout_is_idempotent(self) -> None:
        ledger = PublishLedger(":memory:")
        adapters = {
            "bilibili": StubAdapter("bilibili"),
            "douyin": StubAdapter("douyin"),
            "x": StubAdapter("x"),
        }
        orch = PublishOrchestrator(ledger=ledger, adapters=adapters)  # type: ignore[arg-type]

        # Run manifest payload directly via temporary in-repo test-artifacts? Avoid FS write: test build + submit loop
        manifest = {
            "content_id": "ep-auto-1",
            "title": "自主闭环测试",
            "media_path": "E:/video.mp4",
            "tags": ["AI"],
        }
        rules = (
            PlatformRule("bilibili", "m1", "v1", require_approval=False),
            PlatformRule("douyin", "m1", "v2", require_approval=False),
            PlatformRule("x", "m1", "v3", require_approval=False),
        )
        for _ in range(2):
            for rule in rules:
                req = build_platform_request(manifest, rule)
                orch.submit(req, require_approval=rule.require_approval)

        self.assertEqual(len(adapters["bilibili"].requests), 1)
        self.assertEqual(len(adapters["douyin"].requests), 1)
        self.assertEqual(len(adapters["x"].requests), 1)

    def test_patrol_checks_real_bilibili_cookie_if_present(self) -> None:
        cookie_file = Path.home() / ".media_operation" / "profiles" / "bilibili_main-test" / "cookies.json"
        if cookie_file.exists():
            health = check_bilibili_cookie_health(cookie_file)
            self.assertTrue(health["ok"])
            self.assertGreater(health["days_left"], 0)
        missing = check_bilibili_cookie_health(Path("nonexistent_cookie.json"))
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["reason"], "cookie_missing")


if __name__ == "__main__":
    unittest.main()
