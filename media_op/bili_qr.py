"""Generate Bilibili TV QR code, report it to DSbot for Feishu delivery, and poll until scanned."""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .accounts import update_account_status_in_bitable
from .dsbot_bridge import DSBotReporter
from .feishu_card import FeishuClient, load_env

SHARED_SCRIPTS = Path(r"E:\project\OPC\ai_media\services\easel\src\skills\shared\scripts")


def main() -> int:
    parser = argparse.ArgumentParser(description="Bilibili QR login via DSbot-delivered QR.")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--cookie-out", required=True)
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()

    import segno

    sys.path.insert(0, str(SHARED_SCRIPTS))
    import bili_login  # type: ignore

    load_env(args.env)
    reporter = DSBotReporter(env_path=args.env)
    url, auth_code = bili_login._gen_qr()

    qr_path = Path(args.cookie_out).resolve().parent / "bilibili_qr.png"
    qr_path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="png", scale=8, border=2)
    qr_path.write_bytes(buf.getvalue())

    run_id = reporter.report(
        "请用 **哔哩哔哩手机 App** 扫描下方二维码登录（有效期约 3 分钟，扫完自动保存 Cookie 并更新多维表格）：",
        idempotency_key=f"bili-qr-{int(time.time())}",
        title="请扫码登录 · bilibili",
        image_path=qr_path,
    )
    print(f"BILI_QR_REPORTED run_id={run_id.get('runId') if isinstance(run_id, dict) else run_id}", flush=True)

    deadline = time.time() + args.timeout
    while time.time() < deadline:
        try:
            code, data = bili_login._poll(auth_code)
        except Exception as exc:
            print(f"BILI_POLL_RETRY err={exc}", flush=True)
            time.sleep(3)
            continue
        if code == 0:
            payload = {
                "cookie_info": data.get("cookie_info"),
                "sso": data.get("sso"),
                "token_info": data.get("token_info"),
            }
            payload_text = json.dumps(payload, ensure_ascii=False)
            try:
                out_path = Path(args.cookie_out)
                if not out_path.parent.exists():
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(payload_text, encoding="utf-8")
                saved_msg = f"Cookie 已持久化保存至 `{out_path}`"
            except PermissionError:
                print(f"COOKIE_FALLBACK_JSON={payload_text}", flush=True)
                saved_msg = "Cookie 已在受限沙箱中回传（将由宿主写入本地持久化目录）"

            app_token = os.environ.get("FEISHU_BITABLE_APP_TOKEN", "")
            table_id = os.environ.get("FEISHU_BITABLE_TABLE_ID", "")
            if app_token and table_id:
                now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                bitable_client = FeishuClient(os.environ["FEISHU_APP_ID"], os.environ["FEISHU_APP_SECRET"])
                update_account_status_in_bitable(bitable_client, app_token, table_id, "bilibili", "main-test", "已登录", now)
            reporter.report(
                f"B站扫码成功！{saved_msg}，并同步更新多维表格状态为 **已登录**。",
                idempotency_key=f"bili-login-success-{int(time.time())}",
                title="登录成功 · bilibili",
            )
            print("BILI_LOGIN_SUCCESS", flush=True)
            return 0
        if code == 86038:
            reporter.report(
                "B站二维码已过期，请重新发起登录。",
                idempotency_key=f"bili-login-expired-{int(time.time())}",
                title="登录未完成 · bilibili",
            )
            print("BILI_QR_EXPIRED", flush=True)
            return 2
        time.sleep(3)
    reporter.report(
        "B站二维码登录超时，请重新发起登录。",
        idempotency_key=f"bili-login-timeout-{int(time.time())}",
        title="登录未完成 · bilibili",
    )
    print("BILI_QR_TIMEOUT", flush=True)
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
