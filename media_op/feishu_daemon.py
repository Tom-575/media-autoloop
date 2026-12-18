"""Single-instance Feishu callback/command router and local HTTP receiver for media_bot."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from .dsbot_bridge import DSBotClient, load_config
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


def _extract_card_action(event: dict[str, Any]) -> tuple[str, str, str, str]:
    action = event.get("action") or {}
    value = action.get("value") or {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = {}
    if not isinstance(value, dict):
        value = {}
    operator_id = str(event.get("operator", {}).get("open_id") or event.get("open_id") or "").strip()
    message_id = str(
        event.get("context", {}).get("open_message_id")
        or event.get("open_message_id")
        or event.get("message_id")
        or ""
    ).strip()
    idempotency_key = str(value.get("idempotency_key") or "").strip()
    choice_key = str(value.get("choice_key") or "").strip()
    form_value = action.get("form_value") or {}
    if isinstance(form_value, dict):
        choice_key = choice_key or str(form_value.get("choice") or "").strip()
        if not choice_key and (form_value.get("other") or form_value.get("comment")):
            choice_key = "other"
    return operator_id, message_id, idempotency_key, choice_key


def _build_dsbot_card_prompt(event: dict[str, Any], result: dict[str, Any]) -> str:
    decision = result.get("decision") or {}
    operator_id, message_id, idempotency_key, _ = _extract_card_action(event)
    lines = [
        "【卡片审批回调】",
        f"任务幂等键：`{idempotency_key}`",
        f"批阅人：{operator_id or decision.get('operator_id', '')}",
        f"选择：{decision.get('choice_key', '')}（approved={decision.get('approved')}）",
        f"自定义输入/批注：{decision.get('comment') or '无'}",
        f"台账状态：{decision.get('task_status', '')}",
        f"消息 ID：{message_id}",
        "",
        "请继续后续流程：若已批准，按审批门调用 `python -m media_op.publish_gate execute <幂等键>`；"
        "若为仅存草稿（drafted），只保留本地草稿并回报用户，不要调用 execute；"
        "若为其他自定义指令或驳回，按用户输入重新编排，不要重复发布。",
    ]
    return "\n".join(lines)


def process_card_action_payload(
    payload: dict[str, Any],
    ledger: PublishLedger,
    *,
    feishu: Any | None = None,
    notifier: Callable[[str, str], Any] | None = None,
    allowed_operators: set[str] | None = None,
) -> dict[str, Any]:
    """Handle a DSBOT-forwarded or raw card action: update ledger, patch card, wake media_Bot."""
    try:
        debug_dir = Path("test-artifacts/harvest/feishu-daemon")
        debug_dir.mkdir(parents=True, exist_ok=True)
        with (debug_dir / "card-actions.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass
    if payload.get("type") == "url_verification":
        return {"challenge": payload.get("challenge", "")}
    header = payload.get("header") or {}
    event = payload.get("event") or payload
    event_type = header.get("event_type") or ""
    if not (event_type == "card.action.trigger" or payload.get("source") == "dsbot" or "action" in event):
        raise ValueError(f"Unsupported card action payload event_type={event_type!r}")

    result = handle_card_callback(event, ledger, allowed_operators=allowed_operators)
    operator_id, message_id, idempotency_key, choice_key = _extract_card_action(event)
    decision = dict(result.get("decision") or {})
    decision["operator_id"] = operator_id
    result["decision"] = decision
    patched = False
    patch_error = ""
    card = (result.get("card") or {}).get("data")
    if feishu is not None and card and message_id:
        try:
            feishu.patch_card(message_id, card)
            patched = True
        except Exception as exc:  # noqa: BLE001
            patch_error = str(exc)
    result["patched"] = patched
    if patch_error:
        result["patch_error"] = patch_error
    notification: dict[str, Any] = {"notified": False}
    if notifier is not None:
        prompt = _build_dsbot_card_prompt(event, result)
        digest = hashlib.sha1(str(decision.get("comment") or "").encode("utf-8")).hexdigest()[:8]
        key = f"card-action:{message_id}:{operator_id}:{choice_key or decision.get('choice_key', '')}:{digest}"
        try:
            notify_result = notifier(prompt, key)
            notification = {"notified": True, "key": key, "run_id": notify_result.get("runId") if isinstance(notify_result, dict) else None}
        except Exception as exc:  # noqa: BLE001
            notification = {"notified": False, "key": key, "error": str(exc)}
    result["notification"] = notification
    result["ok"] = not patch_error
    return result


def run_webhook_server(host: str = "127.0.0.1", port: int = 18765, env_path: str = ".env") -> None:
    """Run lightweight stdlib HTTP receiver for DSBOT-forwarded card actions and local Feishu events."""
    env = load_env(env_path)
    ledger = PublishLedger(os.environ.get("LEDGER_DB_PATH", "data/media_ledger.db"))
    raw_ops = os.environ.get("FEISHU_ALLOWED_OPERATORS", "")
    allowed = {x.strip() for x in raw_ops.split(",") if x.strip()} or None
    feishu = None
    if env.get("FEISHU_APP_ID") and env.get("FEISHU_APP_SECRET"):
        try:
            feishu = FeishuClient(env["FEISHU_APP_ID"], env["FEISHU_APP_SECRET"])
        except ValueError:
            feishu = None

    def notify_media_bot(prompt: str, key: str) -> Any:
        client = DSBotClient(load_config(env_path))
        return client.notify_media_bot(prompt, idempotency_key=key, title="卡片审批回调", wait=False)

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, resp: dict[str, Any]) -> None:
            out = json.dumps(resp, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self) -> None:
            if self.path.split("?", 1)[0] == "/health":
                self._send_json(200, {"ok": True, "service": "media_op.feishu_daemon"})
            else:
                self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            path = self.path.split("?", 1)[0]
            try:
                body = json.loads(raw.decode("utf-8"))
                if path == "/feishu/card-action":
                    resp = process_card_action_payload(
                        body,
                        ledger,
                        feishu=feishu,
                        notifier=notify_media_bot,
                        allowed_operators=allowed,
                    )
                    code = 200 if resp.get("ok") else 502
                else:
                    resp = dispatch_feishu_payload(body, ledger, allowed_operators=allowed)
                    code = 200
            except PermissionError as exc:
                resp = {"error": str(exc)}
                code = 403
            except ValueError as exc:
                resp = {"error": str(exc)}
                code = 400
            except Exception as exc:  # noqa: BLE001
                resp = {"error": str(exc)}
                code = 500
            self._send_json(code, resp)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer((host, port), Handler)
    print(json.dumps({"ok": True, "host": host, "port": port, "service": "media_op.feishu_daemon"}), flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run local Feishu card-action receiver for DSBOT forwarding.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--env", default=".env")
    parser.add_argument("--lock", default="data/feishu_daemon.lock")
    args = parser.parse_args(argv)
    lock = InstanceLock(Path(args.lock))
    if not lock.acquire():
        print(json.dumps({"error": "feishu daemon already running"}), file=sys.stderr)
        return 1
    try:
        run_webhook_server(args.host, args.port, args.env)
    except KeyboardInterrupt:
        pass
    finally:
        lock.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
