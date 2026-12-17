"""Platform account persistence registry + Feishu Bitable sync."""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .feishu_card import FeishuClient, load_env


@dataclass(frozen=True)
class AccountEntry:
    platform: str
    account_id: str
    auth_method: str
    profile_dir: str
    status: str
    last_verified_at: str
    notes: str


DEFAULT_ACCOUNTS: tuple[AccountEntry, ...] = (
    AccountEntry("bilibili", "main-test", "扫码 / biliup Cookie", "~/.media_operation/profiles/bilibili_main-test", "待登录", "", "优先用 Easel biliup / Playwright 持久化"),
    AccountEntry("douyin", "main-test", "扫码 / 持久化 Profile", "~/.media_operation/profiles/douyin_main-test", "待登录", "", "复用 Easel douyin Playwright Profile"),
    AccountEntry("xiaohongshu", "main-test", "扫码 / 人工确认", "~/.media_operation/profiles/xhs_main-test", "待登录", "", "风控较严，建议飞书卡片确认后再发"),
    AccountEntry("wechat_mp", "main-test", "扫码 + AppSecret", "~/.media_operation/profiles/wxmp_main-test", "待登录", "", "草稿自动入库，发表可飞书推送扫码"),
    AccountEntry("youtube", "main-test", "Google OAuth / AiToEarn", "~/.media_operation/profiles/yt_main-test", "待配置", "", "海外视频主力，后续接 AiToEarn MCP"),
    AccountEntry("x", "main-test", "持久化 Profile / OAuth", "~/.media_operation/profiles/x_main-test", "待登录", "", "支持 Easel 或 AiToEarn"),
)


def create_accounts_bitable(
    client: FeishuClient,
    owner_member_id: str,
    owner_member_type: str = "unionid",
    accounts: tuple[AccountEntry, ...] = DEFAULT_ACCOUNTS,
) -> dict[str, str]:
    """Create a Feishu Bitable for account persistence tracking and share it with the owner."""
    token = client.get_tenant_access_token()

    app_res = client._request(
        "POST",
        "/bitable/v1/apps",
        {"name": "自媒体账号与持久化登录台账"},
        token=token,
    )
    app_data = app_res["data"]["app"]
    app_token = str(app_data["app_token"])
    app_url = str(app_data["url"])
    table_id = str(app_data.get("default_table_id") or "")

    if not table_id:
        tables_res = client._request("GET", f"/bitable/v1/apps/{app_token}/tables", {}, token=token)
        table_id = str(tables_res["data"]["items"][0]["table_id"])

    if owner_member_id:
        client._request(
            "POST",
            f"/drive/v1/permissions/{app_token}/members?type=bitable&need_notification=true",
            {
                "member_type": owner_member_type,
                "member_id": owner_member_id,
                "perm": "full_access",
            },
            token=token,
        )

    fields_spec: list[dict[str, Any]] = [
        {"field_name": "平台", "type": 1},
        {"field_name": "账号ID", "type": 1},
        {"field_name": "登录方式", "type": 1},
        {"field_name": "持久化Profile路径", "type": 1},
        {"field_name": "登录状态", "type": 1},
        {"field_name": "最近验证时间", "type": 1},
        {"field_name": "备注", "type": 1},
    ]
    for spec in fields_spec:
        client._request(
            "POST",
            f"/bitable/v1/apps/{app_token}/tables/{table_id}/fields",
            spec,
            token=token,
        )

    records = [
        {
            "fields": {
                "平台": item.platform,
                "账号ID": item.account_id,
                "登录方式": item.auth_method,
                "持久化Profile路径": item.profile_dir,
                "登录状态": item.status,
                "最近验证时间": item.last_verified_at,
                "备注": item.notes,
            }
        }
        for item in accounts
    ]
    client._request(
        "POST",
        f"/bitable/v1/apps/{app_token}/tables/{table_id}/records/batch_create",
        {"records": records},
        token=token,
    )

    return {"app_token": app_token, "table_id": table_id, "url": app_url}


