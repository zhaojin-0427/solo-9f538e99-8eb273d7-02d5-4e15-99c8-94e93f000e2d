"""SQLite 持久化层（标准库 sqlite3，每请求一个连接）。

数据库路径由环境变量 DATABASE_PATH 决定，默认 ./pantilt.db；
容器内挂载到 /data/pantilt.db 并用卷持久化。
"""
from __future__ import annotations

import os
import sqlite3
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    lower_limit        INTEGER NOT NULL,
    upper_limit        INTEGER NOT NULL,
    handover_heading   INTEGER NOT NULL,
    created_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS records (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id    INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    seq           INTEGER NOT NULL,
    heading       INTEGER NOT NULL,
    delta_min     INTEGER NOT NULL,
    delta_max     INTEGER NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at    TEXT,
    UNIQUE (session_id, seq)
);
"""


def db_path() -> str:
    return os.environ.get("DATABASE_PATH", "pantilt.db")


def connect() -> sqlite3.Connection:
    path = db_path()
    if path != ":memory:":
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)


def create_session(lower_limit: int, upper_limit: int, handover_heading: int) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO sessions (lower_limit, upper_limit, handover_heading) "
            "VALUES (?, ?, ?)",
            (lower_limit, upper_limit, handover_heading),
        )
        return int(cur.lastrowid)


def get_session(session_id: int) -> Optional[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()


def list_sessions() -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT s.*, COUNT(r.id) AS record_count
            FROM sessions s
            LEFT JOIN records r ON r.session_id = s.id
            GROUP BY s.id
            ORDER BY s.id
            """
        ).fetchall()


def list_records(session_id: int) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM records WHERE session_id = ? ORDER BY seq",
            (session_id,),
        ).fetchall()


def get_record(session_id: int, seq: int) -> Optional[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM records WHERE session_id = ? AND seq = ?",
            (session_id, seq),
        ).fetchone()


def insert_record(
    session_id: int, seq: int, heading: int, delta_min: int, delta_max: int
) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO records (session_id, seq, heading, delta_min, delta_max) "
            "VALUES (?, ?, ?, ?, ?)",
            (session_id, seq, heading, delta_min, delta_max),
        )


def update_record(
    session_id: int, seq: int, heading: int, delta_min: int, delta_max: int
) -> bool:
    """更正一笔旧记录，返回是否真的更新到行。"""
    with connect() as conn:
        cur = conn.execute(
            "UPDATE records SET heading = ?, delta_min = ?, delta_max = ?, "
            "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
            "WHERE session_id = ? AND seq = ?",
            (heading, delta_min, delta_max, session_id, seq),
        )
        return cur.rowcount > 0
