"""她自己的事：被问"你有什么爱好"时，先有出处再开口。

以前这类问题只能靠人设现编，所以两次回答可能不一样。这里把她**真实做过的事**
凑成一小段：最近写的日记、自己翻过的旧账、跟"我"有关的记忆。

没有依据就不给材料——她可以说"最近没做什么特别的"，但不能编。
"""

from __future__ import annotations

import datetime
import re
import sqlite3
from contextlib import closing

# 只有问到"她自己的事"才带，别的时候不占预算。
TRIGGERS = (
    "爱好",
    "喜欢干什么",
    "喜欢做什么",
    "喜欢玩什么",
    "平常做什么",
    "平时做什么",
    "平常干嘛",
    "平时干嘛",
    "无聊",
    "你有什",
    "你在做什么",
    "你自己",
)


def asked(text):
    value = str(text or "")
    return any(k in value for k in TRIGGERS)


def _clip(value, limit=40):
    return re.sub(r"\s+", "", str(value or ""))[:limit]


def collect(store, now_ts, limit=3):
    db = str(getattr(store, "db_path", "") or "")
    if not db:
        return []
    since = (
        datetime.datetime.fromtimestamp(now_ts) - datetime.timedelta(days=10)
    ).strftime("%Y-%m-%d")
    out = []
    with closing(sqlite3.connect(db, timeout=10)) as con:
        con.row_factory = sqlite3.Row
        try:
            for row in con.execute(
                "SELECT date,text,source FROM diary WHERE date>=? "
                "ORDER BY date DESC, id DESC LIMIT ?",
                (since, limit),
            ):
                first = [
                    s
                    for s in re.split(r"[。！？\n]", str(row["text"] or ""))
                    if s.strip()
                ]
                if first:
                    out.append(
                        "%s 我在日记里写过：%s"
                        % (str(row["date"])[5:], _clip(first[0], 44))
                    )
        except sqlite3.Error:
            pass
        try:
            for row in con.execute(
                "SELECT text FROM memories WHERE status='active' "
                "AND category='自我' ORDER BY id DESC LIMIT 2"
            ):
                out.append("关于我自己：%s" % _clip(row["text"], 44))
        except sqlite3.Error:
            pass
    return out[: limit + 2]


def unit_for(store, text, now_ts, *, selected=None):
    if selected is False or (selected is None and not asked(text)):
        return None
    items = collect(store, now_ts)
    if selected:
        items = recent_activity(store, now_ts) + items
    if not items:
        return {
            "kind": "self",
            "id": "self:none",
            "text": "【我自己的事】\n没有可核实的近期活动。按人设和原话回答，"
            "不要临时编一个爱好出来。",
        }
    return {
        "kind": "self",
        "id": "self:recent",
        "text": "【我最近自己在做的事】\n"
        + "\n".join("· " + x for x in items)
        + "\n按话题取用；过去的记录不能证明此刻仍在做。",
    }


def recent_activity(store, now):
    """Use completed log entries only. Do not copy private diary or memory quotes."""
    from pathlib import Path

    try:
        from . import identity_who
    except ImportError:
        import identity_who
    key = identity_who.persona_id()
    if not key:
        return []
    actions = {
        "翻旧账": "回顾了以前的记忆",
        "重读旧日记": "重读了旧日记",
        "记今天一件事": "整理了当天的记忆",
    }
    try:
        with closing(
            sqlite3.connect(
                Path(store.db_path).resolve().as_uri() + "?mode=ro",
                uri=True,
                timeout=0.35,
            )
        ) as db:
            result = []
            for stamp, kind in db.execute(
                "SELECT at,kind FROM free_activity WHERE scene_persona=? AND at BETWEEN ? AND ? ORDER BY at DESC LIMIT 2",
                (key, now - 7 * 86400, now),
            ):
                if kind in actions:
                    result.append(
                        datetime.datetime.fromtimestamp(stamp).strftime("%m-%d %H:%M ")
                        + actions[kind]
                    )
            return result
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return []
