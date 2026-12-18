"""Approval gate around cli-anything-easel publishing with ledger and Feishu notifications.

Commands:
  request  register task, send approval prompt to Feishu
  approve  record human approval (text reply from media_bot)
  reject   record human rejection
  preview  run preflight + CLI submit dry-run without mutating publish state
  execute  require approved state, claim ledger, call Easel CLI adapter once
  status   show ledger task
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

from .dsbot_bridge import DSBotError, DSBotReporter
from .easel_cli import EaselCliError
from .feishu_card import build_approval_card, load_env
from .ledger import PublishLedger, PublishTask, TaskStatus
from .publisher import EaselCliBilibiliAdapter, PublishOutcome, PublishRequest

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = ROOT / "data" / "media_ledger.db"
DEFAULT_PAYLOAD_DIR = ROOT / "data" / "publish_payloads"
DEFAULT_PAUSE_FILE = ROOT / "data" / "publish_paused.json"


class PublishGateError(RuntimeError):
    pass


class PublishGatePermissionError(PublishGateError):
    pass


class PublishGate:
    def __init__(
        self,
        ledger: PublishLedger,
        adapter: EaselCliBilibiliAdapter,
        *,
        reporter: Any | None = None,
        payload_dir: str | Path = DEFAULT_PAYLOAD_DIR,
        allowed_operators: set[str] | None = None,
    ) -> None:
        self.ledger = ledger
        self.adapter = adapter
        self.reporter = reporter
        self.payload_dir = Path(payload_dir)
        self.payload_dir.mkdir(parents=True, exist_ok=True)
        self.allowed_operators = allowed_operators

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def _digest(key: str) -> str:
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]

    def _payload_path(self, key: str) -> Path:
        return self.payload_dir / f"{self._digest(key)}.json"

    def _save_payload(self, key: str, payload: dict[str, Any]) -> None:
        target = self._payload_path(key)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)

    def _load_payload(self, key: str, task: PublishTask) -> dict[str, Any]:
        path = self._payload_path(key)
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError):
                pass
        return {
            "media_path": task.payload_path,
            "description": "",
            "tags": [],
            "title": task.title,
        }

    @staticmethod
    def _task_dict(task: PublishTask, **extra: Any) -> dict[str, Any]:
        data = {
            "idempotency_key": task.idempotency_key,
            "status": task.status.value,
            "platform": task.platform,
            "title": task.title,
            "public_url": task.public_url,
            "remote_id": task.remote_id,
            "error": task.error,
            "approved_by": task.approved_by,
            "approval_message_id": task.approval_message_id,
            "attempt_count": task.attempt_count,
        }
        data.update(extra)
        return data

    def _send_card(self, title: str, content: str, uuid: str) -> str:
        if self.reporter is None:
            raise PublishGateError("DSbot reporter is required for approval/notification")
        result = self.reporter.report(content, idempotency_key=uuid, title=title)
        return str((result or {}).get("runId") or "") if isinstance(result, dict) else ""

    def _send_card_card(self, card: dict[str, Any], uuid: str) -> str:
        if self.reporter is None:
            raise PublishGateError("DSbot reporter is required for approval/notification")
        header = card.get("header") or {}
        title_obj = header.get("title") or {}
        title = str(title_obj.get("content") or "发布审批")
        result = self.reporter.report_card(card, idempotency_key=uuid, title=title)
        return str((result or {}).get("runId") or "") if isinstance(result, dict) else ""

    def _maybe_notify(self, title: str, content: str, uuid: str) -> dict[str, Any]:
        if self.reporter is None:
            return {"notified": False, "reason": "dsbot unavailable"}
        try:
            message_id = self._send_card(title, content, uuid)
            return {"notified": True, "message_id": message_id}
        except Exception as exc:  # noqa: BLE001
            return {"notified": False, "error": str(exc)}

    def _build_request(self, task: PublishTask) -> PublishRequest:
        payload = self._load_payload(task.idempotency_key, task)
        return PublishRequest(
            idempotency_key=task.idempotency_key,
            content_id=task.content_id,
            variant=task.variant,
            platform=task.platform,
            account_id=task.account_id,
            title=str(payload.get("title") or task.title),
            media_path=str(payload.get("media_path") or task.payload_path),
            description=str(payload.get("description") or ""),
            tags=tuple(str(x) for x in (payload.get("tags") or [])),
            dry_run=False,
        )

    def _result_notification(self, task: PublishTask, outcome: PublishOutcome) -> dict[str, Any]:
        status_label = {
            TaskStatus.PUBLISHED: "发布成功",
            TaskStatus.FAILED: "发布失败",
            TaskStatus.MANUAL_REQUIRED: "需要人工处理",
            TaskStatus.DRAFT: "已预览",
        }.get(outcome.status, outcome.status.value)
        lines = [
            f"**任务**：{task.title}",
            f"**幂等键**：`{task.idempotency_key}`",
            f"**状态**：{status_label}",
        ]
        if outcome.public_url:
            lines.append(f"**链接**：{outcome.public_url}")
        if outcome.remote_id:
            lines.append(f"**远端 ID**：{outcome.remote_id}")
        if outcome.error:
            lines.append(f"**原因**：{outcome.error}")
        if outcome.status in {TaskStatus.FAILED, TaskStatus.MANUAL_REQUIRED}:
            lines.append("请先到平台后台核对结果，再决定是否重新提交；不要直接重复发布。")
        uuid = f"publish-result-{self._digest(task.idempotency_key)}-{task.attempt_count}"
        return self._maybe_notify(f"发布结果 · {task.platform}", "\n".join(lines), uuid)

    # -- actions -----------------------------------------------------------
    def request(
        self,
        *,
        content_id: str,
        variant: str,
        platform: str,
        account_id: str,
        title: str,
        media_path: str,
        description: str = "",
        tags: list[str] | tuple[str, ...] | None = None,
        notify: bool = True,
    ) -> dict[str, Any]:
        if not title.strip():
            raise PublishGateError("title is required")
        if not media_path.strip():
            raise PublishGateError("media_path is required")
        task = self.ledger.register_task(
            content_id=content_id,
            variant=variant,
            platform=platform,
            account_id=account_id,
            title=title.strip(),
            payload_path=media_path,
        )
        self._save_payload(
            task.idempotency_key,
            {
                "title": title.strip(),
                "media_path": media_path,
                "description": description,
                "tags": [str(x) for x in (tags or [])],
            },
        )
        if task.status == TaskStatus.PENDING:
            if not notify:
                return self._task_dict(task)
            uuid = f"publish-approval-{self._digest(task.idempotency_key)}"
            message_id = self._send_card_card(build_approval_card(task), uuid)
            task = self.ledger.bind_approval_card(task.idempotency_key, message_id)
        return self._task_dict(task)

    def approve(self, idempotency_key: str, *, approved_by: str, comment: str = "") -> dict[str, Any]:
        if not approved_by.strip():
            raise PublishGateError("approved_by is required")
        if self.allowed_operators and approved_by not in self.allowed_operators:
            raise PublishGatePermissionError(f"operator not allowed: {approved_by}")
        task = self.ledger.get_task(idempotency_key)
        if task is None:
            raise PublishGateError(f"unknown task: {idempotency_key}")
        if not task.approval_message_id:
            raise PublishGateError("task has no bound approval message")
        updated = self.ledger.record_decision(
            idempotency_key,
            task.approval_message_id,
            approved_by.strip(),
            approved=True,
            comment=comment,
        )
        return self._task_dict(updated)

    def reject(self, idempotency_key: str, *, rejected_by: str, comment: str = "") -> dict[str, Any]:
        if not rejected_by.strip():
            raise PublishGateError("rejected_by is required")
        if self.allowed_operators and rejected_by not in self.allowed_operators:
            raise PublishGatePermissionError(f"operator not allowed: {rejected_by}")
        task = self.ledger.get_task(idempotency_key)
        if task is None:
            raise PublishGateError(f"unknown task: {idempotency_key}")
        if not task.approval_message_id:
            raise PublishGateError("task has no bound approval message")
        updated = self.ledger.record_decision(
            idempotency_key,
            task.approval_message_id,
            rejected_by.strip(),
            approved=False,
            comment=comment,
        )
        return self._task_dict(updated)

    def preview(self, idempotency_key: str) -> dict[str, Any]:
        task = self.ledger.get_task(idempotency_key)
        if task is None:
            raise PublishGateError(f"unknown task: {idempotency_key}")
        req = self._build_request(task)
        preview = self.adapter.preview(req)
        return {
            "idempotency_key": idempotency_key,
            "status": task.status.value,
            "dry_run": True,
            "ok": bool(preview.get("ok")),
            "preview": preview,
            "issues": preview.get("issues", []),
        }

    def execute(self, idempotency_key: str, *, dry_run: bool = False) -> dict[str, Any]:
        if dry_run:
            return self.preview(idempotency_key)
        task = self.ledger.get_task(idempotency_key)
        if task is None:
            raise PublishGateError(f"unknown task: {idempotency_key}")
        if task.status == TaskStatus.PUBLISHED:
            return self._task_dict(task, cached=True)
        if task.status not in {TaskStatus.APPROVED, TaskStatus.FAILED}:
            raise PublishGatePermissionError(f"task not approved for execute: current status is {task.status.value}")
        claim = self.ledger.claim_for_publish(idempotency_key)
        if not claim.acquired:
            return self._task_dict(claim.task, cached=True, reason=claim.reason)
        req = self._build_request(claim.task)
        try:
            outcome = self.adapter.publish(req)
        except Exception as exc:  # noqa: BLE001
            error = f"uncertain publish state, verify platform before retry: {exc}"[:500]
            updated = self.ledger.complete_publish(idempotency_key, TaskStatus.MANUAL_REQUIRED, error=error)
            notification = self._result_notification(updated, PublishOutcome(TaskStatus.MANUAL_REQUIRED, error=error))
            return self._task_dict(updated, notification=notification)
        updated = self.ledger.complete_publish(
            idempotency_key,
            outcome.status,
            remote_id=outcome.remote_id,
            public_url=outcome.public_url,
            error=outcome.error,
        )
        notification = self._result_notification(updated, outcome)
        return self._task_dict(updated, notification=notification)

    def status(self, idempotency_key: str) -> dict[str, Any]:
        task = self.ledger.get_task(idempotency_key)
        if task is None:
            raise PublishGateError(f"unknown task: {idempotency_key}")
        return self._task_dict(task)


def _parse_tags(raw: str) -> list[str]:
    return [part.strip() for part in (raw or "").split(",") if part.strip()]


def _build_gate(args: argparse.Namespace, env: dict[str, str]) -> PublishGate:
    ledger = PublishLedger(args.db)
    adapter = EaselCliBilibiliAdapter(outputs_root=args.outputs_root or env.get("EASEL_OUTPUTS_DIR") or None)
    reporter = None
    if not args.no_feishu:
        try:
            reporter = DSBotReporter(env_path=args.env)
        except DSBotError:
            reporter = None
    allowed_raw = env.get("FEISHU_ALLOWED_OPERATORS", "")
    allowed = {x.strip() for x in allowed_raw.split(",") if x.strip()} or None
    return PublishGate(
        ledger,
        adapter,
        reporter=reporter,
        payload_dir=args.payload_dir,
        allowed_operators=allowed,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Approval gate for Easel CLI publishing.")
    parser.add_argument("--env", default=str(ROOT / ".env"))
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH))
    parser.add_argument("--payload-dir", default=str(DEFAULT_PAYLOAD_DIR))
    parser.add_argument("--outputs-root", default="")
    parser.add_argument("--no-feishu", action="store_true", help="Skip Feishu approval/notification calls.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_req = sub.add_parser("request", help="register task and send approval prompt")
    p_req.add_argument("--content-id", required=True)
    p_req.add_argument("--variant", default="main")
    p_req.add_argument("--platform", default="bilibili")
    p_req.add_argument("--account-id", default="main")
    p_req.add_argument("--title", required=True)
    p_req.add_argument("--media", required=True)
    p_req.add_argument("--description", default="")
    p_req.add_argument("--tags", default="")
    p_req.add_argument("--no-notify", action="store_true")
    for name, label in (("approve", "by"), ("reject", "by")):
        p = sub.add_parser(name, help=f"{name} a publish task")
        p.add_argument("idempotency_key")
        p.add_argument("--" + label, required=True)
        p.add_argument("--comment", default="")
    for name in ("preview", "status"):
        p = sub.add_parser(name, help=f"{name} a publish task")
        p.add_argument("idempotency_key")
    p_exec = sub.add_parser("execute", help="execute approved publish task")
    p_exec.add_argument("idempotency_key")
    p_exec.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    env = load_env(args.env)
    try:
        gate = _build_gate(args, env)
        if args.cmd == "request":
            result = gate.request(
                content_id=args.content_id,
                variant=args.variant,
                platform=args.platform,
                account_id=args.account_id,
                title=args.title,
                media_path=args.media,
                description=args.description,
                tags=_parse_tags(args.tags),
                notify=not args.no_notify,
            )
        elif args.cmd == "approve":
            result = gate.approve(args.idempotency_key, approved_by=args.by, comment=args.comment)
        elif args.cmd == "reject":
            result = gate.reject(args.idempotency_key, rejected_by=args.by, comment=args.comment)
        elif args.cmd == "preview":
            result = gate.preview(args.idempotency_key)
        elif args.cmd == "execute":
            result = gate.execute(args.idempotency_key, dry_run=args.dry_run)
        else:
            result = gate.status(args.idempotency_key)
    except (PublishGateError, EaselCliError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
