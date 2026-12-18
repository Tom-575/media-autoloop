"""Minimal Feishu Card 2.0 approval builder, HTTP sender, and callback handler."""

from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .ledger import PublishLedger, PublishTask

FEISHU_BASE_URL = "https://open.feishu.cn/open-apis"


@dataclass(frozen=True)
class ApprovalOption:
    key: str
    label: str
    description: str
    approved: bool


DEFAULT_OPTIONS = (
    ApprovalOption("approve", "确认发布", "按当前适配标题与素材立即分发", True),
    ApprovalOption("draft_only", "仅存草稿", "保留人工最终检查后再手动公开", False),
    ApprovalOption("reject", "暂不发布", "挂起本条任务并等待修改", False),
)


def load_env(env_path: str | Path = ".env") -> dict[str, str]:
    """Load key=value pairs from .env without overriding already-set env vars."""
    path = Path(env_path)
    loaded: dict[str, str] = {}
    if not path.exists():
        return loaded
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        loaded[key] = value
        os.environ.setdefault(key, value)
    return loaded


def build_approval_card(
    task: PublishTask,
    options: tuple[ApprovalOption, ...] = DEFAULT_OPTIONS,
    recommend_key: str = "approve",
) -> dict[str, Any]:
    """Build Feishu Card 2.0 review card: single-select + other input + confirm button."""
    option_lines = []
    for opt in options:
        prefix = "【推荐】" if opt.key == recommend_key else ""
        option_lines.append(f"- **{prefix}{opt.label}**：{opt.description}")
    info = (
        f"**内容编号**：`{task.content_id}` ({task.variant})\n"
        f"**目标渠道**：`{task.platform}` · 账号 `{task.account_id}`\n"
        f"**拟定标题**：{task.title or '（未设置标题）'}\n"
        f"**幂等键**：`{task.idempotency_key}`\n\n"
        + "\n".join(option_lines)
    )
    return {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"内容发布批阅 · {task.platform}"},
            "template": "blue",
        },
        "body": {
            "elements": [
                {"tag": "markdown", "content": info},
                {"tag": "hr"},
                {
                    "tag": "form",
                    "name": "approval_form",
                    "elements": [
                        {
                            "tag": "select_static",
                            "name": "choice",
                            "required": True,
                            "placeholder": {"tag": "plain_text", "content": "请选择处置方式"},
                            "options": [
                                {"text": {"tag": "plain_text", "content": opt.label}, "value": opt.key}
                                for opt in options
                            ],
                        },
                        {
                            "tag": "input",
                            "name": "other",
                            "placeholder": {
                                "tag": "plain_text",
                                "content": "其他：自定义指令（标题改成 X 再发 / 换封面 / 延到明早 8 点）",
                            },
                            "width": "fill",
                        },
                        {
                            "tag": "button",
                            "name": "submit",
                            "text": {"tag": "plain_text", "content": "确认提交"},
                            "type": "primary",
                            "form_action_type": "submit",
                            "value": {
                                "action": "media_approval_choice",
                                "idempotency_key": task.idempotency_key,
                            },
                        },
                    ],
                },
            ]
        },
    }


def build_decided_card(task: PublishTask, choice_label: str, operator_id: str, comment: str = "") -> dict[str, Any]:
    """Build patched Feishu Card 2.0 removing interactive buttons after decision."""
    note = f"\n**批注**：{comment}" if comment else ""
    template = {"approved": "green", "drafted": "blue"}.get(task.status.value, "orange")
    return {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"已批阅：{choice_label} · {task.platform}"},
            "template": template,
        },
        "body": {
            "elements": [
                {
                    "tag": "markdown",
                    "content": (
                        f"**内容编号**：`{task.content_id}` ({task.variant})\n"
                        f"**目标渠道**：`{task.platform}` · 账号 `{task.account_id}`\n"
                        f"**最终状态**：`{task.status.value}`\n"
                        f"**批阅人**：`{operator_id}`{note}"
                    ),
                }
            ]
        },
    }


