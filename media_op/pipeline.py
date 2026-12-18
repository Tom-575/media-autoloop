"""Unified end-to-end pipeline: film/Easel project -> manifest -> idempotent publish -> analytics review."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .analytics import AnalyticsStore, build_review_card
from .autopilot import DEFAULT_RULES, PlatformRule, build_platform_request
from .dsbot_bridge import DSBotError, DSBotReporter
from .easel_bridge import check_easel_readiness, storyboard_to_manifest
from .feishu_card import load_env
from .ledger import PublishLedger, TaskStatus
from .publisher import (
    EaselBilibiliAdapter,
    EaselDouyinAdapter,
    EaselXAdapter,
    PublishOrchestrator,
)


def run_project_pipeline(
    project_dir: str | Path,
    ledger: PublishLedger,
    analytics: AnalyticsStore,
    adapters: dict[str, Any],
    *,
    rules: tuple[PlatformRule, ...] = DEFAULT_RULES,
    require_approval: bool = False,
) -> dict[str, Any]:
    """Execute the full project -> manifest -> publish -> analytics snapshot loop."""
    manifest = storyboard_to_manifest(project_dir)
    orch = PublishOrchestrator(ledger=ledger, adapters=adapters)

    dispatched: list[dict[str, str]] = []
    for rule in rules:
        req = build_platform_request(manifest, rule)
        task = orch.submit(req, require_approval=require_approval)
        dispatched.append(
            {
                "idempotency_key": task.idempotency_key,
                "platform": task.platform,
                "status": task.status.value,
                "public_url": task.public_url,
            }
        )
        if task.status in {TaskStatus.PUBLISHED, TaskStatus.DRAFT, TaskStatus.REVIEWING}:
            analytics.record_snapshot(task.idempotency_key, task.platform, "0h", views=0, likes=0)

    summary = analytics.summarize()
    return {
        "content_id": manifest["content_id"],
        "dispatched": dispatched,
        "analytics": summary,
        "easel": check_easel_readiness(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run end-to-end media_op pipeline.")
    parser.add_argument("--project-dir", required=True, help="Film/Easel project directory with storyboard.json")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--notify-feishu", action="store_true")
    parser.add_argument("--notify-dsbot", action="store_true", help="also forward the event summary to DSbot media_Bot")
    args = parser.parse_args()

    load_env(args.env)
    db_path = ":memory:" if args.dry_run else os.environ.get("LEDGER_DB_PATH", "data/media_ledger.db")
    ledger = PublishLedger(db_path)
    analytics = AnalyticsStore(db_path)
    adapters = {
        "bilibili": EaselBilibiliAdapter(),
        "douyin": EaselDouyinAdapter(),
        "x": EaselXAdapter(),
    }
    rules = tuple(
        PlatformRule(r.platform, r.account_id, r.variant, require_approval=False, dry_run=args.dry_run)
        for r in DEFAULT_RULES
    )
    report = run_project_pipeline(args.project_dir, ledger, analytics, adapters, rules=rules)
    print(json.dumps(report, ensure_ascii=False, indent=2))

    if args.notify_feishu or args.notify_dsbot:
        try:
            reporter = DSBotReporter(env_path=args.env)
            if args.notify_feishu:
                card = build_review_card(report["analytics"])
                reporter.report_card(
                    card,
                    idempotency_key=f"pipe-{report['content_id']}",
                    title="Easel 流水线复盘",
                )
            if args.notify_dsbot:
                reporter.report(
                    (
                        f"Easel 流水线事件：content_id={report['content_id']}，"
                        f"分发任务 {len(report['dispatched'])} 条，"
                        f"请核对台账并决定是否需要人工批阅。"
                    ),
                    idempotency_key=f"pipe:{report['content_id']}:{report['dispatched'][0]['idempotency_key'] if report['dispatched'] else 'empty'}",
                    title="Easel 流水线事件",
                )
        except DSBotError as exc:
            print(json.dumps({"dsbot_error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
