"""One short SQLite transaction per operation. Never keep a lock across inference."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

Row = dict[str, Any]
Conn = sqlite3.Connection


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def uid(prefix: str) -> str:
    return prefix + "_" + uuid.uuid4().hex[:20]


def encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def rows(cursor: sqlite3.Cursor, values: tuple[Any, ...]) -> Row:
    return {col[0]: value for col, value in zip(cursor.description, values, strict=True)}


class DomainError(ValueError):
    def __init__(self, message: str, code: int = 400):
        self.code = code
        super().__init__(message)


def require(ok: Any, message: str, code: int = 400) -> None:
    if not ok:
        raise DomainError(message, code)


def one(c: Conn, sql: str, args: tuple = (), message: str = "记录不存在或不属于此项目") -> Row:
    row = c.execute(sql, args).fetchone()
    if row is None:
        raise DomainError(message, 404)
    return row


def get(c: Conn, table: str, project: str, key: str) -> Row:
    # table is never supplied by an API client.
    assert table in {"agents", "sessions", "items", "runs", "tasks", "approvals", "knowledge", "imports"}
    return one(c, f"SELECT * FROM {table} WHERE project_id=? AND id=?", (project, key))


def insert(c: Conn, table: str, values: Row) -> None:
    # Only callers' fixed column lists are allowed. No identifiers from request bodies.
    names = ",".join(values)
    slots = ",".join("?" for _ in values)
    c.execute(f"INSERT INTO {table}({names}) VALUES({slots})", tuple(values.values()))


def event(
    c: Conn, project: str, kind: str, data: Row, session: str | None = None, run: str | None = None
) -> int:
    at = now()
    cursor = c.execute(
        "INSERT INTO events(project_id,session_id,run_id,kind,data,created_at) VALUES (?,?,?,?,?,?)",
        (project, session, run, kind, encode(data), at),
    )
    if kind not in ("delta", "status", "usage"):
        c.execute("UPDATE projects SET updated_at=? WHERE id=?", (at, project))
    return cursor.lastrowid or 0


class Database:
    def __init__(self, directory: Path):
        self.home = directory.expanduser().resolve()
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.file = self.home / "astra.sqlite3"
        conn = self.connect()
        try:
            version = conn.execute("PRAGMA user_version").fetchone()["user_version"]
            require(version <= 1, "数据库版本高于当前程序，请更新 Astra")
            conn.execute("PRAGMA journal_mode=WAL")
            script = Path(__file__).with_name("schema.sql").read_text("utf-8")
            conn.executescript("BEGIN IMMEDIATE;\n" + script + "\nCOMMIT;")
            self.file.chmod(0o600)
        finally:
            conn.close()

    def connect(self) -> Conn:
        conn = sqlite3.connect(self.file, timeout=15, isolation_level=None)
        conn.row_factory = rows
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=FULL")
        return conn

    @contextmanager
    def tx(self, *, write: bool = False):
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
