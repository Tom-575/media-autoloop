from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

UNIT_TMP = Path(__file__).resolve().parents[1] / "test-artifacts" / "harvest" / "unit-tmp"
UNIT_TMP.mkdir(parents=True, exist_ok=True)


def _tmp_dir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(dir=UNIT_TMP)

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "verify_e2e_chain.py"
SCRIPTS_DIR = ROOT / "scripts"
for path in (str(ROOT), str(SCRIPTS_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

spec = importlib.util.spec_from_file_location("verify_e2e_chain", SCRIPT)
assert spec and spec.loader
chain = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chain)


class ParseSkillCountTests(unittest.TestCase):
    def test_exact_integer_matches(self) -> None:
        matched, value = chain.parse_skill_count("118", 118)
        self.assertTrue(matched)
        self.assertEqual(value, 118)

    def test_matches_inside_sentence(self) -> None:
        matched, value = chain.parse_skill_count("skills_count 是 118。", 118)
        self.assertTrue(matched)
        self.assertEqual(value, 118)

    def test_mismatch_returns_first_number(self) -> None:
        matched, value = chain.parse_skill_count("116", 118)
        self.assertFalse(matched)
        self.assertEqual(value, 116)

    def test_no_numbers(self) -> None:
        matched, value = chain.parse_skill_count("无法执行命令", 118)
        self.assertFalse(matched)
        self.assertIsNone(value)


class CliProbeTests(unittest.TestCase):
    def test_run_cli_status_parses_json_and_median(self) -> None:
        proc = mock.Mock(returncode=0, stdout=json.dumps({"skills_count": 118, "gateway": True}), stderr="")
        with mock.patch.object(chain, "resolve_cli_command", return_value=["cli-anything-easel"]):
            with mock.patch.object(chain.subprocess, "run", return_value=proc) as run:
                result = chain.run_cli_status(runs=3)
        self.assertEqual(run.call_count, 3)
        self.assertEqual(result["skills_count"], 118)
        self.assertTrue(result["gateway"])
        self.assertEqual(len(result["timings_seconds"]), 3)
        self.assertLessEqual(result["median_seconds"], max(result["timings_seconds"]))

    def test_run_cli_status_raises_on_error(self) -> None:
        proc = mock.Mock(returncode=2, stdout="", stderr="boom")
        with mock.patch.object(chain, "resolve_cli_command", return_value=["cli-anything-easel"]):
            with mock.patch.object(chain.subprocess, "run", return_value=proc):
                with self.assertRaises(RuntimeError):
                    chain.run_cli_status(runs=1)

    def test_run_cli_probe_success(self) -> None:
        local = {"skills_count": 118, "median_seconds": 0.2}
        bot = {"ok": True, "elapsed_seconds": 5.0, "expected_skills_count": 118, "reported_skills_count": 118, "status": "completed", "output_text": "118"}
        with mock.patch.object(chain, "run_cli_status", return_value=local):
            with mock.patch.object(chain, "run_dsbot_cli_probe", return_value=bot):
                result = chain.run_cli_probe(".env")
        self.assertTrue(result["ok"])

    def test_run_cli_probe_fails_when_slow_or_mismatch(self) -> None:
        local = {"skills_count": 118, "median_seconds": 11.0}
        bot = {"ok": False, "elapsed_seconds": 5.0}
        with mock.patch.object(chain, "run_cli_status", return_value=local):
            with mock.patch.object(chain, "run_dsbot_cli_probe", return_value=bot):
                result = chain.run_cli_probe(".env")
        self.assertFalse(result["ok"])


class FeishuProbeTests(unittest.TestCase):
    def test_feishu_probe_wraps_live_result(self) -> None:
        with mock.patch.object(chain, "verify_live", return_value={"ok": True, "output_text": "DSBOT_EASEL_MEDIA_OK"}):
            result = chain.run_feishu_probe(".env")
        self.assertTrue(result["ok"])
        self.assertIn("live_run", result)


class MainAndReportTests(unittest.TestCase):
    def test_main_writes_report_for_base_stage(self) -> None:
        env = {"FEISHU_APP_ID": "cli_test", "FEISHU_MEDIA_USER_OPEN_ID": "ou_test", "FEISHU_MEDIA_CHAT_ID": "oc_test"}
        with _tmp_dir() as tmp:
            with mock.patch.object(chain, "load_env", return_value=env):
                with mock.patch.object(chain, "run_base_checks", return_value={"health": {"status": "ok"}}):
                    with mock.patch("builtins.print"):
                        code = chain.main(["--stage", "base", "--env", ".env", "--report-dir", tmp])
            self.assertEqual(code, 0)
            report = json.loads((Path(tmp) / "report.json").read_text(encoding="utf-8"))
            self.assertTrue(report["ok"])
            self.assertEqual(report["stage"], "base")

    def test_main_returns_nonzero_on_exception(self) -> None:
        with _tmp_dir() as tmp:
            with mock.patch.object(chain, "load_env", return_value={}):
                with mock.patch.object(chain, "run_feishu_probe", side_effect=RuntimeError("no dsbot")):
                    with mock.patch.object(chain, "run_base_checks", return_value={"health": "ok"}):
                        with mock.patch("builtins.print"):
                            code = chain.main(["--stage", "feishu", "--env", ".env", "--report-dir", tmp])
            self.assertEqual(code, 1)
            report = json.loads((Path(tmp) / "report.json").read_text(encoding="utf-8"))
            self.assertFalse(report["ok"])
            self.assertIn("no dsbot", report["error"])

    def test_main_cli_stage_failure_sets_exit_1(self) -> None:
        env = {}
        with _tmp_dir() as tmp:
            with mock.patch.object(chain, "load_env", return_value=env):
                with mock.patch.object(chain, "run_base_checks", return_value={"health": "ok"}):
                    with mock.patch.object(chain, "run_cli_probe", return_value={"ok": False}):
                        with mock.patch("builtins.print"):
                            code = chain.main(["--stage", "cli", "--env", ".env", "--report-dir", tmp])
            self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
