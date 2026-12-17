"""Unit tests for MultiBotRouter isolating multiple projects and Feishu bots."""

from __future__ import annotations

import unittest
from pathlib import Path

from media_op.bot_router import MultiBotRouter


class BotRouterTests(unittest.TestCase):
    def test_router_isolates_media_and_xianyu_bots(self) -> None:
        env = {
            "MEDIA_FEISHU_APP_ID": "cli_media_111",
            "MEDIA_FEISHU_APP_SECRET": "sec_media",
            "XIANYU_FEISHU_APP_ID": "cli_xianyu_222",
            "XIANYU_FEISHU_APP_SECRET": "sec_xianyu",
            "FEISHU_RECEIVE_ID": "on_owner",
        }
        router = MultiBotRouter.from_config(Path("projects.example.json"), environ=env)

        media_client = router.get_client("media_operation")
        xianyu_client = router.get_client("auto_xianyu")
        self.assertEqual(media_client.app_id, "cli_media_111")
        self.assertEqual(xianyu_client.app_id, "cli_xianyu_222")

        self.assertEqual(router.resolve_project_by_app_id("cli_xianyu_222").project, "auto_xianyu")
        self.assertEqual(
            router.resolve_project_by_app_id("cli_media_111").workspace,
            Path(r"E:\project\OPC\media_operation"),
        )


if __name__ == "__main__":
    unittest.main()
