"""Select local background activities without requesting a model response."""

from __future__ import annotations

import datetime
import random
import re
import sqlite3
from contextlib import closing

SOURCE = "free_time"
MIN_AGE_DAYS = 20
AGE_LADDER = (20, 10, 5)


if __package__:
    from . import life_events as life
else:
    import life_events as life


def _short(text, limit=90):
    value = re.sub(r"\s+", "", str(text or ""))
    return value[:limit]


def already_today(db, today):
    """今天已经做过一次了没有。看活动表，不看日记。"""
    with closing(sqlite3.connect(db, timeout=10)) as con:
        try:
            return bool(
                con.execute(
                    "SELECT 1 FROM free_activity WHERE day=? AND scene_persona=? AND scene_owner=? LIMIT 1",
                    (today, *life.scope()),
                ).fetchone()
            )
        except sqlite3.Error:
            return False


# 这些是系统存档的痕迹，不是"回忆"。翻到它们写进日记，读着像日志。
META_MARKERS = (
    "旧摘要存档",
    "摘要存档",
    "原回合未核实",
    "不代表当前",
    "来源#",
    "[来源",
    "提示词",
    "系统指令",
)


def _is_usable(text) -> bool:
    value = str(text or "")
    if len(value.strip()) < 12:
        return False
    return not any(mark in value for mark in META_MARKERS)


def pick_old_memory(db, today):
    """按 20 / 10 / 5 天逐级放宽：库还很新的时候也不至于什么都没得翻。"""
    base = datetime.date.fromisoformat(today)
    with closing(sqlite3.connect(db, timeout=10)) as con:
        con.row_factory = sqlite3.Row
        for days in AGE_LADDER:
            cutoff = (base - datetime.timedelta(days=days)).isoformat()
            try:
                rows = con.execute(
                    "SELECT id,text,created_at FROM memories "
                    "WHERE status='active' AND category != '底线' "
                    "AND substr(created_at,1,10) <= ? "
                    "ORDER BY RANDOM() LIMIT 8",
                    (cutoff,),
                ).fetchall()
            except sqlite3.Error:
                return None
            for row in rows:
                if _is_usable(row["text"]):
                    return row
    return None


def compose(row):
    day = str(row["created_at"] or "")[:10]
    return (
        "今天翻到一条旧账（%s）：「%s」。\n"
        "我不太记得当时是什么情形了，就把它又看了一遍，先放着。"
        % (day, _short(row["text"]))
    )


def pick_old_diary(db, today, min_days=5):
    """翻一条自己以前写的日记（真实存在的东西）。"""
    base = datetime.date.fromisoformat(today)
    cutoff = (base - datetime.timedelta(days=min_days)).isoformat()
    with closing(sqlite3.connect(db, timeout=10)) as con:
        con.row_factory = sqlite3.Row
        try:
            rows = con.execute(
                "SELECT date,text FROM diary WHERE date <= ? AND source != ? "
                "ORDER BY RANDOM() LIMIT 1",
                (cutoff, SOURCE),
            ).fetchall()
        except sqlite3.Error:
            return None
    return rows[0] if rows else None


def pick_today_memory(db, today):
    """今天记住的一件事（真实发生过的）。"""
    with closing(sqlite3.connect(db, timeout=10)) as con:
        con.row_factory = sqlite3.Row
        try:
            rows = con.execute(
                "SELECT id,text FROM memories WHERE status='active' "
                "AND substr(created_at,1,10)=? ORDER BY importance DESC LIMIT 1",
                (today,),
            ).fetchall()
        except sqlite3.Error:
            return None
    return rows[0] if rows else None


def touch(store, now_ts):
    """每天只做一件，三件事轮着来，全部是真实动作、不编剧情。"""
    db = str(getattr(store, "db_path", "") or "")
    if not db:
        return None
    day = life.day_at(now_ts)
    today = day.strftime("%Y-%m-%d")
    if already_today(db, today):
        return None

    text = None
    mode = day.toordinal() % 3
    if mode == 0:
        row = pick_old_memory(db, today)
        if row:
            text = compose(row)
    elif mode == 1:
        row = pick_old_diary(db, today)
        if row:
            first = [
                s for s in re.split(r"[。！？\n]", str(row["text"] or "")) if s.strip()
            ]
            if first:
                text = (
                    "今天翻到 %s 写的那篇，第一句是「%s」。\n"
                    "又看了一遍，当时的心思现在读着不太一样。"
                    % (str(row["date"])[5:], _short(first[0], 60))
                )
    else:
        row = pick_today_memory(db, today)
        if row:
            text = "今天记下的一件事：「%s」。\n先放这儿，过些天再翻出来看。" % _short(
                row["text"], 60
            )

    if not text:
        return None
    # 不写日记：日记是晚上她自己的一篇总结，白天的"翻到一条旧账"
    # 塞进去就成了两篇，而且读起来像流水账。写进自己的活动记录。
    return _remember(db, now_ts, mode, text)


def _remember(db, now_ts, mode, text):
    """把这次做的事记进活动表，不碰日记。"""
    persona, owner = life.scope()
    if not persona or not owner:
        return None
    day = life.day_at(now_ts).isoformat()
    label = {0: "翻旧账", 1: "重读旧日记"}.get(mode, "记今天一件事")
    try:
        row = sqlite3.connect(db, timeout=10)
        try:
            with row:
                row.executescript(
                    "CREATE TABLE IF NOT EXISTS free_activity("
                    "id INTEGER PRIMARY KEY, at REAL NOT NULL, day TEXT NOT NULL, "
                    "kind TEXT NOT NULL, text TEXT NOT NULL)"
                )
                row.execute("BEGIN IMMEDIATE")
                cols = {c[1] for c in row.execute("PRAGMA table_info(free_activity)")}
                for name in ("scene_persona", "scene_owner"):
                    if name not in cols:
                        row.execute(f"ALTER TABLE free_activity ADD COLUMN {name} TEXT")
                if row.execute(
                    "SELECT 1 FROM free_activity WHERE day=? AND scene_persona=? AND scene_owner=?",
                    (day, persona, owner),
                ).fetchone():
                    return None
                row.execute(
                    "INSERT INTO free_activity(at,day,kind,text,scene_persona,scene_owner) VALUES(?,?,?,?,?,?)",
                    (float(now_ts), day, label, str(text), persona, owner),
                )
                cur = row.execute("SELECT last_insert_rowid()")
                return int(cur.fetchone()[0])
        finally:
            row.close()
    except sqlite3.Error:
        return None
