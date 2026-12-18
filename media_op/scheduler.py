"""Scheduled event polling and DSBOT media_Bot wake-up.

State file: <state_dir>/scheduler_state.json
  {"cursor": int, "last_tick_at": iso, "last_wake": {"key": str, "at": iso}|null,
   "last_upcoming_key": str, "logged_in": [str], "initialized": true}
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

from .dsbot_bridge import DSBotClient, DSBotError, load_config
from .easel_cli import EaselCliError, run_cli
from .feishu_card import load_env

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE_DIR = ROOT / "data"
LOCK_TIMEOUT_SECONDS = 300.0


class SchedulerLockError(RuntimeError):
    pass


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _fingerprint(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]


def _format_event(event: dict[str, Any]) -> str:
    return f"- [{event.get('seq')}] {event.get('type')} {event.get('subject', '')}: {json.dumps(event.get('data', {}), ensure_ascii=False)[:300]}"


def build_wake_prompt(
    events: list[dict[str, Any]],
    upcoming: list[dict[str, Any]],
    lost_logins: list[str],
    *,
    cursor_before: int,
    cursor_after: int,
) -> str:
    lines = [
        "【自媒体定时巡检】",
        f"事件游标：{cursor_before} -> {cursor_after}",
    ]
    if events:
        lines.append("")
        lines.append("新事件：")
        lines.extend(_format_event(event) for event in events)
    if lost_logins:
        lines.append("")
        lines.append("登录失效：" + "、".join(lost_logins) + "，请走飞书闸门提醒用户重新登录，并暂停相关平台发布。")
    if upcoming:
        lines.append("")
        lines.append("临近排期：")
        for item in upcoming:
            title = item.get("title") or item.get("note") or item.get("id") or ""
            lines.append(
                f"- {item.get('date', '')} {item.get('time', '')} [{item.get('platform', '')}] {title} ({item.get('status', '')})"
            )
    lines.append("")
    lines.append(
        "请按 skills/cli-anything-easel/SKILL.md 处理以上事件：需要用户参与的动作走飞书闸门；"
        "真实发布必须经过 media_op.publish_gate 审批与台账；处理后向用户汇报。"
    )
    return "\n".join(lines)


class MediaScheduler:
    def __init__(
        self,
        *,
        state_dir: str | Path = DEFAULT_STATE_DIR,
        env_path: str | Path = ROOT / ".env",
        cli: Callable[[list[str]], Any] | None = None,
        notifier: Callable[[str, str], dict[str, Any]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_now: Callable[[], str] = _iso_now,
        lock_timeout: float = LOCK_TIMEOUT_SECONDS,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.env_path = env_path
        self.cli = cli or (lambda args: run_cli(args, timeout=120.0))
        self.notifier = notifier
        self.clock = clock
        self.wall_now = wall_now
        self.lock_timeout = lock_timeout

    @property
    def state_path(self) -> Path:
        return self.state_dir / "scheduler_state.json"

    @property
    def lock_path(self) -> Path:
        return self.state_dir / "scheduler.lock"

    def _load_state(self) -> dict[str, Any]:
        if not self.state_path.is_file():
            return {}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_state(self, state: dict[str, Any]) -> None:
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def _acquire_lock(self) -> None:
        path = self.lock_path
        now = self.clock()
        if path.exists():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                started = float(payload.get("started_at", 0))
            except (OSError, ValueError):
                started = 0.0
            if now - started <= self.lock_timeout:
                raise SchedulerLockError("scheduler tick already running")
            path.unlink(missing_ok=True)
        path.write_text(json.dumps({"pid": os.getpid(), "started_at": now}), encoding="utf-8")

    def _release_lock(self) -> None:
        self.lock_path.unlink(missing_ok=True)

    def _default_notify(self, prompt: str, key: str) -> dict[str, Any]:
        client = DSBotClient(load_config(self.env_path))
        return client.notify_media_bot(prompt, idempotency_key=key, title="自媒体定时巡检", wait=False)

    def _notify(self, prompt: str, key: str) -> dict[str, Any]:
        notifier = self.notifier or self._default_notify
        return notifier(prompt, key)

    def tick(self, *, dry_run: bool = False) -> dict[str, Any]:
        self._acquire_lock()
        try:
            return self._tick_locked(dry_run=dry_run)
        finally:
            self._release_lock()

    def _tick_locked(self, *, dry_run: bool) -> dict[str, Any]:
        state = self._load_state()
        initialized = bool(state.get("initialized"))
        cursor_before = int(state.get("cursor", 0) or 0)
        result: dict[str, Any] = {
            "ok": False,
            "dry_run": dry_run,
            "initialized": initialized,
            "cursor_before": cursor_before,
            "cursor_after": cursor_before,
            "events_count": 0,
            "upcoming_count": 0,
            "lost_logins": [],
            "wake": {"sent": False, "skipped": False},
            "state_path": str(self.state_path),
        }
        try:
            poll_raw = self.cli(["events", "poll", "--since", str(cursor_before)])
            if not isinstance(poll_raw, dict):
                poll_raw = {}
            cursor_after = int(poll_raw.get("cursor", cursor_before) or cursor_before)
            events = [e for e in (poll_raw.get("events") or []) if isinstance(e, dict)]
            upcoming_raw = self.cli(["schedule", "upcoming", "--days", "1"])
            upcoming = [x for x in (upcoming_raw.get("items") or []) if isinstance(x, dict)] if isinstance(upcoming_raw, dict) else []
            patrol_raw = self.cli(["accounts", "patrol"])
            patrol = patrol_raw if isinstance(patrol_raw, dict) else {}
        except Exception as exc:  # noqa: BLE001
            result["error"] = str(exc)
            return result

        logged_in = sorted(str(x) for x in (patrol.get("logged_in") or []))
        result["events_count"] = len(events)
        result["upcoming_count"] = len(upcoming)
        result["cursor_after"] = cursor_after

        if not initialized:
            new_state = {
                "cursor": cursor_after,
                "last_tick_at": self.wall_now(),
                "last_wake": state.get("last_wake"),
                "last_upcoming_key": "",
                "logged_in": logged_in,
                "initialized": True,
            }
            result["initialized"] = True
            result["events_count"] = 0
            result["wake"] = {"sent": False, "baseline": True}
            if not dry_run:
                self._save_state(new_state)
            result["ok"] = True
            return result

        previous_logged_in = set(str(x) for x in (state.get("logged_in") or []))
        lost_logins = sorted(previous_logged_in - set(logged_in))
        result["lost_logins"] = lost_logins
        upcoming_key = f"upcoming:{_fingerprint(upcoming)}" if upcoming else ""
        upcoming_new = bool(upcoming) and upcoming_key != state.get("last_upcoming_key", "")
        result["upcoming_key"] = upcoming_key

        wake_parts: list[str] = []
        if events:
            first_seq = events[0].get("seq", "")
            last_seq = events[-1].get("seq", "")
            fp = _fingerprint(events)
            wake_parts.append(f"{first_seq}:{fp}" if first_seq == last_seq else f"{first_seq}-{last_seq}:{fp}")
        if lost_logins:
            wake_parts.append("accounts:" + ",".join(lost_logins))
        if upcoming_new:
            wake_parts.append(upcoming_key)

        if not wake_parts:
            state.update({
                "cursor": cursor_after,
                "last_tick_at": self.wall_now(),
                "logged_in": logged_in,
                "last_upcoming_key": upcoming_key,
                "initialized": True,
            })
            result["wake"] = {"sent": False, "skipped": True, "reason": "no actionable events"}
            if not dry_run:
                self._save_state(state)
            result["ok"] = True
            return result

        wake_key = "scheduler:" + "|".join(wake_parts)
        prompt = build_wake_prompt(events, upcoming, lost_logins, cursor_before=cursor_before, cursor_after=cursor_after)
        if wake_key == (state.get("last_wake") or {}).get("key"):
            state.update({
                "cursor": cursor_after,
                "last_tick_at": self.wall_now(),
                "logged_in": logged_in,
                "last_upcoming_key": upcoming_key,
                "initialized": True,
            })
            result["wake"] = {"sent": False, "skipped": True, "key": wake_key, "reason": "duplicate wake key"}
            if not dry_run:
                self._save_state(state)
            result["ok"] = True
            return result

        result["wake"] = {"sent": False, "skipped": False, "key": wake_key, "prompt_preview": prompt[:1000]}
        if dry_run:
            result["ok"] = True
            return result

        try:
            notify_result = self._notify(prompt, wake_key)
        except Exception as exc:  # noqa: BLE001
            result["error"] = f"notify failed: {exc}"
            return result

        now = self.wall_now()
        state.update({
            "cursor": cursor_after,
            "last_tick_at": now,
            "last_wake": {"key": wake_key, "at": now},
            "last_upcoming_key": upcoming_key,
            "logged_in": logged_in,
            "initialized": True,
        })
        self._save_state(state)
        result["wake"].update({"sent": True, "run_id": notify_result.get("runId") if isinstance(notify_result, dict) else None})
        result["ok"] = True
        return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="media_op scheduler tick for events and DSBOT wake-up.")
    parser.add_argument("--env", default=str(ROOT / ".env"))
    parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_tick = sub.add_parser("tick", help="poll events/upcoming/accounts and wake media_Bot if needed")
    p_tick.add_argument("--dry-run", action="store_true")
    p_status = sub.add_parser("status", help="print scheduler state")
    args = parser.parse_args(argv)
    scheduler = MediaScheduler(state_dir=args.state_dir, env_path=args.env)
    if args.cmd == "status":
        print(json.dumps(scheduler._load_state(), ensure_ascii=False, indent=2))
        return 0
    try:
        result = scheduler.tick(dry_run=args.dry_run)
    except SchedulerLockError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
