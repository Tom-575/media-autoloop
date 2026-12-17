"""Unit tests for Feishu WS endpoint negotiation validation."""

from __future__ import annotations

import unittest

from media_op.feishu_ws import fetch_ws_endpoint


class FeishuWsTests(unittest.TestCase):
    def test_fetch_ws_endpoint_requires_credentials(self) -> None:
        with self.assertRaises(ValueError):
            fetch_ws_endpoint("", "")


if __name__ == "__main__":
    unittest.main()
