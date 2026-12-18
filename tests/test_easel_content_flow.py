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

spec = importlib.util.spec_from_file_location("verify_e2e_chain_content", SCRIPT)
assert spec and spec.loader
chain = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chain)

UNIT_TMP = ROOT / "test-artifacts" / "harvest" / "unit-tmp"
UNIT_TMP.mkdir(parents=True, exist_ok=True)


def _tmp_dir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(dir=UNIT_TMP)


class ExtractionTests(unittest.TestCase):
    def test_extract_json_object_plain_and_fenced(self) -> None:
        self.assertEqual(chain._extract_json_object('{"pass": true}'), {"pass": True})
        self.assertEqual(chain._extract_json_object('结果：\n```json\n{"pass": false, "issues": ["x"]}\n```'), {"pass": False, "issues": ["x"]})
        self.assertIsNone(chain._extract_json_object("not json"))

    def test_extract_check_result_nested_response(self) -> None:
        result = {"result": {"response": '{"pass": true, "issues": [], "summary": "好"}'}}
        parsed = chain._extract_check_result(result)
        self.assertTrue(parsed["passed"])
        self.assertEqual(parsed["summary"], "好")

    def test_extract_check_result_unparseable_is_false(self) -> None:
        parsed = chain._extract_check_result({"result": {"response": "我觉得还行"}})
        self.assertFalse(parsed["passed"])
        self.assertTrue(parsed["issues"])

    def test_extract_create_text(self) -> None:
        self.assertEqual(chain._extract_create_text({"result": {"response": "文案"}}), "文案")
        self.assertIn("x", chain._extract_create_text({"result": {"x": 1}}))