def cleanup_default_bitable_noise(client: FeishuClient, app_token: str, table_id: str) -> dict[str, int]:
    """Remove Feishu's auto-created blank rows and unused default columns ('文本', '单选', '日期', '附件')."""
    token = client.get_tenant_access_token()
    recs = client._request(
        "GET",
        f"/bitable/v1/apps/{app_token}/tables/{table_id}/records?page_size=100",
        {},
        token=token,
    ).get("data", {}).get("items", [])
    empty_ids = [r["record_id"] for r in recs if not r.get("fields")]
    if empty_ids:
        client._request(
            "POST",
            f"/bitable/v1/apps/{app_token}/tables/{table_id}/records/batch_delete",
            {"records": empty_ids},
            token=token,
        )

    deleted_fields = 0
    fields = client._request(
        "GET",
        f"/bitable/v1/apps/{app_token}/tables/{table_id}/fields",
        {},
        token=token,
    ).get("data", {}).get("items", [])
    for f in fields:
        if f.get("field_name") in {"单选", "日期", "附件", "文本"}:
            fid = f["field_id"]
            try:
                client._request("DELETE", f"/bitable/v1/apps/{app_token}/tables/{table_id}/fields/{fid}", {}, token=token)
                deleted_fields += 1
            except Exception:
                # Feishu does not allow deleting the primary first column; leave it if primary.
                pass
    return {"deleted_rows": len(empty_ids), "deleted_fields": deleted_fields}


def update_account_status_in_bitable(
    client: FeishuClient,
    app_token: str,
    table_id: str,
    platform: str,
    account_id: str,
    status: str,
    verified_at: str,
) -> bool:
    """Find matching (platform, account_id) record in Bitable and update its status."""
    token = client.get_tenant_access_token()
    res = client._request(
        "GET",
        f"/bitable/v1/apps/{app_token}/tables/{table_id}/records?page_size=100",
        {},
        token=token,
    )
    for item in res.get("data", {}).get("items", []):
        fields = item.get("fields", {})
        if fields.get("平台") == platform and fields.get("账号ID") == account_id:
            record_id = item["record_id"]
            client._request(
                "PUT",
                f"/bitable/v1/apps/{app_token}/tables/{table_id}/records/{record_id}",
                {"fields": {"登录状态": status, "最近验证时间": verified_at}},
                token=token,
            )
            return True
    return False


def render_accounts_markdown(accounts: tuple[AccountEntry, ...] = DEFAULT_ACCOUNTS, bitable_url: str = "") -> str:
    """Render a clean local Markdown mirror of the account persistence table."""
    lines = [
        "# 自媒体账号与持久化登录台账",
        "",
        f"> 飞书多维表格同步地址：{bitable_url}" if bitable_url else "> 本地账号台账（未绑定飞书多维表格）",
        "",
        "| 平台 | 账号ID | 登录方式 | 持久化 Profile 路径 | 登录状态 | 最近验证时间 | 备注 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for a in accounts:
        lines.append(
            f"| {a.platform} | {a.account_id} | {a.auth_method} | `{a.profile_dir}` | {a.status} | {a.last_verified_at or '-'} | {a.notes} |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Create Feishu Bitable and local accounts.md.")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--out-md", default="accounts.md")
    args = parser.parse_args()

    load_env(args.env)
    client = FeishuClient(
        app_id=os.environ.get("FEISHU_APP_ID", ""),
        app_secret=os.environ.get("FEISHU_APP_SECRET", ""),
    )
    owner_id = os.environ.get("FEISHU_RECEIVE_ID", "")
    id_type = os.environ.get("FEISHU_RECEIVE_ID_TYPE", "union_id")
    member_type = "unionid" if id_type == "union_id" else "openid"

    info = create_accounts_bitable(client, owner_member_id=owner_id, owner_member_type=member_type)
    md_text = render_accounts_markdown(bitable_url=info["url"])
    Path(args.out_md).write_text(md_text, encoding="utf-8")
    print(f"BITABLE_CREATED url={info['url']} app_token={info['app_token']} table_id={info['table_id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
