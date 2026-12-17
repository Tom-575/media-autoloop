"""Unit tests for Easel bridge manifest conversion and readiness checks."""

from __future__ import annotations

import unittest
from pathlib import Path

from media_op.easel_bridge import (
    build_patrol_schtasks_command,
    check_easel_readiness,
    storyboard_to_manifest,
)


class EaselBridgeTests(unittest.TestCase):
    def test_real_addy_film_converts_to_manifest(self) -> None:
        film_dir = Path(r"E:\project\OPC\ai_media_v1\films\addy-ambition-90")
        if not film_dir.exists():
            self.skipTest("addy-ambition-90 film directory not present")
        manifest = storyboard_to_manifest(film_dir)
        self.assertEqual(manifest["content_id"], "addy-ambition-90")
        self.assertTrue(manifest["media_path"].endswith(".mp4"))
        self.assertTrue(manifest["cover_path"].endswith(".jpg"))
        self.assertLessEqual(len(manifest["platforms"]["douyin"]["title"]), 30)
        self.assertIn("https://x.com/addyosmani/article/", manifest["platforms"]["x"]["description"])

    def test_easel_readiness_and_schtasks_command(self) -> None:
        status = check_easel_readiness()
        self.assertIn("env_configured", status)
        cmd = build_patrol_schtasks_command()
        self.assertIn("MediaAutoloopPatrol", cmd)
        self.assertIn("media_op.autopilot patrol", cmd)


if __name__ == "__main__":
    unittest.main()
