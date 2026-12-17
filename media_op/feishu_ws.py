"""Feishu Long-Connection endpoint negotiator and local runner for media_bot."""

from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request
from typing import Any

from .feishu_card import load_env
from .feishu_daemon import run_webhook_server

FEISHU_WS_ENDPOINT = "https://open.feishu.cn/callback/ws/endpoint"


def fetch_ws_endpoint(app_id: str, app_secret: str, endpoint_url: str = FEISHU_WS_ENDPOINT) -> dict[str, Any]:
    """Request a live wss:// Long-Connection URL and client config from Feishu."""
    if not app_id or not app_secret:
        raise ValueError("FEISHU_APP_ID and FEISHU_APP_SECRET are required")
    req = urllib.request.Request(
        endpoint_url,
        data=json.dumps({"AppID": app_id, "AppSecret": app_secret}).encode("utf-8"),
        headers={"Content-Type": "application/json", "locale": "zh"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Feishu WS endpoint HTTP {exc.code}: {detail}") from exc
    if data.get("code", 0) != 0:
        raise RuntimeError(f"Feishu WS endpoint error {data.get('code')}: {data.get('msg')}")
    return data["data"]


def main() -> int:
    parser = argparse.ArgumentParser(description="Feishu Long-Connection check & local receiver.")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--check", action="store_true", help="Verify wss:// ticket acquisition and exit")
    parser.add_argument("--serve-http", action="store_true", help="Run local HTTP callback server")
    parser.add_argument("--port", type=int, default=18765)
    args = parser.parse_args()

    load_env(args.env)
    if args.check:
        ws_info = fetch_ws_endpoint(os.environ.get("FEISHU_APP_ID", ""), os.environ.get("FEISHU_APP_SECRET", ""))
        url = str(ws_info.get("URL", ""))
        print(json.dumps({"ok": url.startswith("wss://"), "ping_interval": ws_info.get("ClientConfig", {}).get("PingInterval")}, ensure_ascii=False))
        return 0 if url.startswith("wss://") else 1

    if args.serve_http:
        run_webhook_server(port=args.port, env_path=args.env)
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