def handle_card_callback(
    event: dict[str, Any],
    ledger: PublishLedger,
    allowed_operators: set[str] | None = None,
) -> dict[str, Any]:
    """Verify operator_id & message_id, update ledger, and return patched card response."""
    operator_id = str(event.get("operator", {}).get("open_id") or event.get("open_id") or "").strip()
    message_id = str(event.get("context", {}).get("open_message_id") or event.get("open_message_id") or "").strip()
    raw_action_value = event.get("action", {}).get("value") or {}
    if isinstance(raw_action_value, str):
        try:
            raw_action_value = json.loads(raw_action_value)
        except ValueError:
            raw_action_value = {"raw": raw_action_value}
    action_value = raw_action_value if isinstance(raw_action_value, dict) else {}
    form_value = event.get("action", {}).get("form_value") or {}
    if isinstance(form_value, str):
        try:
            form_value = json.loads(form_value)
        except ValueError:
            form_value = {}
    if not isinstance(form_value, dict):
        form_value = {}

    if not operator_id or not message_id:
        raise ValueError("Missing operator open_id or open_message_id in callback event")
    if allowed_operators and operator_id not in allowed_operators:
        raise PermissionError(f"Operator {operator_id} is not authorized to approve tasks")

    idempotency_key = str(action_value.get("idempotency_key") or "").strip()
    if not idempotency_key:
        resolved = ledger.find_by_approval_message(message_id)
        if resolved is not None:
            idempotency_key = resolved.idempotency_key
    if not idempotency_key:
        raise ValueError("Missing idempotency_key in callback action value and no task bound to message")
    custom = str(form_value.get("other") or "").strip()
    comment = str(form_value.get("comment") or custom or "").strip()
    if custom and form_value.get("comment") and form_value.get("comment") != custom:
        comment = f"{form_value['comment']}；{custom}"
    raw_choice = str(action_value.get("choice_key") or form_value.get("choice") or "").strip()
    choice_key = {
        "确认发布": "approve",
        "仅存草稿": "draft_only",
        "暂不发布": "reject",
        "其他": "other",
    }.get(raw_choice, raw_choice)
    if not choice_key and custom:
        choice_key = "other"
    if not choice_key:
        approved_hint = action_value.get("approved")
        choice_key = "approve" if approved_hint is True else "reject"
    if choice_key == "other":
        approved = False
    elif isinstance(action_value.get("approved"), bool):
        approved = bool(action_value["approved"])
    else:
        approved = choice_key == "approve"
    if choice_key not in {opt.key for opt in DEFAULT_OPTIONS} and choice_key != "other":
        valid = ", ".join(opt.key for opt in DEFAULT_OPTIONS)
        raise ValueError(f"Unsupported choice_key: {choice_key!r}; expected one of {valid}, other")

    updated_task = ledger.record_decision(
        idempotency_key=idempotency_key,
        message_id=message_id,
        operator_id=operator_id,
        approved=approved,
        comment=comment,
        draft_only=choice_key == "draft_only",
    )
    label_map = {opt.key: opt.label for opt in DEFAULT_OPTIONS}
    label_map["other"] = "其他（自定义指令）"
    patched_card = build_decided_card(updated_task, label_map.get(choice_key, choice_key), operator_id, comment)
    return {
        "card": {"type": "raw", "data": patched_card},
        "decision": {
            "idempotency_key": idempotency_key,
            "choice_key": choice_key,
            "approved": approved,
            "comment": comment,
            "task_status": updated_task.status.value,
        },
    }


