from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "verify_e2e_chain.py"
for path in (str(ROOT), str(ROOT / "scripts")):
    if path not in sys.path:
        sys.path.insert(0, path)

spec = importlib.util.spec_from_file_location("verify_e2e_chain_m5", SCRIPT)
assert spec and spec.loader
chain = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chain)

UNIT_TMP = ROOT / "test-artifacts" / "harvest" / "unit-tmp"
UNIT_TMP.mkdir(parents=True, exist_ok=True)


def _tmp_dir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(dir=UNIT_TMP)


class M5FlowTests(unittest.TestCase):
    def _fake_cli(self, calls: list[list[str]], *, native_retro: bool = False, verified: bool = True, snapshots: list[str] | None = None):
        snapshot_paths = list(snapshots or [r"outputs\_analytics_snapshots\bilibili-before.json", r"outputs\_analytics_snapshots\bilibili-after.json"])

        def fake(args: list[str], **kwargs):
            calls.append(args)
            if args[:2] == ["analytics", "platforms"]:
                return [{"platform": "bilibili", "loggedIn": True}]
            if args[:2] == ["analytics", "fetch"]:
                return {"platform": "bilibili", "nickname": "测试号", "loggedIn": True, "followers": 10, "following": 2, "posts": 3}
            if args[:2] == ["analytics", "snapshot"]:
                path = snapshot_paths.pop(0) if snapshot_paths else r"outputs\_analytics_snapshots\bilibili-after2.json"
                return {"platform": "bilibili", "path": path}
            if args[:2] == ["iterations", "snapshot"]:
                return {"id": "iter-1", "label": args[args.index("--label") + 1], "files": ["skills/builtin/a/SKILL.md"]}
            if args[:2] == ["iterations", "verify"]:
                if verified:
                    return {"status": "compared", "compared_metrics": 3, "deltas": [{"metric": "followers", "before": 10, "after": 10, "delta": 0}]}
                return {"status": "insufficient_data"}
            if args[:2] == ["retro", "report"]:
                if not native_retro:
                    raise chain.EaselCliError("Easel API POST /api/skill failed (409): API 直连模式支持聊天")
                return {"job": {"status": "succeeded"}, "result": {"response": "原生复盘报告"}}
            if args[:2] == ["chat", "send"]:
                return {"job": {"status": "succeeded"}, "result": {"response": "月度复盘：保持节奏，优化开头钩子。"}}
            raise AssertionError(args)

        return fake

    def test_m5_fallback_report_with_feishu(self) -> None:
        calls: list[list[str]] = []
        env = {"FEISHU_APP_ID": "cli_x", "FEISHU_APP_SECRET": "secret", "FEISHU_MEDIA_CHAT_ID": "oc_x"}
        with _tmp_dir() as tmp:
            with mock.patch.object(chain, "run_cli", side_effect=self._fake_cli(calls)):
                with mock.patch.object(chain.time, "sleep"):
                    with mock.patch.object(chain, "_send_m5_summary", return_value="om_m5") as notify:
                        report = chain.run_m5_flow(".env", env=env, artifact_dir=Path(tmp) / "m5", notify_feishu=True)
            report_text = Path(report["report"]["path"]).read_text(encoding="utf-8") if Path(report["report"]["path"]).is_file() else ""
            report_exists = Path(report["report"]["path"]).is_file()
        self.assertTrue(report["ok"])
        self.assertEqual(report["fallbacks"], ["retro_report:api_direct_chat"])
        self.assertEqual(report["retro"]["mode"], "chat_fallback")
        self.assertEqual(report["verification"]["status"], "compared")
        self.assertEqual(report["verification"]["compared_metrics"], 3)
        self.assertEqual(report["iteration"]["id"], "iter-1")
        self.assertTrue(report_exists)
        self.assertIn("月度复盘", report_text)
        self.assertTrue(report["feishu_notify"]["sent"])
        self.assertEqual(report["feishu_notify"]["message_id"], "om_m5")
        self.assertTrue(notify.called)

    def test_m5_native_retro_path(self) -> None:
        calls: list[list[str]] = []
        with _tmp_dir() as tmp:
            with mock.patch.object(chain, "run_cli", side_effect=self._fake_cli(calls, native_retro=True)):
                with mock.patch.object(chain.time, "sleep"):
                    report = chain.run_m5_flow(".env", env={}, artifact_dir=Path(tmp) / "m5", notify_feishu=False)
            report_text = Path(report["report"]["path"]).read_text(encoding="utf-8") if Path(report["report"]["path"]).is_file() else ""
        self.assertTrue(report["ok"])
        self.assertEqual(report["fallbacks"], [])
        self.assertEqual(report["retro"]["mode"], "native_skill")
        self.assertIn("原生复盘报告", report_text)

    def test_m5_requires_logged_in_bilibili(self) -> None:
        calls: list[list[str]] = []
        with _tmp_dir() as tmp:
            with mock.patch.object(chain, "run_cli", return_value=[{"platform": "bilibili", "loggedIn": False}]):
                with self.assertRaises(RuntimeError):
                    chain.run_m5_flow(".env", env={}, artifact_dir=Path(tmp) / "m5", notify_feishu=False)

    def test_m5_insufficient_verification_marks_failed(self) -> None:
        calls: list[list[str]] = []
        with _tmp_dir() as tmp:
            with mock.patch.object(chain, "run_cli", side_effect=self._fake_cli(calls, verified=False)):
                with mock.patch.object(chain.time, "sleep"):
                    with mock.patch.object(chain, "_send_m5_summary", return_value="om_m5"):
                        report = chain.run_m5_flow(".env", env={}, artifact_dir=Path(tmp) / "m5", notify_feishu=False)
        self.assertFalse(report["ok"])
        self.assertEqual(report["verification"]["status"], "insufficient_data")

    def test_m5_retries_snapshot_path_collision(self) -> None:
        calls: list[list[str]] = []
        paths = ["same.json", "same.json", "different.json"]
        with _tmp_dir() as tmp:
            with mock.patch.object(chain, "run_cli", side_effect=self._fake_cli(calls, snapshots=paths)):
                with mock.patch.object(chain.time, "sleep"):
                    report = chain.run_m5_flow(".env", env={}, artifact_dir=Path(tmp) / "m5", notify_feishu=False)
        self.assertTrue(report["ok"])
        self.assertEqual(report["snapshots"]["before"], "same.json")
        self.assertEqual(report["snapshots"]["after"], "different.json")
        self.assertEqual(sum(1 for c in calls if c[:2] == ["analytics", "snapshot"]), 3)


if __name__ == "__main__":
    unittest.main()
