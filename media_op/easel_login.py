"""Easel account login orchestration with Feishu QR/SMS gate.

Data shapes:
  status: {"mode": "qr", "state": "unknown|starting|qr_ready|window_login|sms_required|success|expired|error",
           "message": str, "qr": str, "qrTs": int}
  session: {"platform": str, "state": str, "message": str, "qr_path": str, "qr_ready": bool,
            "qr_sent": bool, "sms_prompted": bool, "message_id": str, "locked": bool}
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

from .dsbot_bridge import DSBotReporter
from .easel_cli import EaselCliError, run_cli
from .feishu_card import load_env

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LOCK_DIR = ROOT / "data" / "easel_login"
TERMINAL_STATES = {"success", "expired", "error"}
ACTIVE_STATES = {"starting", "qr_ready", "window_login", "sms_required", "unknown"}
POLL_INTERVAL_SECONDS = 2.0
LOGIN_TIMEOUT_SECONDS = 180.0


class LoginInProgressError(RuntimeError):
    pass


class LoginConfigError(ValueError):
    pass


def normalize_status(platform: str, raw: dict[str, Any]) -> dict[str, Any]:
    qr_path = str(raw.get("qr_path") or "")
    return {
        "platform": platform,
        "state": str(raw.get("state") or "unknown"),
        "message": str(raw.get("message") or ""),
        "qr": str(raw.get("qr") or ""),
        "qr_path": qr_path,
        "qr_ready": bool(raw.get("qr_ready")) or bool(qr_path and Path(qr_path).is_file()),
        "qr_ts": int(raw.get("qrTs") or raw.get("qr_ts") or 0),
    }


def build_text_card(title: str, content: str) -> dict[str, Any]:
    return {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": {"title": {"tag": "plain_text", "content": title}, "template": "blue"},
        "body": {"elements": [{"tag": "markdown", "content": content}]},
    }


class EaselLoginManager:
    def __init__(
        self,
        *,
        cli: Callable[[list[str]], Any] = run_cli,
        reporter: Any | None = None,
        state_dir: str | Path = DEFAULT_LOCK_DIR,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        timeout: float = LOGIN_TIMEOUT_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cli = cli
        self.reporter = reporter
        self.state_dir = Path(state_dir)
        self.poll_interval = poll_interval
        self.timeout = timeout
        self.sleep = sleep
        self.clock = clock
        self.state_dir.mkdir(parents=True, exist_ok=True)

    # -- marker/lock files -------------------------------------------------
    def _lock_path(self, platform: str) -> Path:
        return self.state_dir / f"{platform}.lock"

    def _marker_path(self, platform: str) -> Path:
        return self.state_dir / f"{platform}.json"

    def _load_marker(self, platform: str) -> dict[str, Any]:
        path = self._marker_path(platform)
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_marker(self, platform: str, marker: dict[str, Any]) -> None:
        path = self._marker_path(platform)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def _clear_marker(self, platform: str) -> None:
        path = self._marker_path(platform)
        if path.exists():
            path.unlink()

    def _acquire_lock(self, platform: str) -> None:
        path = self._lock_path(platform)
        now = self.clock()
        if path.exists():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                started = float(payload.get("started_at", 0))
            except (OSError, ValueError):
                started = 0.0
            if now - started <= self.timeout:
                raise LoginInProgressError(f"login already in progress for {platform}")
            path.unlink(missing_ok=True)
        path.write_text(json.dumps({"pid": os.getpid(), "started_at": now}), encoding="utf-8")

    def _release_lock(self, platform: str) -> None:
        self._lock_path(platform).unlink(missing_ok=True)

    def is_locked(self, platform: str) -> bool:
        path = self._lock_path(platform)
        if not path.exists():
            return False
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            started = float(payload.get("started_at", 0))
        except (OSError, ValueError):
            return True
        if self.clock() - started > self.timeout:
            path.unlink(missing_ok=True)
            return False
        return True

    # -- DSbot notifications ----------------------------------------------
    def _report(self, text: str, *, idempotency_key: str, title: str, image_path: str = "") -> str:
        if self.reporter is None:
            raise LoginConfigError("DSbot reporter is required to send login notifications")
        kwargs: dict[str, Any] = {"idempotency_key": idempotency_key, "title": title}
        if image_path:
            kwargs["image_path"] = image_path
        result = self.reporter.report(text, **kwargs)
        run_id = result.get("runId") if isinstance(result, dict) else ""
        return str(run_id or result or "")

    def _notify_qr(self, platform: str, session: dict[str, Any], marker: dict[str, Any]) -> str:
        qr_path = session.get("qr_path") or ""
        if not session.get("qr_ready") or not qr_path or not Path(qr_path).is_file():
            return ""
        qr_key = session.get("qr_ts") or Path(qr_path).stat().st_mtime_ns
        if marker.get("qr_key") == qr_key and marker.get("message_id"):
            return str(marker["message_id"])
        text = (
            f"请把下方二维码作为飞书卡片上报给用户，请用户用 **{platform}** App 扫码登录。\n"
            "登录完成后，media_op 会把登录结果回调给 media_Bot 统一上报。"
        )
        message_id = self._report(
            text,
            idempotency_key=f"easel-login-qr-{platform}-{qr_key}",
            title=f"请扫码登录 · {platform}",
            image_path=qr_path,
        )
        marker.update({"qr_key": qr_key, "message_id": message_id, "qr_sent": True})
        return message_id

    def _notify_sms(self, platform: str, session: dict[str, Any], marker: dict[str, Any]) -> str:
        if marker.get("sms_prompted"):
            return str(marker.get("sms_message_id", ""))
        content = (
            f"平台 **{platform}** 登录需要短信验证码。\n"
            "请向用户索要验证码，收到后回填到 Easel 登录流程。"
        )
        message_id = self._report(
            content,
            idempotency_key=f"easel-login-sms-{platform}-{int(time.time())}",
            title=f"登录验证码 · {platform}",
        )
        marker.update({"sms_prompted": True, "sms_message_id": message_id})
        return message_id

    def _notify_terminal(self, platform: str, session: dict[str, Any], marker: dict[str, Any]) -> None:
        state = session.get("state")
        if state == "success":
            if marker.get("success_notified"):
                return
            self._report(
                f"{platform} 已登录成功，可以继续内容运营。请向用户汇报结果，并引导继续下一个待登录平台。",
                idempotency_key=f"easel-login-success-{platform}-{int(time.time())}",
                title=f"登录成功 · {platform}",
            )
            marker["success_notified"] = True
        elif state in {"expired", "error"}:
            if marker.get("failure_notified"):
                return
            detail = session.get("message") or state
            self._report(
                f"{platform} 登录状态：{detail}。请提醒用户重新发起登录。",
                idempotency_key=f"easel-login-failed-{platform}-{int(time.time())}",
                title=f"登录未完成 · {platform}",
            )
            marker["failure_notified"] = True

    # -- CLI operations ----------------------------------------------------
    def begin(self, platform: str, *, restart: bool = False) -> dict[str, Any]:
        self._acquire_lock(platform)
        try:
            raw = self.cli(["accounts", "login", platform, *(["--restart"] if restart else [])])
            if not isinstance(raw, dict):
                raw = {}
            qr_raw = self.cli(["accounts", "qr", platform])
            session = normalize_status(platform, qr_raw if isinstance(qr_raw, dict) else raw)
            if not session["state"] or session["state"] == "unknown":
                session["state"] = str(raw.get("state") or "unknown")
            session["message"] = session["message"] or str(raw.get("message") or "")
            marker = self._load_marker(platform)
            if session["state"] == "success":
                self._release_lock(platform)
            session["qr_sent"] = False
            session["sms_prompted"] = bool(marker.get("sms_prompted"))
            session["message_id"] = str(marker.get("message_id", ""))
            if session["qr_ready"] and self.reporter is not None:
                try:
                    session["message_id"] = self._notify_qr(platform, session, marker)
                    session["qr_sent"] = True
                except Exception as exc:  # noqa: BLE001
                    session["notify_error"] = str(exc)
            elif session["state"] == "sms_required" and self.reporter is not None:
                try:
                    session["message_id"] = self._notify_sms(platform, session, marker)
                    session["sms_prompted"] = True
                except Exception as exc:  # noqa: BLE001
                    session["notify_error"] = str(exc)
            self._save_marker(platform, marker)
            return session
        except Exception:
            self._release_lock(platform)
            raise

    def status(self, platform: str, *, notify: bool = True) -> dict[str, Any]:
        raw = self.cli(["accounts", "qr", platform])
        session = normalize_status(platform, raw if isinstance(raw, dict) else {})
        marker = self._load_marker(platform)
        session["qr_sent"] = bool(marker.get("qr_sent"))
        session["sms_prompted"] = bool(marker.get("sms_prompted"))
        session["message_id"] = str(marker.get("message_id", ""))
        if notify and self.reporter is not None:
            try:
                if session["qr_ready"] and session["state"] in {"qr_ready", "window_login"}:
                    mid = self._notify_qr(platform, session, marker)
                    session["message_id"] = mid or session["message_id"]
                    session["qr_sent"] = bool(marker.get("qr_sent"))
                elif session["state"] == "sms_required":
                    self._notify_sms(platform, session, marker)
                    session["sms_prompted"] = True
                elif session["state"] in TERMINAL_STATES:
                    self._notify_terminal(platform, session, marker)
            except Exception as exc:  # noqa: BLE001
                session["notify_error"] = str(exc)
        if session["state"] in TERMINAL_STATES:
            self._release_lock(platform)
        self._save_marker(platform, marker)
        return session

    def submit_sms(self, platform: str, code: str) -> dict[str, Any]:
        if not code.strip():
            raise ValueError("SMS code is required")
        result = self.cli(["accounts", "sms", platform, "--code", code.strip()])
        return result if isinstance(result, dict) else {"ok": True}

    def verify(self, platform: str) -> dict[str, Any]:
        raw = self.cli(["accounts", "whoami", platform])
        if not isinstance(raw, dict):
            raw = {}
        return {
            "platform": platform,
            "loggedIn": bool(raw.get("loggedIn")),
            "name": str(raw.get("name") or ""),
            "avatar": str(raw.get("avatar") or ""),
        }

    def wait_for_login(self, platform: str, *, timeout: float | None = None) -> dict[str, Any]:
        deadline = self.clock() + (self.timeout if timeout is None else timeout)
        last: dict[str, Any] = {"platform": platform, "state": "unknown", "message": ""}
        while True:
            last = self.status(platform, notify=True)
            if last["state"] == "success":
                whoami = self.verify(platform)
                if whoami.get("loggedIn"):
                    return {"ok": True, "platform": platform, "state": "success", "whoami": whoami, "session": last}
                last["message"] = last.get("message") or "状态为 success 但 whoami 校验未登录"
                self._release_lock(platform)
                return {"ok": False, "platform": platform, "state": "error", "message": last["message"], "whoami": whoami, "session": last}
            if last["state"] in {"expired", "error"}:
                return {"ok": False, "platform": platform, "state": last["state"], "message": last.get("message", ""), "session": last}
            if self.clock() >= deadline:
                marker = self._load_marker(platform)
                try:
                    self._notify_terminal(platform, {"state": "expired", "message": "登录超时，请重新发起"}, marker)
                except Exception:  # noqa: BLE001
                    pass
                self._save_marker(platform, marker)
                self._release_lock(platform)
                return {"ok": False, "platform": platform, "state": "expired", "message": "login timeout", "session": last}
            self.sleep(self.poll_interval)

    def finish(self, platform: str) -> None:
        """Clear login lock/marker after a user-confirmed cancel or completion."""
        self._release_lock(platform)
        self._clear_marker(platform)

    def _active_platforms(self) -> list[str]:
        platforms = []
        if self.state_dir.is_dir():
            for path in sorted(self.state_dir.glob("*.json")):
                marker = self._load_marker(path.stem)
                if marker.get("success_notified") or marker.get("failure_notified"):
                    continue
                platforms.append(path.stem)
        return platforms

    def watch(self, platforms: list[str] | None = None, *, interval: float = 3.0, stop: Callable[[], bool] | None = None) -> None:
        """Continuously poll active logins and report terminal states to DSbot."""
        explicit = list(platforms) if platforms else None
        while True:
            if stop is not None and stop():
                return
            active = explicit if explicit is not None else self._active_platforms()
            for platform in active:
                marker = self._load_marker(platform)
                if marker.get("success_notified") or marker.get("failure_notified"):
                    continue
                try:
                    self.status(platform, notify=True)
                except Exception:  # noqa: BLE001
                    continue
            self.sleep(interval)


def _build_manager(args: argparse.Namespace, env: dict[str, str]) -> EaselLoginManager:
    reporter = None
    if not args.no_feishu:
        try:
            reporter = DSBotReporter(env_path=args.env)
        except Exception:  # noqa: BLE001
            reporter = None
    return EaselLoginManager(
        reporter=reporter,
        state_dir=Path(args.state_dir) if args.state_dir else DEFAULT_LOCK_DIR,
        timeout=args.timeout,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Easel account login with Feishu QR/SMS gate.")
    parser.add_argument("--env", default=str(ROOT / ".env"))
    parser.add_argument("--state-dir", default="")
    parser.add_argument("--timeout", type=float, default=LOGIN_TIMEOUT_SECONDS)
    parser.add_argument("--no-feishu", action="store_true", help="Do not send QR/SMS messages to Feishu.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_login = sub.add_parser("login", help="start login and wait until success/expired")
    p_login.add_argument("platform")
    p_login.add_argument("--restart", action="store_true")
    p_start = sub.add_parser("start", help="start login and send QR if ready")
    p_start.add_argument("platform")
    p_start.add_argument("--restart", action="store_true")
    p_wait = sub.add_parser("wait", help="poll login state until success/expired")
    p_wait.add_argument("platform")
    p_status = sub.add_parser("status", help="read login state and notify if needed")
    p_status.add_argument("platform")
    p_sms = sub.add_parser("sms", help="submit SMS verification code")
    p_sms.add_argument("platform")
    p_sms.add_argument("--code", required=True)
    p_verify = sub.add_parser("verify", help="verify logged-in account via whoami")
    p_verify.add_argument("platform")
    p_finish = sub.add_parser("finish", help="release lock and clear login markers")
    p_finish.add_argument("platform")
    p_watch = sub.add_parser("watch", help="continuously poll active logins and report to DSbot")
    p_watch.add_argument("platforms", nargs="*")
    p_watch.add_argument("--interval", type=float, default=3.0)
    args = parser.parse_args(argv)
    env = load_env(args.env)
    manager = _build_manager(args, env)
    try:
        if args.cmd == "login":
            manager.begin(args.platform, restart=args.restart)
            result = manager.wait_for_login(args.platform, timeout=args.timeout)
        elif args.cmd == "start":
            result = manager.begin(args.platform, restart=args.restart)
        elif args.cmd == "wait":
            result = manager.wait_for_login(args.platform, timeout=args.timeout)
        elif args.cmd == "status":
            result = manager.status(args.platform, notify=True)
        elif args.cmd == "sms":
            result = manager.submit_sms(args.platform, args.code)
        elif args.cmd == "verify":
            result = manager.verify(args.platform)
        elif args.cmd == "watch":
            manager.watch(args.platforms or None, interval=args.interval)
            result = {"ok": True, "stopped": True}
        else:
            manager.finish(args.platform)
            result = {"ok": True, "platform": args.platform, "finished": True}
    except (LoginInProgressError, LoginConfigError, EaselCliError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if (args.cmd not in {"login", "wait"} or result.get("ok")) else 2


if __name__ == "__main__":
    raise SystemExit(main())