class FeishuClient:
    """Thin stdlib HTTP client for Feishu Open API (token, send card, patch card)."""

    def __init__(self, app_id: str, app_secret: str, base_url: str = FEISHU_BASE_URL) -> None:
        if not app_id or not app_secret or app_id.startswith("cli_xxx"):
            raise ValueError("Valid FEISHU_APP_ID and FEISHU_APP_SECRET are required")
        self.app_id = app_id
        self.app_secret = app_secret
        self.base_url = base_url.rstrip("/")

    def _request(self, method: str, path: str, body: dict[str, Any], token: str | None = None) -> dict[str, Any]:
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Feishu HTTP {exc.code}: {detail}") from exc
        if data.get("code", 0) != 0:
            raise RuntimeError(f"Feishu API error {data.get('code')}: {data.get('msg')}")
        return data

    def get_tenant_access_token(self) -> str:
        res = self._request(
            "POST",
            "/auth/v3/tenant_access_token/internal",
            {"app_id": self.app_id, "app_secret": self.app_secret},
        )
        return str(res["tenant_access_token"])

    def send_card(self, receive_id: str, receive_id_type: str, card: dict[str, Any], uuid: str) -> str:
        token = self.get_tenant_access_token()
        res = self._request(
            "POST",
            f"/im/v1/messages?receive_id_type={receive_id_type}",
            {
                "receive_id": receive_id,
                "msg_type": "interactive",
                "content": json.dumps(card, ensure_ascii=False),
                "uuid": uuid,
            },
            token=token,
        )
        return str(res["data"]["message_id"])

    def patch_card(self, message_id: str, card: dict[str, Any]) -> None:
        token = self.get_tenant_access_token()
        self._request(
            "PATCH",
            f"/im/v1/messages/{message_id}",
            {"content": json.dumps(card, ensure_ascii=False)},
            token=token,
        )

    def upload_image(self, image_path: str | Path, image_type: str = "message") -> str:
        """Upload a local PNG/JPG image to Feishu and return its image_key."""
        path = Path(image_path)
        raw = path.read_bytes()
        boundary = "----MediaOpFeishuBoundary7MA4YWxkTrZu0gW"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="image_type"\r\n\r\n{image_type}\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="image"; filename="{path.name}"\r\n'
            f"Content-Type: image/png\r\n\r\n"
        ).encode("utf-8") + raw + f"\r\n--{boundary}--\r\n".encode("utf-8")

        token = self.get_tenant_access_token()
        req = urllib.request.Request(
            f"{self.base_url}/im/v1/images",
            data=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Feishu upload_image HTTP {exc.code}: {detail}") from exc
        if data.get("code", 0) != 0:
            raise RuntimeError(f"Feishu upload_image error {data.get('code')}: {data.get('msg')}")
        return str(data["data"]["image_key"])


def build_qr_login_card(platform: str, image_key: str, instruction: str) -> dict[str, Any]:
    """Build Feishu Card 2.0 embedding a QR code image for platform login."""
    return {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"请扫码登录 · {platform}"},
            "template": "blue",
        },
        "body": {
            "elements": [
                {"tag": "markdown", "content": instruction},
                {"tag": "img", "img_key": image_key, "alt": {"tag": "plain_text", "content": f"{platform} 登录二维码"}},
            ]
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Send or dry-run a Feishu approval card.")
    parser.add_argument("--env", default=".env", help="Path to .env file")
    parser.add_argument("--content-id", default="demo-001")
    parser.add_argument("--variant", default="vertical-video")
    parser.add_argument("--platform", default="bilibili")
    parser.add_argument("--account-id", default="main-test")
    parser.add_argument("--title", default="测试发布：AI 自动化工作流演示")
    parser.add_argument("--dry-run", action="store_true", help="Print card JSON without calling Feishu API")
    args = parser.parse_args()

    load_env(args.env)
    db_path = ":memory:" if args.dry_run else os.environ.get("LEDGER_DB_PATH", "data/media_ledger.db")
    ledger = PublishLedger(db_path)
    task = ledger.register_task(
        content_id=args.content_id,
        variant=args.variant,
        platform=args.platform,
        account_id=args.account_id,
        title=args.title,
    )
    card = build_approval_card(task)

    if args.dry_run:
        print(json.dumps(card, ensure_ascii=False, indent=2))
        return 0

    client = FeishuClient(
        app_id=os.environ.get("FEISHU_APP_ID", ""),
        app_secret=os.environ.get("FEISHU_APP_SECRET", ""),
    )
    receive_id = os.environ.get("FEISHU_RECEIVE_ID", "")
    receive_id_type = os.environ.get("FEISHU_RECEIVE_ID_TYPE", "chat_id")
    if not receive_id or receive_id.startswith("oc_xxx"):
        raise ValueError("Valid FEISHU_RECEIVE_ID is required in .env")

    message_id = client.send_card(receive_id, receive_id_type, card, uuid=task.idempotency_key[:50])
    ledger.bind_approval_card(task.idempotency_key, message_id)
    print(f"Sent Feishu approval card: message_id={message_id}, key={task.idempotency_key}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
