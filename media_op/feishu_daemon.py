"""Single-instance Feishu callback/command router and local HTTP receiver for media_bot."""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .feishu_card import FeishuClient, handle_card_callback, load_env
from .ledger import PublishLedger


class InstanceLock:
    """Single-instance file lock (Windows msvcrt / POSIX fcntl)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle = None

    def acquire(self) -> bool:
        if not self.path.parent.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                self._handle.seek(0)
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._handle.seek(0)
            self._handle.truncate()
            self._handle.write(str(os.getpid()).encode("ascii"))
            self._handle.flush()
            return True
        except OSError:
            self._handle.close()
            self._handle = None
            return False

    def release(self) -> None:
        if not self._handle:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self._handle.seek(0)
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self._handle.close()
        self._handle = None


def dispatch_feishu_payload(
    payload: dict[str, Any],
    ledger: PublishLedger,
    allowed_operators: set[str] | None = None,
) -> dict[str, Any]:
    """Handle Feishu URL verification, card.action.trigger, or text command events."""
    if payload.get("type") == "url_verification":
        return {"challenge": payload.get("challenge", "")}

    header = payload.get("header") or {}
    event_type = header.get("event_type") or ""
    event = payload.get("event") or payload

    if event_type == "card.action.trigger" or "action" in event:
        return handle_card_callback(event, ledger, allowed_operators=allowed_operators)

    if event_type == "im.message.receive_v1":
        msg = event.get("message") or {}
        content_raw = msg.get("content") or "{}"
        try:
            text = str(json.loads(content_raw).get("text", "")).strip()
        except Exception:
            text = ""
        return {"ok": True, "received_text": text}

    return {"ok": True, "ignored": event_type or "unknown"}


def run_webhook_server(host: str = "127.0.0.1", port: int = 18765, env_path: str = ".env") -> None:
    """Run lightweight stdlib HTTP callback server for local/tunneled Feishu events."""
    load_env(env_path)
    ledger = PublishLedger(os.environ.get("LEDGER_DB_PATH", "data/media_ledger.db"))
    raw_ops = os.environ.get("FEISHU_ALLOWED_OPERATORS", "")
    allowed = {x.strip() for x in raw_ops.split(",") if x.strip()} or None

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
                resp = dispatch_feishu_payload(body, ledger, allowed_operators=allowed)
                code = 200
            except PermissionError as exc:
                resp = {"error": str(exc)}
                code = 403
            except Exception as exc:
                resp = {"error": str(exc)}
                code = 400
            out = json.dumps(resp, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer((host, port), Handler)
    try:
        server.serve_forever()
    finally:
        server.server_close()
