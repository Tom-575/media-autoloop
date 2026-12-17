"""Pluggable publisher adapters (Easel / local CLI) wired to the idempotent PublishLedger."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from .feishu_card import FeishuClient, build_approval_card
from .ledger import PublishLedger, PublishTask, TaskStatus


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


class PublishOrchestrator:
    """Coordinates idempotent ledger, optional Feishu approval gate, and platform adapters."""

    def __init__(
        self,
        ledger: PublishLedger,
        adapters: dict[str, PublisherAdapter],
        feishu: FeishuClient | None = None,
        receive_id: str = "",
        receive_id_type: str = "union_id",
        on_result: Callable[[PublishTask], None] | None = None,
    ) -> None:
        self.ledger = ledger
        self.adapters = adapters
        self.feishu = feishu
        self.receive_id = receive_id
        self.receive_id_type = receive_id_type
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
            if self.feishu and self.receive_id:
                card = build_approval_card(task)
                mid = self.feishu.send_card(
                    self.receive_id,
                    self.receive_id_type,
                    card,
                    uuid=task.idempotency_key[:50],
                )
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
