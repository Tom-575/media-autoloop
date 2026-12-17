"""End-to-end integration tests for pipeline.py."""

from __future__ import annotations

import unittest
from pathlib import Path

from media_op.analytics import AnalyticsStore
from media_op.autopilot import PlatformRule
from media_op.ledger import PublishLedger, TaskStatus
from media_op.pipeline import run_project_pipeline
from media_op.publisher import PublishOutcome, PublishRequest


class FakePipeAdapter:
    def __init__(self, platform: str) -> None:
        self.platform = platform
        self.calls = 0

    def build_command(self, req: PublishRequest) -> list[str]:
        return [self.platform, req.media_path]

    def publish(self, req: PublishRequest) -> PublishOutcome:
        self.calls += 1
        return PublishOutcome(
            status=TaskStatus.PUBLISHED,
            remote_id=f"{self.platform}-1",
            public_url=f"https://example.com/{self.platform}/1",
        )


class PipelineE2ETests(unittest.TestCase):
    def test_real_film_pipeline_is_idempotent_across_reruns(self) -> None:
        film_dir = Path(r"E:\project\OPC\ai_media_v1\films\addy-ambition-90")
        if not film_dir.exists():
            self.skipTest("addy-ambition-90 not present")

        ledger = PublishLedger(":memory:")
        analytics = AnalyticsStore(":memory:")
        adapters = {
            "bilibili": FakePipeAdapter("bilibili"),
            "douyin": FakePipeAdapter("douyin"),
            "x": FakePipeAdapter("x"),
        }
        rules = (
            PlatformRule("bilibili", "m1", "v1", require_approval=False),
            PlatformRule("douyin", "m1", "v2", require_approval=False),
            PlatformRule("x", "m1", "v3", require_approval=False),
        )

        first = run_project_pipeline(film_dir, ledger, analytics, adapters, rules=rules)
        second = run_project_pipeline(film_dir, ledger, analytics, adapters, rules=rules)

        self.assertEqual(first["content_id"], "addy-ambition-90")
        self.assertEqual(len(first["dispatched"]), 3)
        self.assertEqual(second["analytics"]["total_snapshots"], 3)
        for plat, adp in adapters.items():
            self.assertEqual(adp.calls, 1, f"{plat} should only publish once")


if __name__ == "__main__":
    unittest.main()
