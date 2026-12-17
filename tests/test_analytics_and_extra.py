"""Unit tests for AnalyticsStore attribution review, WordPress adapter, and Podcast RSS check."""

from __future__ import annotations

import unittest

from media_op.analytics import AnalyticsStore, build_review_card
from media_op.channels_extra import WordPressAdapter, WordPressConfig, check_podcast_rss_episode
from media_op.ledger import TaskStatus
from media_op.publisher import PublishRequest


class AnalyticsAndExtraTests(unittest.TestCase):
    def test_analytics_records_upserts_and_builds_review_card(self) -> None:
        store = AnalyticsStore(":memory:")
        store.record_snapshot("ep1:v1:x:m1", "x", "24h", views=1200, likes=45, comments=8, shares=12, followers_delta=5)
        store.record_snapshot("ep1:v1:bilibili:m1", "bilibili", "24h", views=3400, likes=120, comments=18, shares=25, followers_delta=19)
        # Idempotent upsert on same (key, window)
        store.record_snapshot("ep1:v1:bilibili:m1", "bilibili", "24h", views=3600, likes=130, comments=20, shares=30, followers_delta=21)

        summary = store.summarize()
        self.assertEqual(summary["total_snapshots"], 2)
        self.assertEqual(summary["top_item"]["platform"], "bilibili")
        self.assertEqual(summary["by_platform"]["bilibili"]["views"], 3600)

        card = build_review_card(summary)
        self.assertEqual(card["schema"], "2.0")
        self.assertIn("bilibili", card["body"]["elements"][0]["content"])

    def test_wordpress_dry_run_and_missing_creds(self) -> None:
        req = PublishRequest("k1", "c1", "article", "wordpress", "site1", "Hello WP", "", description="Body")
        dry = WordPressAdapter(WordPressConfig("https://example.com", "u", "p")).publish(
            PublishRequest("k1", "c1", "article", "wordpress", "site1", "Hello WP", "", description="Body", dry_run=True)
        )
        self.assertEqual(dry.status, TaskStatus.DRAFT)

        missing = WordPressAdapter(WordPressConfig("", "", "")).publish(req)
        self.assertEqual(missing.status, TaskStatus.MANUAL_REQUIRED)

    def test_podcast_rss_episode_check(self) -> None:
        rss = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>Test Pod</title>
          <item><title>EP01 AI Agents</title><guid>ep-01-guid</guid></item>
        </channel></rss>"""
        self.assertTrue(check_podcast_rss_episode(rss, "ep-01-guid"))
        self.assertTrue(check_podcast_rss_episode(rss, "EP01 AI Agents"))
        self.assertFalse(check_podcast_rss_episode(rss, "ep-99-missing"))


if __name__ == "__main__":
    unittest.main()
