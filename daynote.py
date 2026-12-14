"""昨天的摘要：让她每天都有一个"昨天"。

素材是已有记忆按日期取，不调模型、不花钱。
"""

from __future__ import annotations

import datetime
import re
import sqlite3
from contextlib import closing


def _short(text, limit=48):
    value = re.sub(r"\s+", "", str(text or ""))
    value = re.sub(r"^20\d{2}-\d{2}-\d{2}[，,]?", "", value)
    return value[:limit]


def unit_for(store, now_ts):
    db = str(getattr(store, "db_path", "") or "")
    if not db:
        return None
    today = datetime.datetime.fromtimestamp(now_ts)
    yesterday = (today - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    with closing(sqlite3.connect(db, timeout=10)) as con:
        con.row_factory = sqlite3.Row
        diary = None
        try:
            diary = con.execute(
                "SELECT text FROM diary WHERE date=? ORDER BY id DESC LIMIT 1",
                (yesterday,),
            ).fetchone()
        except sqlite3.Error:
            diary = None
        try:
            rows = con.execute(
                "SELECT id,text FROM memories WHERE status='active' "
                "AND substr(created_at,1,10)=? ORDER BY importance DESC, id DESC LIMIT 1",
                (yesterday,),
            ).fetchall()
        except sqlite3.Error:
            rows = []
    if not rows and not diary:
        return None
    lines = []
    if diary:
        # 她自己昨天写的日记，比事实摘要更像"她的昨天"。
        first = [s for s in re.split(r"[。！？\n]", str(diary["text"] or "")) if s.strip()]
        if first:
            lines.append("· 我昨天写的：" + _short(first[0], 44))
    lines.extend("· " + _short(r["text"]) for r in rows)
    return {
        "kind": "daynote",
        "id": yesterday,
        "text": "【昨天 %s】\n%s" % (yesterday[5:], "\n".join(lines)),
    }
