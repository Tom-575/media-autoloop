"""Generate Bilibili TV QR code, send it to Feishu via media_bot, and poll until scanned."""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from .accounts import update_account_status_in_bitable
from .feishu_card import FeishuClient, build_qr_login_card, load_env


def upload_png_bytes(client: FeishuClient, png_bytes: bytes, filename: str = "qr.png") -> str:
    boundary = "----MediaOpFeishuBoundary7MA4YWxkTrZu0gW"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="image_type"\r\n\r\nmessage\r\n'
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="image"; filename="{filename}"\r\n'
        f"Content-Type: image/png\r\n\r\n"
    ).encode("utf-8") + png_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
    token = client.get_tenant_access_token()
    req = urllib.request.Request(
        f"{client.base_url}/im/v1/images",
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("code", 0) != 0:
        raise RuntimeError(f"Feishu upload_image error {data.get('code')}: {data.get('msg')}")
    return str(data["data"]["image_key"])


def main() -> int:
    parser = argparse.ArgumentParser(description="Bilibili QR login via Feishu card.")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--cookie-out", required=True)
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()

    import segno

    sys.path.insert(0, r"E:\project\OPC\ai_media\services\easel\src\skills\shared\scripts")
    import bili_login  # type: ignore

    load_env(args.env)
    client = FeishuClient(os.environ["FEISHU_APP_ID"], os.environ["FEISHU_APP_SECRET"])
    url, auth_code = bili_login._gen_qr()

    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="png", scale=8, border=2)
    img_key = upload_png_bytes(client, buf.getvalue(), "bilibili_qr.png")

    card = build_qr_login_card(
        "bilibili",
        img_key,
        "请用 **哔哩哔哩手机 App** 扫描下方二维码登录（有效期约 3 分钟，扫完自动保存 Cookie 并更新多维表格）：",
    )
    mid = client.send_card(
        os.environ["FEISHU_RECEIVE_ID"],
        os.environ["FEISHU_RECEIVE_ID_TYPE"],
        card,
        uuid=f"bili-qr-{int(time.time())}",
    )
    print(f"BILI_QR_CARD_SENT message_id={mid}", flush=True)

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
                update_account_status_in_bitable(client, app_token, table_id, "bilibili", "main-test", "已登录", now)
            done_card = {
                "schema": "2.0",
                "config": {"update_multi": True},
                "header": {"title": {"tag": "plain_text", "content": "已登录：bilibili"}, "template": "green"},
                "body": {
                    "elements": [
                        {
                            "tag": "markdown",
                            "content": f"B站扫码成功！{saved_msg}，并同步更新多维表格状态为 **已登录**。",
                        }
                    ]
                },
            }
            client.patch_card(mid, done_card)
            print("BILI_LOGIN_SUCCESS", flush=True)
            return 0
        if code == 86038:
            print("BILI_QR_EXPIRED", flush=True)
            return 2
        time.sleep(3)
    print("BILI_QR_TIMEOUT", flush=True)
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
