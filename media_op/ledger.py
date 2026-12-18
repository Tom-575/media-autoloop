"""SQLite-backed idempotent publish ledger and task state machine."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path


class TaskStatus(str, Enum):
    """Lifecycle states for a single (content, variant, platform, account) target."""

    PENDING = "pending"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    DRAFTED = "drafted"
    UPLOADING = "uploading"
    DRAFT = "draft"
    REVIEWING = "reviewing"
    PUBLISHED = "published"
    FAILED = "failed"
    MANUAL_REQUIRED = "manual_required"


CLAIMABLE_STATUSES = frozenset({TaskStatus.PENDING, TaskStatus.APPROVED, TaskStatus.FAILED})
NON_REPEATABLE_STATUSES = frozenset(
    {
        TaskStatus.AWAITING_APPROVAL,
        TaskStatus.UPLOADING,
        TaskStatus.DRAFT,
        TaskStatus.REVIEWING,
        TaskStatus.PUBLISHED,
        TaskStatus.REJECTED,
        TaskStatus.DRAFTED,
    }
)

ALLOWED_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.PENDING: frozenset({TaskStatus.AWAITING_APPROVAL, TaskStatus.UPLOADING, TaskStatus.FAILED}),
    TaskStatus.AWAITING_APPROVAL: frozenset({TaskStatus.APPROVED, TaskStatus.REJECTED, TaskStatus.DRAFTED, TaskStatus.FAILED}),
    TaskStatus.APPROVED: frozenset({TaskStatus.UPLOADING, TaskStatus.FAILED}),
    TaskStatus.REJECTED: frozenset(),
    TaskStatus.DRAFTED: frozenset(),
    TaskStatus.UPLOADING: frozenset(
        {TaskStatus.DRAFT, TaskStatus.REVIEWING, TaskStatus.PUBLISHED, TaskStatus.FAILED, TaskStatus.MANUAL_REQUIRED}
    ),
    TaskStatus.DRAFT: frozenset({TaskStatus.REVIEWING, TaskStatus.PUBLISHED, TaskStatus.MANUAL_REQUIRED}),
    TaskStatus.REVIEWING: frozenset({TaskStatus.PUBLISHED, TaskStatus.FAILED, TaskStatus.MANUAL_REQUIRED}),
    TaskStatus.PUBLISHED: frozenset(),
    TaskStatus.FAILED: frozenset({TaskStatus.UPLOADING, TaskStatus.AWAITING_APPROVAL, TaskStatus.MANUAL_REQUIRED}),
    TaskStatus.MANUAL_REQUIRED: frozenset({TaskStatus.PUBLISHED, TaskStatus.FAILED, TaskStatus.UPLOADING}),
}


def make_idempotency_key(content_id: str, variant: str, platform: str, account_id: str) -> str:
    """Build canonical idempotency key from the 4-tuple."""
    parts = [p.strip() for p in (content_id, variant, platform, account_id)]
    if any(not p for p in parts):
        raise ValueError("content_id, variant, platform, and account_id must be non-empty")
    return ":".join(parts)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class PublishTask:
    idempotency_key: str
    content_id: str
    variant: str
    platform: str
    account_id: str
    status: TaskStatus
    title: str
    payload_path: str
    approval_message_id: str
    approved_by: str
    decision_comment: str
    remote_id: str
    public_url: str
    error: str
    attempt_count: int
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class ClaimResult:
    acquired: bool
    task: PublishTask
    reason: str


class PublishLedger:
    """Deterministic SQLite ledger preventing duplicate publishes across retries."""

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
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS publish_tasks (
                    idempotency_key TEXT PRIMARY KEY,
                    content_id TEXT NOT NULL,
                    variant TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    payload_path TEXT NOT NULL DEFAULT '',
                    approval_message_id TEXT NOT NULL DEFAULT '',
                    approved_by TEXT NOT NULL DEFAULT '',
                    decision_comment TEXT NOT NULL DEFAULT '',
                    remote_id TEXT NOT NULL DEFAULT '',
                    public_url TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(content_id, variant, platform, account_id)
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS task_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    idempotency_key TEXT NOT NULL,
                    from_status TEXT NOT NULL,
                    to_status TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> PublishTask:
        return PublishTask(
            idempotency_key=row["idempotency_key"],
            content_id=row["content_id"],
            variant=row["variant"],
            platform=row["platform"],
            account_id=row["account_id"],
            status=TaskStatus(row["status"]),
            title=row["title"],
            payload_path=row["payload_path"],
            approval_message_id=row["approval_message_id"],
            approved_by=row["approved_by"],
            decision_comment=row["decision_comment"],
            remote_id=row["remote_id"],
            public_url=row["public_url"],
            error=row["error"],
            attempt_count=int(row["attempt_count"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _get_row(self, conn: sqlite3.Connection, key: str) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM publish_tasks WHERE idempotency_key = ?", (key,)).fetchone()

    def get_task(self, idempotency_key: str) -> PublishTask | None:
        with self._connect() as conn:
            row = self._get_row(conn, idempotency_key)
            return self._row_to_task(row) if row else None

    def find_by_approval_message(self, message_id: str) -> PublishTask | None:
        """Resolve a task from its bound Feishu approval message (form submit drops button value)."""
        message_id = str(message_id or "").strip()
        if not message_id:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM publish_tasks WHERE approval_message_id = ? LIMIT 1", (message_id,)
            ).fetchone()
            return self._row_to_task(row) if row else None

    def register_task(
        self,
        content_id: str,
        variant: str,
        platform: str,
        account_id: str,
        title: str = "",
        payload_path: str = "",
    ) -> PublishTask:
        """Idempotently register a target task; never overwrites an existing task's state."""
        key = make_idempotency_key(content_id, variant, platform, account_id)
        now = _utc_now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                existing = self._get_row(conn, key)
                if existing:
                    conn.execute("COMMIT;")
                    return self._row_to_task(existing)

                conn.execute(
                    """
                    INSERT INTO publish_tasks (
                        idempotency_key, content_id, variant, platform, account_id,
                        status, title, payload_path, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (key, content_id, variant, platform, account_id, TaskStatus.PENDING.value, title, payload_path, now, now),
                )
                conn.execute(
                    "INSERT INTO task_events (idempotency_key, from_status, to_status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                    (key, "", TaskStatus.PENDING.value, "registered", now),
                )
                row = self._get_row(conn, key)
                conn.execute("COMMIT;")
                assert row is not None
                return self._row_to_task(row)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def bind_approval_card(self, idempotency_key: str, message_id: str) -> PublishTask:
        """Move a pending/failed task to awaiting_approval and bind its Feishu message_id."""
        if not message_id.strip():
            raise ValueError("message_id must be non-empty")
        now = _utc_now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = self._get_row(conn, idempotency_key)
                if not row:
                    raise KeyError(f"Unknown task: {idempotency_key}")
                current = TaskStatus(row["status"])
                if current == TaskStatus.AWAITING_APPROVAL and row["approval_message_id"] == message_id:
                    conn.execute("COMMIT;")
                    return self._row_to_task(row)
                if TaskStatus.AWAITING_APPROVAL not in ALLOWED_TRANSITIONS[current]:
                    raise ValueError(f"Cannot request approval from state {current.value}")

                conn.execute(
                    "UPDATE publish_tasks SET status = ?, approval_message_id = ?, updated_at = ? WHERE idempotency_key = ?",
                    (TaskStatus.AWAITING_APPROVAL.value, message_id, now, idempotency_key),
                )
                conn.execute(
                    "INSERT INTO task_events (idempotency_key, from_status, to_status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                    (idempotency_key, current.value, TaskStatus.AWAITING_APPROVAL.value, f"card:{message_id}", now),
                )
                updated = self._get_row(conn, idempotency_key)
                conn.execute("COMMIT;")
                assert updated is not None
                return self._row_to_task(updated)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def record_decision(
        self,
        idempotency_key: str,
        message_id: str,
        operator_id: str,
        approved: bool,
        comment: str = "",
        *,
        draft_only: bool = False,
    ) -> PublishTask:
        """Record human decision from Feishu card, verifying message_id matches."""
        target_status = (
            TaskStatus.DRAFTED if draft_only else (TaskStatus.APPROVED if approved else TaskStatus.REJECTED)
        )
        now = _utc_now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = self._get_row(conn, idempotency_key)
                if not row:
                    raise KeyError(f"Unknown task: {idempotency_key}")
                bound_message_id = str(row["approval_message_id"] or "")
                if bound_message_id.startswith("om_") and bound_message_id != message_id:
                    raise ValueError("message_id mismatch for approval decision")
                current = TaskStatus(row["status"])
                if current == target_status:
                    conn.execute("COMMIT;")
                    return self._row_to_task(row)
                if target_status not in ALLOWED_TRANSITIONS[current]:
                    raise ValueError(f"Cannot record decision from state {current.value}")

                conn.execute(
                    """
                    UPDATE publish_tasks
                    SET status = ?, approved_by = ?, decision_comment = ?, updated_at = ?
                    WHERE idempotency_key = ?
                    """,
                    (target_status.value, operator_id, comment, now, idempotency_key),
                )
                conn.execute(
                    "INSERT INTO task_events (idempotency_key, from_status, to_status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                    (idempotency_key, current.value, target_status.value, f"operator:{operator_id}", now),
                )
                updated = self._get_row(conn, idempotency_key)
                conn.execute("COMMIT;")
                assert updated is not None
                return self._row_to_task(updated)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def claim_for_publish(self, idempotency_key: str) -> ClaimResult:
        """Atomically claim a task for publishing; blocks duplicate triggers."""
        now = _utc_now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = self._get_row(conn, idempotency_key)
                if not row:
                    raise KeyError(f"Unknown task: {idempotency_key}")
                task = self._row_to_task(row)
                if task.status not in CLAIMABLE_STATUSES:
                    conn.execute("COMMIT;")
                    return ClaimResult(
                        acquired=False,
                        task=task,
                        reason=f"blocked: current status is {task.status.value}",
                    )

                conn.execute(
                    """
                    UPDATE publish_tasks
                    SET status = ?, attempt_count = attempt_count + 1, error = '', updated_at = ?
                    WHERE idempotency_key = ?
                    """,
                    (TaskStatus.UPLOADING.value, now, idempotency_key),
                )
                conn.execute(
                    "INSERT INTO task_events (idempotency_key, from_status, to_status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                    (idempotency_key, task.status.value, TaskStatus.UPLOADING.value, f"attempt:{task.attempt_count + 1}", now),
                )
                updated = self._get_row(conn, idempotency_key)
                conn.execute("COMMIT;")
                assert updated is not None
                return ClaimResult(acquired=True, task=self._row_to_task(updated), reason="claimed")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def complete_publish(
        self,
        idempotency_key: str,
        status: TaskStatus,
        remote_id: str = "",
        public_url: str = "",
        error: str = "",
    ) -> PublishTask:
        """Transition an active publish task to its outcome status."""
        now = _utc_now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = self._get_row(conn, idempotency_key)
                if not row:
                    raise KeyError(f"Unknown task: {idempotency_key}")
                current = TaskStatus(row["status"])
                if status not in ALLOWED_TRANSITIONS[current]:
                    raise ValueError(f"Invalid transition: {current.value} -> {status.value}")

                conn.execute(
                    """
                    UPDATE publish_tasks
                    SET status = ?, remote_id = ?, public_url = ?, error = ?, updated_at = ?
                    WHERE idempotency_key = ?
                    """,
                    (status.value, remote_id, public_url, error, now, idempotency_key),
                )
                conn.execute(
                    "INSERT INTO task_events (idempotency_key, from_status, to_status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                    (idempotency_key, current.value, status.value, public_url or error or remote_id, now),
                )
                updated = self._get_row(conn, idempotency_key)
                conn.execute("COMMIT;")
                assert updated is not None
                return self._row_to_task(updated)
            except Exception:
                conn.execute("ROLLBACK;")
                raise
