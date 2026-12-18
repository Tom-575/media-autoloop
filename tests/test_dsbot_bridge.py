"""Unit tests for the Easel/media_op <-> DSbot External API bridge."""

from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlparse

from media_op.dsbot_bridge import (
    DSBotClient,
    DSBotConfig,
    DSBotError,
    DSBotReporter,
    load_config,
    run_output_text,
)


class _StubDSBot(BaseHTTPRequestHandler):
    requests: list[tuple[str, str, dict[str, str], dict | None]] = []
    runs: dict[str, dict] = {}
    post_status = 202
    post_body: dict | None = None
    get_calls: dict[str, int] = {}

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _send(self, status: int, body: dict) -> None:
        raw = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("content-length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else None
        type(self).requests.append(
            ("POST", self.path, {k.lower(): v for k, v in self.headers.items()}, payload)
        )
        if self.path == "/v1/uploads":
            self._send(201, {"uploadId": "upl_test_1", "name": payload.get("name"), "mime": payload.get("mime")})
            return
        if self.path.startswith("/v1/bots/"):
            key = self.headers.get("Idempotency-Key")
            if key in type(self).runs:
                run = type(self).runs[key]
            else:
                run = {"runId": f"run_{len(type(self).runs) + 1}", "status": "running"}
                type(self).runs[key] = run
            self._send(type(self).post_status, type(self).post_body or {"run": run})
            return
        self._send(404, {"error": "not_found"})

    def do_GET(self) -> None:  # noqa: N802
        type(self).requests.append(("GET", self.path, {k.lower(): v for k, v in self.headers.items()}, None))
        path = urlparse(self.path).path
        if path == "/v1/health":
            self._send(200, {"ok": True})
            return
        if path == "/v1/bots":
            self._send(200, {"bots": [{"id": "session-media", "name": "media_Bot"}]})
            return
        if path.startswith("/v1/runs/"):
            run_id = path.rsplit("/", 1)[-1]
            count = type(self).get_calls.get(run_id, 0) + 1
            type(self).get_calls[run_id] = count
            if run_id == "run_timeout" or count == 1:
                self._send(200, {"runId": run_id, "status": "running"})
            else:
                self._send(
                    200,
                    {
                        "runId": run_id,
                        "status": "completed",
                        "output": {"text": f"done:{run_id}"},
                    },
                )
            return
        self._send(404, {"error": "not_found"})


class DSBotBridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = HTTPServer(("127.0.0.1", 0), _StubDSBot)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        host, port = cls.server.server_address
        cls.config = DSBotConfig(endpoint=f"http://{host}:{port}", token="dsb_live_test_secret", bot_id="session-media")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        _StubDSBot.requests.clear()
        _StubDSBot.runs.clear()
        _StubDSBot.get_calls.clear()
        _StubDSBot.post_status = 202
        _StubDSBot.post_body = None
        self.client = DSBotClient(self.config)

    def test_send_and_wait_contract(self) -> None:
        run = self.client.send_message(
            "hello media_Bot",
            idempotency_key="media-1",
            title="联调",
            wait=True,
            timeout=5,
            poll_interval=0.01,
        )
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run_output_text(run), "done:run_1")

        post = next(item for item in _StubDSBot.requests if item[0] == "POST")
        self.assertEqual(post[1], "/v1/bots/session-media/messages")
        self.assertEqual(post[2]["authorization"], "Bearer dsb_live_test_secret")
        self.assertEqual(post[2]["idempotency-key"], "media-1")
        self.assertEqual(post[3], {"text": "hello media_Bot", "mode": "chat", "title": "联调"})
        gets = [item for item in _StubDSBot.requests if item[0] == "GET"]
        self.assertTrue(all(item[2]["authorization"] == "Bearer dsb_live_test_secret" for item in gets))

    def test_reusing_idempotency_key_replays_same_run(self) -> None:
        first = self.client.send_message("a", idempotency_key="same-key")
        second = self.client.send_message("a", idempotency_key="same-key")
        self.assertEqual(first["runId"], second["runId"])

    def test_wait_times_out_while_running(self) -> None:
        with self.assertRaises(DSBotError) as ctx:
            self.client.wait_for_run("run_timeout", timeout=0.05, poll_interval=0.01)
        self.assertIn("still running", str(ctx.exception))

    def test_http_error_is_reported(self) -> None:
        _StubDSBot.post_status = 403
        _StubDSBot.post_body = {"error": {"code": "forbidden", "message": "target bot not in whitelist"}}
        with self.assertRaises(DSBotError) as ctx:
            self.client.send_message("x", idempotency_key="k")
        self.assertEqual(ctx.exception.status, 403)
        self.assertIn("403", str(ctx.exception))

    def test_reporter_uploads_image_and_reports_attachment(self) -> None:
        reporter = DSBotReporter(self.config)
        png = Path("test-artifacts/harvest/unit-tmp/reporter-qr.png")
        png.parent.mkdir(parents=True, exist_ok=True)
        png.write_bytes(b"fake-png")
        run = reporter.report(
            "请扫码登录",
            idempotency_key="login-qr-1",
            title="请扫码登录 · bilibili",
            image_path=png,
        )
        self.assertEqual(run["runId"], "run_1")
        upload = next(item for item in _StubDSBot.requests if item[0] == "POST" and item[1] == "/v1/uploads")
        self.assertEqual(upload[3]["name"], "reporter-qr.png")
        self.assertEqual(upload[3]["mime"], "image/png")
        message = next(item for item in _StubDSBot.requests if item[0] == "POST" and item[1].startswith("/v1/bots/"))
        self.assertEqual(message[3]["attachments"], ["upl_test_1"])

    def test_reporter_card_contains_interactive_payload(self) -> None:
        reporter = DSBotReporter(self.config)
        card = {"schema": "2.0", "header": {"title": {"tag": "plain_text", "content": "审批"}}}
        reporter.report_card(card, idempotency_key="card-1", title="发布审批")
        message = next(item for item in _StubDSBot.requests if item[0] == "POST" and item[1].startswith("/v1/bots/"))
        self.assertIn("interactive", message[3]["text"])
        self.assertIn('"schema": "2.0"', message[3]["text"])

    def test_verify_helpers_and_missing_config(self) -> None:
        self.assertEqual(self.client.health(), {"ok": True})
        bots = self.client.list_bots()
        self.assertEqual(bots[0]["name"], "media_Bot")
        self.assertEqual(run_output_text({"output": {"text": "abc"}}), "abc")
        self.assertEqual(run_output_text({}), "")
        old_token = os.environ.pop("DS_BOT_API_TOKEN", None)
        old_bot = os.environ.pop("DS_BOT_MEDIA_BOT_ID", None)
        try:
            with self.assertRaises(DSBotError) as ctx:
                load_config("__missing_env_file__")
            self.assertIn("DS_BOT_API_TOKEN", str(ctx.exception))
        finally:
            if old_token is not None:
                os.environ["DS_BOT_API_TOKEN"] = old_token
            if old_bot is not None:
                os.environ["DS_BOT_MEDIA_BOT_ID"] = old_bot


if __name__ == "__main__":
    unittest.main()
