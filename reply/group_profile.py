"""Extract speaker-specific profiles from group messages using the sender identifier."""

from __future__ import annotations

import datetime
import sqlite3
from contextlib import closing

MIN_MESSAGES = 2
LOOKBACK_DAYS = 30


def _hour_label(hour: int) -> str:
    if 5 <= hour < 11:
        return "早上"
    if 11 <= hour < 14:
        return "中午"
    if 14 <= hour < 18:
        return "下午"
    if 18 <= hour < 23:
        return "晚上"
    return "深夜"


def build(db: str, sender_id: str, now: float, name: str = "") -> dict:
    """按这个号在群里的发言，算出该写进画像的槽位。"""
    sid = str(sender_id or "")
    if not db or not sid:
        return {}
    since = float(now) - LOOKBACK_DAYS * 86400
    try:
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT text, occurred_at FROM source_events "
                "WHERE session_kind='group' AND owner_id=? AND occurred_at>=? "
                "ORDER BY occurred_at DESC LIMIT 200",
                (sid, since),
            ).fetchall()
    except sqlite3.Error:
        return {}
    texts = [str(r["text"] or "").strip() for r in rows]
    texts = [t for t in texts if t]
    if len(texts) < MIN_MESSAGES:
        return {}

    hours = {}
    for row in rows:
        try:
            h = datetime.datetime.fromtimestamp(float(row["occurred_at"])).hour
        except (TypeError, ValueError):
            continue
        hours[h] = hours.get(h, 0) + 1
    # 取占比最多的时段
    buckets = {}
    for h, n in hours.items():
        buckets[_hour_label(h)] = buckets.get(_hour_label(h), 0) + n
    active = max(buckets, key=buckets.get) if buckets else ""

    # 口头禅：短句里反复出现的两到三字片段，出现两次以上才算
    seen = {}
    for t in texts[:120]:
        for size in (2, 3):
            for i in range(0, max(0, len(t) - size + 1)):
                piece = t[i:i + size]
                if not piece.strip() or piece in ("你", "什么", "这个"):
                    continue
                seen[piece] = seen.get(piece, 0) + 1
    words = [w for w, c in sorted(seen.items(), key=lambda kv: -kv[1]) if c >= 3][:3]

    out = {}
    out["在群里的样子"] = "在群里说过 %d 句，多在%s" % (len(texts), active or "不定时")
    if words:
        out["口头禅"] = "常出现的词：" + "、".join(words)
    recent = [t[:24] for t in texts[:3]]
    out["最近说的"] = "；".join(recent)
    if name:
        out["备注"] = "群里叫「%s」" % str(name)[:20]
    return out
