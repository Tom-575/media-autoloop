"""Autonomous rule-driven media operation runner and periodic health patrol."""

from __future__ import annotations

import argparse
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .feishu_card import FeishuClient, load_env
from .ledger import PublishLedger, TaskStatus
from .publisher import (
    EaselBilibiliAdapter,
    EaselDouyinAdapter,
    EaselXAdapter,
    PublishOrchestrator,
    PublishRequest,
)


@dataclass(frozen=True)
class PlatformRule:
    platform: str
    account_id: str
    variant: str
    require_approval: bool
    dry_run: bool = False


DEFAULT_RULES: tuple[PlatformRule, ...] = (
    PlatformRule("bilibili", "main-test", "video-16x9", require_approval=False),
    PlatformRule("douyin", "main-test", "video-9x16", require_approval=False),
    PlatformRule("x", "main-test", "post-video", require_approval=True),
)


def load_manifest(manifest_path: str | Path) -> dict[str, Any]:
    """Load and validate a content manifest JSON."""
    data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    for field in ("content_id", "title", "media_path"):
        if not str(data.get(field, "")).strip():
            raise ValueError(f"Manifest missing required field: {field}")
    return data


def build_platform_request(manifest: dict[str, Any], rule: PlatformRule) -> PublishRequest:
    """Adapt manifest fields to a specific platform's constraints."""
    content_id = str(manifest["content_id"]).strip()
    base_title = str(manifest["title"]).strip()
    summary = str(manifest.get("summary") or "").strip()
    source_url = str(manifest.get("source_url") or "").strip()
    tags = tuple(str(t).strip() for t in (manifest.get("tags") or []) if str(t).strip())

    overrides = (manifest.get("platforms") or {}).get(rule.platform) or {}
    title = str(overrides.get("title") or base_title).strip()
    desc = str(overrides.get("description") or summary).strip()
    if source_url and source_url not in desc:
        desc = f"{desc}\n\n原文：{source_url}".strip()

    key = f"{content_id}:{rule.variant}:{rule.platform}:{rule.account_id}"
    return PublishRequest(
        idempotency_key=key,
        content_id=content_id,
        variant=rule.variant,
        platform=rule.platform,
        account_id=rule.account_id,
        title=title,
        media_path=str(overrides.get("media_path") or manifest["media_path"]),
        description=desc,
        tags=tags,
        dry_run=rule.dry_run,
    )


def check_bilibili_cookie_health(cookie_path: Path, now_ts: float | None = None) -> dict[str, Any]:
    """Check whether biliup cookies.json exists and has an unexpired SESSDATA cookie."""
    if not cookie_path.exists():
        return {"platform": "bilibili", "ok": False, "reason": "cookie_missing"}
    try:
        data = json.loads(cookie_path.read_text(encoding="utf-8"))
    except Exception:
        return {"platform": "bilibili", "ok": False, "reason": "cookie_corrupt"}

    cookies = (data.get("cookie_info") or {}).get("cookies") or []
    sess = next((c for c in cookies if c.get("name") == "SESSDATA"), None)
    if not sess or not sess.get("value"):
        return {"platform": "bilibili", "ok": False, "reason": "sessdata_missing"}

    now = now_ts if now_ts is not None else time.time()
    expires = float(sess.get("expires") or 0)
    if expires and expires <= now:
        return {"platform": "bilibili", "ok": False, "reason": "cookie_expired"}
    days_left = round((expires - now) / 86400, 1) if expires else None
    return {"platform": "bilibili", "ok": True, "days_left": days_left}


def run_manifest(
    manifest_path: str | Path,
    orchestrator: PublishOrchestrator,
    rules: tuple[PlatformRule, ...] = DEFAULT_RULES,
) -> list[dict[str, str]]:
    """Fan out a content manifest across configured platform rules."""
    manifest = load_manifest(manifest_path)
    results: list[dict[str, str]] = []
    for rule in rules:
        req = build_platform_request(manifest, rule)
        task = orchestrator.submit(req, require_approval=rule.require_approval)
        results.append(
            {
                "idempotency_key": task.idempotency_key,
                "platform": task.platform,
                "status": task.status.value,
                "public_url": task.public_url,
            }
        )
    return results


def notify_publish_result(client: FeishuClient, receive_id: str, receive_id_type: str, task_status: TaskStatus, platform: str, title: str, url: str) -> str:
    """Send concise link + status card to Feishu upon publish completion."""
    link_line = f"**链接**：{url}" if url else "**链接**：已进入草稿/审核，请在创作中心查看"
    card = {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"发布完成 · {platform}（{task_status.value}）"},
            "template": "green" if task_status in {TaskStatus.PUBLISHED, TaskStatus.DRAFT, TaskStatus.REVIEWING} else "orange",
        },
        "body": {
            "elements": [
                {"tag": "markdown", "content": f"**标题**：{title}\n{link_line}"}
            ]
        },
    }
    return client.send_card(receive_id, receive_id_type, card, uuid=f"res-{platform}-{int(time.time())}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Autonomous media operation runner and patrol.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Run a content manifest through configured platform rules.")
    p_run.add_argument("--manifest", required=True)
    p_run.add_argument("--env", default=".env")
    p_run.add_argument("--dry-run", action="store_true")

    p_patrol = sub.add_parser("patrol", help="Check persisted account cookie health.")
    p_patrol.add_argument("--cookie", default=str(Path.home() / ".media_operation" / "profiles" / "bilibili_main-test" / "cookies.json"))

    args = parser.parse_args()
    if args.cmd == "patrol":
        health = check_bilibili_cookie_health(Path(args.cookie))
        print(json.dumps(health, ensure_ascii=False))
        return 0 if health["ok"] else 1

    load_env(args.env)
    db_path = ":memory:" if args.dry_run else os.environ.get("LEDGER_DB_PATH", "data/media_ledger.db")
    ledger = PublishLedger(db_path)
    adapters = {
        "bilibili": EaselBilibiliAdapter(),
        "douyin": EaselDouyinAdapter(),
        "x": EaselXAdapter(),
    }
    rules = tuple(
        PlatformRule(r.platform, r.account_id, r.variant, require_approval=False if args.dry_run else r.require_approval, dry_run=args.dry_run)
        for r in DEFAULT_RULES
    )
    orch = PublishOrchestrator(ledger=ledger, adapters=adapters)
    res = run_manifest(args.manifest, orch, rules=rules)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
