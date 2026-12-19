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


if __package__:
    from . import life_events as life
else:
    import life_events as life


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


def unit_for(store, text, now_ts, *, selected=None, period="recent", topic=""):
    if selected is False or (selected is None and not asked(text)):
        return None
    db = getattr(store, "db_path", "")
    unit = life.activity(db, now_ts, period=period, topic=topic)
    if unit:
        return unit
    if selected is None and period == "recent" and not topic:
        items = collect(store, now_ts)
        if items:
            return {
                "kind": "self",
                "id": "self:background",
                "text": "【个人背景，不证明近期做过】\n" + "\n".join(items[:3]),
            }
    return {
        "kind": "self",
        "id": "self:none",
        "text": "【我的活动】没有查到符合这次询问的记录。别用计划、其他日期或别的话题代替，也别据此断定从没做过。",
    }


def recent_activity(store, now):
    return [
        life.render([r])
        for r in life.rows(store.db_path, now - 7 * 86400, now)
        if r[-1] == "review"
    ][:2]
