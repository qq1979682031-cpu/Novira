"""群聊记录（默认关闭）。

进群之前必须先能把"谁在群里说了什么"记下来，否则她的记忆没有"人"这一维，
一定会把别人的话算到你头上。这里只负责记录，不做任何注入。

开关：plugin 配置 group_record_enabled，默认 False。
"""

from __future__ import annotations

import datetime
import hashlib
import sqlite3
import uuid
from contextlib import closing

from .source_ledger import _digest

DDL = """
CREATE TABLE IF NOT EXISTS source_events(
    source_key TEXT PRIMARY KEY, receive_id TEXT, platform TEXT, owner_id TEXT,
    session_id TEXT, session_kind TEXT, message_id TEXT, occurred_at REAL,
    captured_at TEXT, text TEXT, text_sha256 TEXT, text_len INTEGER,
    status TEXT, missing_fields TEXT, conflict INTEGER NOT NULL DEFAULT 0, created_at TEXT,
    sender_name TEXT);
"""


def _ensure_columns(con) -> None:
    """老库没有 sender_name：补一列，群里才认得出是谁。"""
    cols = {row[1] for row in con.execute("PRAGMA table_info(source_events)")}
    if "sender_name" not in cols:
        con.execute("ALTER TABLE source_events ADD COLUMN sender_name TEXT")


def record(
    store,
    *,
    platform="qq",
    group_id="",
    sender_id="",
    sender_name="",
    message_id="",
    text="",
    occurred_at=None,
):
    """写一条群消息来源。重复的不会写第二遍。"""
    db = str(getattr(store, "db_path", "") or "")
    body = str(text or "")
    if not db or not group_id or not body.strip():
        return False
    ts = float(occurred_at or datetime.datetime.now().timestamp())
    platform = "qq" if platform in {"aiocqhttp", "qq"} else str(platform)
    group_id = "group:" + str(group_id).removeprefix("group:")
    key = (
        _digest(["source", platform, str(sender_id or ""), group_id, str(message_id)])
        if message_id
        else uuid.uuid4().hex
    )
    stamp = datetime.datetime.fromtimestamp(ts).astimezone().isoformat()
    with closing(sqlite3.connect(db, timeout=10)) as con, con:
        con.executescript(DDL)
        _ensure_columns(con)
        con.execute(
            "CREATE INDEX IF NOT EXISTS group_source_room ON source_events(session_kind,session_id,owner_id)"
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS group_source_author ON source_events(session_kind,owner_id)"
        )
        cur = con.execute(
            "INSERT OR IGNORE INTO source_events"
            "(source_key,platform,owner_id,session_id,session_kind,message_id,"
            "occurred_at,captured_at,text,text_sha256,text_len,status,"
            "missing_fields,conflict,created_at,sender_name) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                key,
                platform,
                str(sender_id or ""),
                str(group_id),
                "group",
                str(message_id or ""),
                stamp,
                datetime.datetime.now().astimezone().isoformat(),
                body,
                hashlib.sha256(body.encode("utf-8")).hexdigest(),
                len(body),
                "ok",
                "",
                0,
                datetime.datetime.now().isoformat(timespec="seconds"),
                str(sender_name or "")[:40],
            ),
        )
        return bool(cur.rowcount)
