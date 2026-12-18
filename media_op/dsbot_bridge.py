"""Bridge between Easel/media_op and DSbot's Bot-scoped External API (media_Bot)."""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .feishu_card import load_env

DEFAULT_ENDPOINT = "http://127.0.0.1:17830"
PENDING_STATUSES = {"queued", "running"}


class DSBotError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, body: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.body = body


@dataclass(frozen=True)
class DSBotConfig:
    endpoint: str
    token: str
    bot_id: str


def load_config(env_path: str | Path = ".env") -> DSBotConfig:
    load_env(env_path)
    token = os.environ.get("DS_BOT_API_TOKEN", "").strip()
    bot_id = os.environ.get("DS_BOT_MEDIA_BOT_ID", "").strip()
    endpoint = os.environ.get("DS_BOT_API_ENDPOINT", DEFAULT_ENDPOINT).strip().rstrip("/")
    missing = [name for name, value in (("DS_BOT_API_TOKEN", token), ("DS_BOT_MEDIA_BOT_ID", bot_id)) if not value]
    if missing:
        raise DSBotError(f"missing required env: {', '.join(missing)}")
    return DSBotConfig(endpoint=endpoint, token=token, bot_id=bot_id)


class DSBotClient:
    def __init__(self, config: DSBotConfig, *, timeout: float = 30.0) -> None:
        self.config = config
        self.timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.config.endpoint}{path}"
        headers = {
            "authorization": f"Bearer {self.config.token}",
            "accept": "application/json",
        }
        data = None
        if payload is not None:
            headers["content-type"] = "application/json"
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if extra_headers:
            headers.update(extra_headers)
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = response.read().decode("utf-8")
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = raw
            raise DSBotError(f"DSbot API {method} {path} failed with HTTP {exc.code}", status=exc.code, body=parsed) from exc
        except urllib.error.URLError as exc:
            raise DSBotError(f"cannot reach DSbot API at {self.config.endpoint}: {exc.reason}") from exc

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/v1/health")

    def upload_file(self, path: str | Path, *, name: str | None = None, mime: str | None = None) -> str:
        file_path = Path(path)
        if not file_path.is_file():
            raise DSBotError(f"upload file not found: {file_path}")
        mime_type = mime or mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        payload = {
            "name": name or file_path.name,
            "mime": mime_type,
            "data": base64.b64encode(file_path.read_bytes()).decode("ascii"),
        }
        result = self._request("POST", "/v1/uploads", payload)
        upload_id = str(result.get("uploadId") or "")
        if not upload_id:
            raise DSBotError("DSbot API upload response did not include an uploadId", body=result)
        return upload_id

    def list_bots(self) -> list[dict[str, Any]]:
        result = self._request("GET", "/v1/bots")
        return list(result.get("bots", []))

    def send_message(
        self,
        text: str,
        *,
        idempotency_key: str,
        mode: str = "chat",
        title: str | None = None,
        attachments: list[str] | None = None,
        wait: bool = False,
        timeout: float = 180.0,
        poll_interval: float = 1.0,
    ) -> dict[str, Any]:
        if not idempotency_key:
            raise ValueError("idempotency_key is required")
        if not text.strip():
            raise ValueError("text is required")
        payload: dict[str, Any] = {"text": text, "mode": mode}
        if title:
            payload["title"] = title
        if attachments:
            payload["attachments"] = [str(item) for item in attachments]
        result = self._request(
            "POST",
            f"/v1/bots/{self.config.bot_id}/messages",
            payload,
            extra_headers={"Idempotency-Key": idempotency_key},
        )
        run = result.get("run", result)
        run_id = run.get("runId")
        if not run_id:
            raise DSBotError("DSbot API response did not include a runId", body=result)
        if wait:
            return self.wait_for_run(run_id, timeout=timeout, poll_interval=poll_interval)
        return run

    def get_run(self, run_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/runs/{run_id}")

    def wait_for_run(self, run_id: str, *, timeout: float = 180.0, poll_interval: float = 1.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            run = self.get_run(run_id)
            if run.get("status") not in PENDING_STATUSES:
                return run
            if time.monotonic() >= deadline:
                raise DSBotError(f"run {run_id} still {run.get('status')} after {timeout:g}s", body=run)
            time.sleep(poll_interval)

    def notify_media_bot(
        self,
        text: str,
        *,
        idempotency_key: str,
        title: str | None = None,
        attachments: list[str] | None = None,
        wait: bool = False,
        timeout: float = 180.0,
    ) -> dict[str, Any]:
        return self.send_message(
            text,
            idempotency_key=idempotency_key,
            mode="chat",
            title=title,
            attachments=attachments,
            wait=wait,
            timeout=timeout,
        )


class DSBotReporter:
    """Unified outbound outlet: all user-facing messages go through DSbot media_Bot."""

    def __init__(self, config: DSBotConfig | None = None, *, env_path: str | Path | None = None) -> None:
        self.config = config or load_config(env_path or Path(__file__).resolve().parents[1] / ".env")
        self.client = DSBotClient(self.config)

    def report(
        self,
        text: str,
        *,
        idempotency_key: str,
        title: str | None = None,
        image_path: str | Path | None = None,
    ) -> dict[str, Any]:
        attachments = [self.client.upload_file(image_path)] if image_path else None
        return self.client.notify_media_bot(
            text,
            idempotency_key=idempotency_key,
            title=title,
            attachments=attachments,
            wait=False,
        )

    def report_card(
        self,
        card: dict[str, Any],
        *,
        idempotency_key: str,
        title: str | None = None,
    ) -> dict[str, Any]:
        card_json = json.dumps(card, ensure_ascii=False)
        text = (
            "请把下面的飞书交互卡片原样上报给用户（interactive 卡片，保持回调 value 不变）：\n"
            f"```json\n{card_json}\n```"
        )
        return self.report(text, idempotency_key=idempotency_key, title=title)


def run_output_text(run: dict[str, Any]) -> str:
    output = run.get("output") or {}
    return str(output.get("text") or "")


def verify_live(env_path: str | Path = ".env", *, timeout: float = 180.0) -> dict[str, Any]:
    """Run a live Easel -> DSbot(media_Bot) round-trip and return a machine-readable report."""
    client = DSBotClient(load_config(env_path))
    health = client.health()
    bots = client.list_bots()
    target = next((bot for bot in bots if bot.get("id") == client.config.bot_id), None)
    if target is None:
        raise DSBotError(f"bot {client.config.bot_id} not visible to this token")
    token = f"media-live-{int(time.time())}"
    run = client.notify_media_bot(
        "请只回复：DSBOT_EASEL_MEDIA_OK",
        idempotency_key=token,
        title="media_operation 联调验证",
        wait=True,
        timeout=timeout,
    )
    return {
        "health": health,
        "bot": {"id": target.get("id"), "name": target.get("name")},
        "run_id": run.get("runId"),
        "status": run.get("status"),
        "output_text": run_output_text(run),
        "ok": run.get("status") == "completed" and "DSBOT_EASEL_MEDIA_OK" in run_output_text(run),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Send a message to DSbot media_Bot via External API.")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--text")
    parser.add_argument("--title", default=None)
    parser.add_argument("--idempotency-key")
    parser.add_argument("--mode", default="chat")
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--verify", action="store_true", help="run the live round-trip self check")
    args = parser.parse_args(argv)

    try:
        if args.verify:
            report = verify_live(args.env, timeout=args.timeout)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["ok"] else 2
        if not args.text:
            parser.error("--text is required unless --verify is used")
        if not args.idempotency_key:
            parser.error("--idempotency-key is required")
        client = DSBotClient(load_config(args.env))
        run = client.send_message(
            args.text,
            idempotency_key=args.idempotency_key,
            mode=args.mode,
            title=args.title,
            wait=True,
            timeout=args.timeout,
        )
        print(json.dumps({"runId": run.get("runId"), "status": run.get("status"), "output_text": run_output_text(run)}, ensure_ascii=False, indent=2))
        return 0 if run.get("status") == "completed" else 2
    except DSBotError as exc:
        print(json.dumps({"error": str(exc), "status": exc.status, "body": exc.body}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