class ContentFlowTests(unittest.TestCase):
    def _fake_cli(self, calls: list[list[str]], *, native: bool = False, check_pass: bool = True):
        state = {"note": ""}

        def fake(args: list[str], **kwargs):
            calls.append(args)
            if args[:2] == ["references", "add"]:
                return {"id": "ref-1", "tags": ["mvp-p2"]}
            if args[:2] == ["ideas", "add"]:
                return {"id": "idea-1"}
            if args[:2] == ["schedule", "add"]:
                state["note"] = args[args.index("--note") + 1]
                return {"id": "sched-1"}
            if args[:2] == ["schedule", "list"]:
                return [{"id": "sched-1", "note": state["note"], "title": state["note"]}]
            if args[:2] == ["content", "create"]:
                if not native:
                    raise chain.EaselCliError("Easel API POST /api/skill failed (409): API 直连模式支持聊天")
                return {"job": {"id": "job-create", "status": "succeeded"}, "result": {"response": "原生技能文案"}}
            if args[:2] == ["content", "check"]:
                if not native:
                    raise chain.EaselCliError("Easel API POST /api/skill failed (409): API 直连模式支持聊天")
                return {"job": {"id": "job-check", "status": "succeeded"}, "result": {"response": json.dumps({"pass": check_pass, "issues": [], "summary": "通过"}, ensure_ascii=False)}}
            if args[:2] == ["chat", "send"]:
                message = args[args.index("--message") + 1]
                if "内容质检员" in message:
                    payload = {"pass": check_pass, "issues": [] if check_pass else ["不通过"], "summary": "质检完成"}
                    return {"job": {"id": "job-check-chat", "status": "succeeded"}, "result": {"response": json.dumps(payload, ensure_ascii=False)}}
                return {"job": {"id": "job-chat", "status": "succeeded"}, "result": {"response": "AI 时代，你敢把重要的事交出去吗？"}}
            if args[:2] in (["ideas", "delete"], ["schedule", "delete"]):
                return {"ok": True}
            raise AssertionError(args)

        return fake

    def test_flow_falls_back_to_chat_and_cleans_up(self) -> None:
        calls: list[list[str]] = []
        with _tmp_dir() as tmp:
            with mock.patch.object(chain, "run_cli", side_effect=self._fake_cli(calls)):
                report = chain.run_content_flow(".env", env={}, artifact_dir=Path(tmp) / "content", notify_feishu=False)
            self.assertTrue(report["ok"])
            self.assertEqual(report["fallbacks"], ["content_create:api_direct_chat", "content_check:api_direct_chat"])
            self.assertTrue(Path(report["draft"]["path"]).is_file())
            self.assertIn("AI 时代", Path(report["draft"]["path"]).read_text(encoding="utf-8"))
            self.assertTrue(report["check"]["passed"])
            kinds = [c[:2] for c in calls]
            self.assertIn(["ideas", "delete"], kinds)
            self.assertIn(["schedule", "delete"], kinds)
            self.assertTrue(all(entry["ok"] for entry in report["cleanup"]))

    def test_flow_native_skill_path(self) -> None:
        calls: list[list[str]] = []
        with _tmp_dir() as tmp:
            with mock.patch.object(chain, "run_cli", side_effect=self._fake_cli(calls, native=True)):
                report = chain.run_content_flow(".env", env={}, artifact_dir=Path(tmp) / "content", notify_feishu=False)
            self.assertTrue(report["ok"])
            self.assertEqual(report["fallbacks"], [])
            self.assertEqual(report["content_create"]["mode"], "native_skill")
            self.assertEqual(report["content_check"]["mode"], "native_skill")

    def test_flow_check_failure_marks_report_failed(self) -> None:
        calls: list[list[str]] = []
        with _tmp_dir() as tmp:
            with mock.patch.object(chain, "run_cli", side_effect=self._fake_cli(calls, check_pass=False)):
                report = chain.run_content_flow(".env", env={}, artifact_dir=Path(tmp) / "content", notify_feishu=False)
            self.assertFalse(report["ok"])
            self.assertFalse(report["check"]["passed"])

    def test_flow_notify_feishu_called(self) -> None:
        calls: list[list[str]] = []
        with _tmp_dir() as tmp:
            with mock.patch.object(chain, "run_cli", side_effect=self._fake_cli(calls)):
                with mock.patch.object(chain, "_send_content_summary", return_value="om_test") as notify:
                    report = chain.run_content_flow(
                        ".env", env={"FEISHU_APP_ID": "a"}, artifact_dir=Path(tmp) / "content", notify_feishu=True,
                    )
            self.assertTrue(notify.called)
            self.assertTrue(report["feishu_notify"]["sent"])
            self.assertEqual(report["feishu_notify"]["message_id"], "om_test")
            self.assertTrue(report["ok"])

    def test_cleanup_failure_is_recorded_but_flow_still_ok(self) -> None:
        state = {"note": ""}

        def fake(args: list[str], **kwargs):
            if args[:2] == ["references", "add"]:
                return {"id": "ref-1"}
            if args[:2] == ["ideas", "add"]:
                return {"id": "idea-1"}
            if args[:2] == ["schedule", "add"]:
                state["note"] = args[args.index("--note") + 1]
                return {"id": "sched-1"}
            if args[:2] == ["schedule", "list"]:
                return [{"id": "sched-1", "note": state["note"]}]
            if args[:2] == ["content", "create"]:
                return {"job": {"status": "succeeded"}, "result": {"response": "文案"}}
            if args[:2] == ["content", "check"]:
                return {"job": {"status": "succeeded"}, "result": {"response": '{"pass": true, "issues": [], "summary": "ok"}'}}
            if args[:2] == ["schedule", "delete"]:
                raise chain.EaselCliError("delete failed")
            if args[:2] == ["ideas", "delete"]:
                return {"ok": True}
            raise AssertionError(args)

        with _tmp_dir() as tmp:
            with mock.patch.object(chain, "run_cli", side_effect=fake):
                report = chain.run_content_flow(".env", env={}, artifact_dir=Path(tmp) / "content", notify_feishu=False)
            self.assertTrue(report["ok"])
            failed = [e for e in report["cleanup"] if not e["ok"]]
            self.assertEqual(failed[0]["kind"], "schedule")


if __name__ == "__main__":
    unittest.main()
