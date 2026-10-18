"""SQLite storage for per-target state and content snapshots."""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS target_state (
    name TEXT PRIMARY KEY,
    last_check TEXT,
    last_success TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    failure_notified INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target TEXT NOT NULL,
    taken_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    content TEXT NOT NULL,
    url TEXT
);
CREATE INDEX IF NOT EXISTS snapshots_target ON snapshots (target, id);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ts(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds") if dt else None


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass
class TargetState:
    name: str
    last_check: datetime | None = None
    last_success: datetime | None = None
    consecutive_failures: int = 0
    failure_notified: bool = False
    last_error: str | None = None


@dataclass
class Snapshot:
    id: int
    target: str
    taken_at: datetime
    content_hash: str
    content: str
    url: str | None


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def get_state(self, name: str) -> TargetState:
        row = self.conn.execute("SELECT * FROM target_state WHERE name = ?", (name,)).fetchone()
        if row is None:
            return TargetState(name=name)
        return TargetState(
            name=name,
            last_check=_dt(row["last_check"]),
            last_success=_dt(row["last_success"]),
            consecutive_failures=row["consecutive_failures"],
            failure_notified=bool(row["failure_notified"]),
            last_error=row["last_error"],
        )

    def save_state(self, s: TargetState) -> None:
        with self.conn:
            self.conn.execute(
                """INSERT INTO target_state (name, last_check, last_success, consecutive_failures,
                                             failure_notified, last_error)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT (name) DO UPDATE SET
                     last_check = excluded.last_check,
                     last_success = excluded.last_success,
                     consecutive_failures = excluded.consecutive_failures,
                     failure_notified = excluded.failure_notified,
                     last_error = excluded.last_error""",
                (s.name, _ts(s.last_check), _ts(s.last_success), s.consecutive_failures,
                 int(s.failure_notified), s.last_error),
            )

    def add_snapshot(self, target: str, content: str, url: str | None, taken_at: datetime | None = None) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO snapshots (target, taken_at, content_hash, content, url) VALUES (?, ?, ?, ?, ?)",
                (target, _ts(taken_at or utcnow()), content_hash(content), content, url),
            )
        return cur.lastrowid

    def _snap(self, row: sqlite3.Row | None) -> Snapshot | None:
        if row is None:
            return None
        return Snapshot(
            id=row["id"], target=row["target"], taken_at=_dt(row["taken_at"]),
            content_hash=row["content_hash"], content=row["content"], url=row["url"],
        )

    def latest_snapshot(self, target: str) -> Snapshot | None:
        row = self.conn.execute(
            "SELECT * FROM snapshots WHERE target = ? ORDER BY id DESC LIMIT 1", (target,)
        ).fetchone()
        return self._snap(row)

    def get_snapshot(self, target: str, snapshot_id: int) -> Snapshot | None:
        row = self.conn.execute(
            "SELECT * FROM snapshots WHERE target = ? AND id = ?", (target, snapshot_id)
        ).fetchone()
        return self._snap(row)

    def previous_snapshot(self, target: str, snapshot_id: int) -> Snapshot | None:
        row = self.conn.execute(
            "SELECT * FROM snapshots WHERE target = ? AND id < ? ORDER BY id DESC LIMIT 1",
            (target, snapshot_id),
        ).fetchone()
        return self._snap(row)

    def list_snapshots(self, target: str, limit: int = 20) -> list[Snapshot]:
        rows = self.conn.execute(
            "SELECT * FROM snapshots WHERE target = ? ORDER BY id DESC LIMIT ?", (target, limit)
        ).fetchall()
        return [self._snap(r) for r in rows]

    def count_snapshots(self, target: str) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM snapshots WHERE target = ?", (target,)).fetchone()[0]
