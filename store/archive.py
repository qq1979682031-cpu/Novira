# -*- coding: utf-8 -*-
"""Preserve original dialogue and read session-scoped context for live replies."""

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path


TABLE = "chat_archive"


def conversation_context(
    store, session_id, *, before, terms=(), max_chars=2000, exclude=()
):
    """Retrieve bounded original passages without replacing recent dialogue.

    Args:
        store: Current installation's store.
        session_id: Verified private session.
        before: Turn start, excluding concurrent future messages.
        terms: Explicit current-message or tool search terms.
        max_chars: Caller budget, additionally capped at 1200 characters.
        exclude: Already supplied recent messages.

    Returns:
        At most three supplementary passages and their bounded prompt text.
    """
    if not str(session_id or "").strip():
        raise ValueError("private_session_required")
    tokens = list(
        dict.fromkeys(str(t).strip() for t in terms if len(str(t).strip()) >= 2)
    )[:8]
    result = {"passages": [], "prompt": ""}
    if not tokens:
        return result
    budget = max(0, min(int(max_chars), 1200))
    seen = {
        (str(t.get("role")), str(t.get("text") or ""), float(t.get("at") or 0))
        for t in exclude
    }
    with closing(
        sqlite3.connect(
            Path(store.db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5
        )
    ) as con:
        con.row_factory = sqlite3.Row
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE name='chat_archive'"
        ).fetchone():
            return result
        score = " + ".join(
            "CASE WHEN instr(text,?)>0 THEN 1 ELSE 0 END" for _ in tokens
        )
        rows = con.execute(
            "SELECT id,role,text,at,("
            + score
            + ") AS relevance FROM chat_archive WHERE session_id=? AND session_kind IN ('private','') AND role IN ('user','assistant') AND at<=? AND ("
            + " OR ".join("instr(text,?)>0" for _ in tokens)
            + ") ORDER BY relevance DESC,at DESC LIMIT 30",
            (*tokens, str(session_id), float(before), *tokens),
        ).fetchall()
    passages = []
    size = 0
    for row in rows:
        if (row["role"], row["text"], float(row["at"])) in seen:
            continue
        prefix = (
            ("对方" if row["role"] == "user" else "角色")
            + " "
            + time.strftime("%Y-%m-%d %H:%M", time.localtime(row["at"]))
            + "："
        )
        remaining = budget - size - len(prefix) - 1
        if remaining <= 0:
            break
        body = str(row["text"] or "")
        if not body:
            continue
        text = body if len(body) <= remaining else body[: max(0, remaining - 1)] + "…"
        line = prefix + text
        passages.append(
            {
                "id": row["id"],
                "role": row["role"],
                "text": text,
                "at": row["at"],
                "truncated": text != body,
                "line": line,
            }
        )
        size += len(line) + 1
        if len(passages) == 3:
            break
    passages.sort(key=lambda r: (r["at"], r["id"]))
    result["passages"] = passages
    result["prompt"] = "\n".join(r["line"] for r in passages)
    return result


def ensure(con) -> None:
    con.execute(
        "CREATE TABLE IF NOT EXISTS " + TABLE + " ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "session_id TEXT,"
        "session_kind TEXT,"
        "role TEXT,"
        "text TEXT,"
        "at REAL,"
        "occurred_at TEXT,"
        "message_id TEXT,"
        "platform TEXT,"
        "meta TEXT,"
        "created_at TEXT"
        ")"
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_chat_archive_at ON " + TABLE + "(at)")
    con.execute(
        "CREATE INDEX IF NOT EXISTS idx_chat_archive_sess ON "
        + TABLE
        + "(session_id, at)"
    )


def record(store, session_id, role, text, at, *, kind="", meta=None) -> bool:
    """写一条。失败只返回 False，绝不抛——聊天不能因为归档挂掉。"""
    if not hasattr(store, "_conn"):
        return False
    body = str(text or "")
    if not body:
        return False
    m = meta if isinstance(meta, dict) else {}
    mid = str(m.get("message_id") or m.get("user_msg_id") or "")
    try:
        con = store._conn()
        try:
            ensure(con)
            if mid:
                duplicate = con.execute(
                    "SELECT 1 FROM " + TABLE + " WHERE session_id=? AND role=? AND message_id=? LIMIT 1",
                    (str(session_id or ""), str(role or ""), mid),
                ).fetchone()
                if duplicate:
                    return False
            con.execute(
                "INSERT INTO " + TABLE + "("
                "session_id,session_kind,role,text,at,occurred_at,"
                "message_id,platform,meta,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    str(session_id or ""),
                    str(kind or ""),
                    str(role or ""),
                    body,
                    float(at or time.time()),
                    str(m.get("occurred_at") or ""),
                    str(m.get("message_id") or m.get("user_msg_id") or ""),
                    str(m.get("platform") or ""),
                    # meta 里可能带着不可序列化的对象（比如 history 实例），
                    # 以前这一抛就被下面 except 吞掉，他那条永远存不进归档
                    json.dumps(m, ensure_ascii=False, default=str)[:2000] if m else "",
                    time.strftime("%Y-%m-%dT%H:%M:%S"),
                ),
            )
            con.commit()
            return True
        finally:
            con.close()
    except Exception:
        return False


def recent(store, session_id="", limit=50) -> list:
    """翻最近的记录。只有人主动查的时候才用。"""
    if not hasattr(store, "_conn"):
        return []
    try:
        con = store._conn()
        con.row_factory = sqlite3.Row
        try:
            ensure(con)
            if session_id:
                rows = con.execute(
                    "SELECT * FROM " + TABLE + " WHERE session_id=? "
                    "ORDER BY id DESC LIMIT ?",
                    (str(session_id), int(limit)),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM " + TABLE + " ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            con.close()
    except Exception:
        return []
