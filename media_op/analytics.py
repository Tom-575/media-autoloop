"""Post-publish metrics snapshots, attribution summary, and Feishu review card."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class MetricSnapshot:
    idempotency_key: str
    platform: str
    window: str  # e.g. "24h", "7d"
    views: int
    likes: int
    comments: int
    shares: int
    followers_delta: int
    captured_at: str


class AnalyticsStore:
    """SQLite store for post-publish 24h/7d metrics and attribution summaries."""

    def __init__(self, db_path: str | Path) -> None:
        self._is_memory = str(db_path) == ":memory:"
        self._mem_conn: sqlite3.Connection | None = None
        if self._is_memory:
            self.db_path = Path(":memory:")
            self._mem_conn = sqlite3.connect(":memory:", isolation_level=None)
            self._mem_conn.row_factory = sqlite3.Row
        else:
            self.db_path = Path(db_path)
            if not self.db_path.parent.exists():
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        if self._mem_conn is not None:
            return self._mem_conn
        conn = sqlite3.connect(self.db_path, isolation_level=None, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS metrics_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    idempotency_key TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    window TEXT NOT NULL,
                    views INTEGER NOT NULL DEFAULT 0,
                    likes INTEGER NOT NULL DEFAULT 0,
                    comments INTEGER NOT NULL DEFAULT 0,
                    shares INTEGER NOT NULL DEFAULT 0,
                    followers_delta INTEGER NOT NULL DEFAULT 0,
                    captured_at TEXT NOT NULL,
                    UNIQUE(idempotency_key, window)
                );
                """
            )

    def record_snapshot(
        self,
        idempotency_key: str,
        platform: str,
        window: str,
        *,
        views: int = 0,
        likes: int = 0,
        comments: int = 0,
        shares: int = 0,
        followers_delta: int = 0,
    ) -> MetricSnapshot:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO metrics_snapshots (
                    idempotency_key, platform, window, views, likes, comments, shares, followers_delta, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(idempotency_key, window) DO UPDATE SET
                    views = excluded.views,
                    likes = excluded.likes,
                    comments = excluded.comments,
                    shares = excluded.shares,
                    followers_delta = excluded.followers_delta,
                    captured_at = excluded.captured_at
                """,
                (idempotency_key, platform, window, views, likes, comments, shares, followers_delta, now),
            )
        return MetricSnapshot(idempotency_key, platform, window, views, likes, comments, shares, followers_delta, now)

    def summarize(self) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM metrics_snapshots ORDER BY views DESC").fetchall()
        if not rows:
            return {"total_snapshots": 0, "by_platform": {}, "top_item": None, "recommendations": ["暂无回收数据，先等待发布满 24h 后采集。"]}

        by_platform: dict[str, dict[str, int]] = {}
        for r in rows:
            p = r["platform"]
            bucket = by_platform.setdefault(p, {"count": 0, "views": 0, "engagements": 0, "followers_delta": 0})
            bucket["count"] += 1
            bucket["views"] += int(r["views"])
            bucket["engagements"] += int(r["likes"]) + int(r["comments"]) + int(r["shares"])
            bucket["followers_delta"] += int(r["followers_delta"])

        best_platform = max(by_platform.items(), key=lambda kv: kv[1]["views"])[0]
        top_row = rows[0]
        recs = [
            f"当前主流量来源为 `{best_platform}`，下一轮优先复用该渠道的标题与开场结构。",
        ]
        if any(v["views"] > 0 and v["engagements"] / max(v["views"], 1) < 0.02 for v in by_platform.values()):
            recs.append("部分渠道互动率低于 2%，建议在结尾增加明确提问或观点选择以拉高评论率。")

        return {
            "total_snapshots": len(rows),
            "by_platform": by_platform,
            "top_item": {
                "idempotency_key": top_row["idempotency_key"],
                "platform": top_row["platform"],
                "views": int(top_row["views"]),
                "window": top_row["window"],
            },
            "recommendations": recs,
        }


def build_review_card(summary: dict[str, Any]) -> dict[str, Any]:
    """Build a concise Feishu Card 2.0 daily/weekly attribution review."""
    lines = [f"**已采集样本**：{summary['total_snapshots']} 条"]
    for plat, stats in summary.get("by_platform", {}).items():
        lines.append(f"- `{plat}`：播放/阅读 {stats['views']} · 互动 {stats['engagements']} · 净增粉 {stats['followers_delta']}")
    if summary.get("top_item"):
        top = summary["top_item"]
        lines.append(f"\n**最佳表现**：`{top['platform']}` · `{top['idempotency_key']}`（{top['views']} 次）")
    recs = "\n".join(f"- {r}" for r in summary.get("recommendations", []))
    lines.append(f"\n**下轮自动改进建议**：\n{recs}")

    return {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": {
            "title": {"tag": "plain_text", "content": "运营复盘日报 · 数据归因与下轮建议"},
            "template": "blue",
        },
        "body": {"elements": [{"tag": "markdown", "content": "\n".join(lines)}]},
    }
