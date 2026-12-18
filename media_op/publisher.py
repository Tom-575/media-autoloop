"""Pluggable publisher adapters (Easel / local CLI) wired to the idempotent PublishLedger."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Protocol

from .easel_cli import EaselCliError, run_cli
from .feishu_card import build_approval_card
from .ledger import PublishLedger, PublishTask, TaskStatus

DEFAULT_EASEL_SRC = Path(r"E:\project\OPC\ai_media\services\easel\src")


@dataclass(frozen=True)
class PublishRequest:
    idempotency_key: str
    content_id: str
    variant: str
    platform: str
    account_id: str
    title: str
    media_path: str
    description: str = ""
    tags: tuple[str, ...] = ()
    dry_run: bool = False


@dataclass(frozen=True)
class PublishOutcome:
    status: TaskStatus
    remote_id: str = ""
    public_url: str = ""
    error: str = ""


class PublisherAdapter(Protocol):
    platform: str

    def build_command(self, req: PublishRequest) -> list[str]: ...

    def publish(self, req: PublishRequest) -> PublishOutcome: ...


EASEL_PYTHON = r"E:\project\OPC\ai_media\services\easel\.venv\Scripts\python.exe"
EASEL_SCRIPTS = Path(r"E:\project\OPC\ai_media\services\easel\src\skills\shared\scripts")
DEFAULT_PROFILES_ROOT = Path.home() / ".media_operation" / "profiles"


class EaselBilibiliAdapter:
    """Adapter for Bilibili using biliup-compatible cookies.json."""

    platform = "bilibili"

    def __init__(self, profiles_root: Path = DEFAULT_PROFILES_ROOT, python_bin: str = EASEL_PYTHON) -> None:
        self.profiles_root = profiles_root
        self.python_bin = python_bin

    def cookie_path(self, account_id: str) -> Path:
        return self.profiles_root / f"bilibili_{account_id}" / "cookies.json"

    def build_command(self, req: PublishRequest) -> list[str]:
        biliup_exe = str(Path(self.python_bin).parent / "biliup.exe")
        cmd = [
            biliup_exe,
            "-u",
            str(self.cookie_path(req.account_id)),
            "upload",
            req.media_path,
            "--title",
            req.title[:80],
        ]
        if req.description:
            cmd.extend(["--desc", req.description])
        if req.tags:
            cmd.extend(["--tag", ",".join(req.tags[:10])])
        return cmd

    def publish(self, req: PublishRequest) -> PublishOutcome:
        cookie = self.cookie_path(req.account_id)
        if not cookie.exists():
            return PublishOutcome(TaskStatus.MANUAL_REQUIRED, error=f"Missing Bilibili cookie: {cookie}")
        if req.dry_run:
            return PublishOutcome(TaskStatus.DRAFT, remote_id="dry-run-bili", public_url="")
        proc = subprocess.run(self.build_command(req), capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            return PublishOutcome(TaskStatus.FAILED, error=(proc.stderr or proc.stdout).strip()[:500])
        return PublishOutcome(TaskStatus.REVIEWING, remote_id="bili-submitted")


class EaselDouyinAdapter:
    """Adapter for Douyin via Easel's douyin_publish.py."""

    platform = "douyin"

    def __init__(self, python_bin: str = EASEL_PYTHON, scripts_dir: Path = EASEL_SCRIPTS) -> None:
        self.python_bin = python_bin
        self.script = scripts_dir / "douyin_publish.py"

    def build_command(self, req: PublishRequest) -> list[str]:
        cmd = [
            self.python_bin,
            str(self.script),
            "publish-video",
            "--video",
            req.media_path,
            "--title",
            req.title[:30],
        ]
        if req.description:
            cmd.extend(["--desc", req.description])
        return cmd

    def publish(self, req: PublishRequest) -> PublishOutcome:
        if not self.script.exists():
            return PublishOutcome(TaskStatus.FAILED, error=f"Missing script: {self.script}")
        if req.dry_run:
            return PublishOutcome(TaskStatus.DRAFT, remote_id="dry-run-douyin")
        proc = subprocess.run(self.build_command(req), capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            return PublishOutcome(TaskStatus.FAILED, error=(proc.stderr or proc.stdout).strip()[:500])
        return PublishOutcome(TaskStatus.REVIEWING, remote_id="douyin-submitted")


class EaselXAdapter:
    """Adapter for X (Twitter) via Easel's web_publisher.py."""

    platform = "x"

    def __init__(self, python_bin: str = EASEL_PYTHON, scripts_dir: Path = EASEL_SCRIPTS) -> None:
        self.python_bin = python_bin
        self.script = scripts_dir / "web_publisher.py"

    def build_command(self, req: PublishRequest) -> list[str]:
        text = f"{req.title}\n\n{req.description}".strip()
        cmd = [
            self.python_bin,
            str(self.script),
            "publish",
            "--platform",
            "twitter-x",
            "--text",
            text[:280],
        ]
        if req.media_path:
            cmd.extend(["--media", req.media_path])
        return cmd

    def publish(self, req: PublishRequest) -> PublishOutcome:
        if not self.script.exists():
            return PublishOutcome(TaskStatus.FAILED, error=f"Missing script: {self.script}")
        if req.dry_run:
            return PublishOutcome(TaskStatus.DRAFT, remote_id="dry-run-x")
        proc = subprocess.run(self.build_command(req), capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            return PublishOutcome(TaskStatus.FAILED, error=(proc.stderr or proc.stdout).strip()[:500])
        try:
            data = json.loads(proc.stdout.strip().splitlines()[-1])
            return PublishOutcome(
                TaskStatus.PUBLISHED,
                remote_id=str(data.get("id", "")),
                public_url=str(data.get("url", "")),
            )
        except Exception:
            return PublishOutcome(TaskStatus.PUBLISHED, remote_id="x-submitted")


class EaselCliBilibiliAdapter:
    """Bilibili publisher adapter delegating to cli-anything-easel (single publish source of truth)."""

    platform = "bilibili"

    def __init__(
        self,
        *,
        cli: Callable[[list[str]], object] = run_cli,
        outputs_root: str | Path | None = None,
        poll_interval: float = 10.0,
        poll_timeout: float = 900.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        submit_timeout: float = 900.0,
    ) -> None:
        self.cli = cli
        self.outputs_root = Path(outputs_root) if outputs_root else self._default_outputs_root()
        self.poll_interval = poll_interval
        self.poll_timeout = poll_timeout
        self.sleep = sleep
        self.clock = clock
        self.submit_timeout = submit_timeout

    @staticmethod
    def _default_outputs_root() -> Path:
        import os

        env_root = os.environ.get("EASEL_OUTPUTS_DIR", "")
        if env_root:
            return Path(env_root)
        easel_root = os.environ.get("EASEL_ROOT", "")
        if easel_root:
            base = Path(easel_root)
            return base if base.name == "outputs" else (base / "outputs" if (base / "outputs").exists() else base / "src" / "outputs")
        return DEFAULT_EASEL_SRC / "outputs"

    def stage_media(self, media_path: str) -> str:
        """Return an Easel-output-relative path, copying outside media into outputs/_publish_media."""
        raw = str(media_path or "").strip()
        if not raw:
            raise ValueError("media_path is required")
        root = self.outputs_root.resolve()
        path = Path(raw)
        if not path.is_absolute():
            candidate = (root / path).resolve()
            if candidate.is_file():
                return str(candidate.relative_to(root)).replace("\\", "/")
            raise FileNotFoundError(f"Media not found under Easel outputs: {raw}")
        resolved = path.resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"Media not found: {resolved}")
        if resolved == root or root in resolved.parents:
            return str(resolved.relative_to(root)).replace("\\", "/")
        digest = hashlib.sha1(str(resolved).encode("utf-8")).hexdigest()[:10]
        target_rel = Path("_publish_media") / f"{digest}_{resolved.name}"
        target = root / target_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.is_file() or target.stat().st_size != resolved.stat().st_size:
            shutil.copy2(resolved, target)
        return str(target_rel).replace("\\", "/")

    def build_command(self, req: PublishRequest) -> list[str]:
        args = ["publish", "submit", "bilibili", "--title", req.title.strip()[:80]]
        if req.description.strip():
            args += ["--body", req.description.strip()[:2000]]
        if req.media_path:
            args += ["--media", req.media_path]
        if req.tags:
            args += ["--tags", ",".join(req.tags)]
        args += ["--yes"]
        return args

    def preview(self, req: PublishRequest) -> dict:
        preview_req = replace(req, media_path=Path(req.media_path).name if req.media_path else "")
        response = self.cli(["--dry-run", *self.build_command(preview_req)])
        if not isinstance(response, dict):
            response = {}
        preflight = response.get("preflight") if isinstance(response.get("preflight"), dict) else {}
        issues = preflight.get("issues") if isinstance(preflight.get("issues"), list) else []
        return {
            "ok": bool(preflight.get("ok")) and not issues,
            "preflight": preflight,
            "request": response.get("request") or {},
            "issues": [str(item) for item in issues],
            "raw": response,
        }

    @staticmethod
    def _extract_bilibili_ref(*texts: str) -> tuple[str, str]:
        joined = "\n".join(text for text in texts if text)
        url_match = re.search(r"https?://(?:www\.)?bilibili\.com/video/(BV[0-9A-Za-z]+)", joined)
        if url_match:
            bv = url_match.group(1)
            return bv, f"https://www.bilibili.com/video/{bv}"
        bv_match = re.search(r"\b(BV[0-9A-Za-z]{10})\b", joined)
        if bv_match:
            bv = bv_match.group(1)
            return bv, f"https://www.bilibili.com/video/{bv}"
        return "bili-submitted", ""

    def _publish_log_tail(self) -> str:
        try:
            payload = self.cli(["publish", "log"])
        except Exception:  # noqa: BLE001
            return ""
        if isinstance(payload, dict):
            tail = payload.get("tail")
            if isinstance(tail, list):
                return "\n".join(str(line) for line in tail)
            if isinstance(tail, str):
                return tail
        return ""

    def _poll_status(self, platform: str) -> PublishOutcome | None:
        deadline = self.clock() + self.poll_timeout
        last: dict = {}
        while True:
            raw = self.cli(["publish", "status", platform])
            last = raw if isinstance(raw, dict) else {}
            state = str(last.get("state") or "unknown")
            message = str(last.get("message") or "")
            if state == "success":
                log_tail = self._publish_log_tail()
                remote_id, url = self._extract_bilibili_ref(json.dumps(last, ensure_ascii=False), log_tail)
                return PublishOutcome(TaskStatus.PUBLISHED, remote_id=remote_id, public_url=url)
            if state == "error":
                return PublishOutcome(TaskStatus.FAILED, error=message or "publish failed")
            if state == "sms_required":
                return PublishOutcome(TaskStatus.MANUAL_REQUIRED, error=message or "publish requires SMS verification")
            if self.clock() >= deadline:
                return PublishOutcome(TaskStatus.MANUAL_REQUIRED, error=f"publish status timeout: {state} {message}".strip())
            self.sleep(self.poll_interval)

    def publish(self, req: PublishRequest) -> PublishOutcome:
        if req.dry_run:
            preview = self.preview(req)
            return PublishOutcome(TaskStatus.DRAFT, remote_id="dry-run-easel-cli") if preview["ok"] else PublishOutcome(
                TaskStatus.FAILED, error="preflight failed: " + "; ".join(preview["issues"])
            )
        staged = self.stage_media(req.media_path)
        staged_req = replace(req, media_path=staged)
        preflight = self.cli(["publish", "preflight", "bilibili", "--media", staged])
        if not isinstance(preflight, dict):
            preflight = {}
        issues = preflight.get("issues") if isinstance(preflight.get("issues"), list) else []
        if not preflight.get("ok") or issues:
            return PublishOutcome(
                TaskStatus.MANUAL_REQUIRED,
                error="preflight failed: " + ("; ".join(str(x) for x in issues) or "unknown issue"),
            )
        response = self.cli(self.build_command(staged_req))
        if not isinstance(response, dict):
            response = {}
        if response.get("async") or response.get("pending"):
            outcome = self._poll_status("bilibili")
            if outcome is None:
                return PublishOutcome(TaskStatus.MANUAL_REQUIRED, error="publish status unavailable")
            return outcome
        if response.get("ok"):
            log_tail = self._publish_log_tail()
            remote_id, url = self._extract_bilibili_ref(json.dumps(response, ensure_ascii=False), log_tail)
            return PublishOutcome(TaskStatus.PUBLISHED, remote_id=remote_id, public_url=url)
        detail = str(response.get("detail") or response.get("message") or "publish failed")
        return PublishOutcome(TaskStatus.FAILED, error=detail[:500])


class PublishOrchestrator:
    """Coordinates idempotent ledger, optional Feishu approval gate, and platform adapters."""

    def __init__(
        self,
        ledger: PublishLedger,
        adapters: dict[str, PublisherAdapter],
        reporter: Any | None = None,
        on_result: Callable[[PublishTask], None] | None = None,
    ) -> None:
        self.ledger = ledger
        self.adapters = adapters
        self.reporter = reporter
        self.on_result = on_result

    def submit(self, req: PublishRequest, *, require_approval: bool = True) -> PublishTask:
        """Register task; either push Feishu approval card or publish immediately if approved/auto."""
        task = self.ledger.register_task(
            content_id=req.content_id,
            variant=req.variant,
            platform=req.platform,
            account_id=req.account_id,
            title=req.title,
            payload_path=req.media_path,
        )
        if require_approval and task.status == TaskStatus.PENDING:
            if self.reporter is not None:
                card = build_approval_card(task)
                result = self.reporter.report_card(
                    card,
                    idempotency_key=task.idempotency_key[:50],
                    title=f"内容发布批阅 · {task.platform}",
                )
                mid = str((result or {}).get("runId") or "") if isinstance(result, dict) else ""
                return self.ledger.bind_approval_card(task.idempotency_key, mid)
            return task

        return self.execute_claimed(req)

    def execute_claimed(self, req: PublishRequest) -> PublishTask:
        """Atomically claim task and run adapter; duplicate triggers are safely ignored."""
        key = f"{req.content_id}:{req.variant}:{req.platform}:{req.account_id}"
        claim = self.ledger.claim_for_publish(key)
        if not claim.acquired:
            return claim.task

        adapter = self.adapters.get(req.platform)
        if adapter is None:
            updated = self.ledger.complete_publish(
                key,
                TaskStatus.FAILED,
                error=f"No adapter registered for platform: {req.platform}",
            )
            if self.on_result:
                self.on_result(updated)
            return updated

        outcome = adapter.publish(req)
        updated = self.ledger.complete_publish(
            key,
            outcome.status,
            remote_id=outcome.remote_id,
            public_url=outcome.public_url,
            error=outcome.error,
        )
        if self.on_result:
            self.on_result(updated)
        return updated
