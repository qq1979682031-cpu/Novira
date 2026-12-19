"""把她的各个方面合成一段"她此刻的状态"。

不是列材料，是描述她自己：什么心情、身体怎样、跟这个人什么关系、
最近脑子里装着什么、哪些话她不会说。
"""

from __future__ import annotations

import datetime
import json
import sqlite3
from contextlib import closing
from pathlib import Path

DIM_CN = {
    "joy": "高兴",
    "anger": "有气",
    "sadness": "低落",
    "fear": "不安",
    "affection": "亲近",
    "aversion": "抵触",
    "desire": "想要",
}
BASE = {
    "joy": 0.10,
    "anger": 0.03,
    "sadness": 0.03,
    "fear": 0.03,
    "affection": 0.20,
    "aversion": 0.03,
    "desire": 0.10,
}


def _con(db):
    con = sqlite3.connect("file:%s?mode=ro" % str(db).replace("\\", "/"), uri=True)
    con.row_factory = sqlite3.Row
    return con


def _short(topic: str) -> str:
    """把"海獭睡觉为什么一定要牵手"压成"海獭"这种她自己会想的词。"""
    body = str(topic or "").strip()
    for cut in ("为什么", "怎么", "是什么", "会不会", "要不要", "有哪些", "吗", "？", "?"):
        body = body.replace(cut, " ")
    words = [w for w in body.split() if w]
    head = words[0] if words else body
    return head[:6]


def _mood(con):
    """把七情说成一句人话。"""
    try:
        row = con.execute(
            "SELECT joy,anger,sadness,fear,affection,aversion,desire "
            "FROM affect_current ORDER BY updated_at DESC LIMIT 1"
        ).fetchone()
    except sqlite3.Error:
        return ""
    if not row:
        return ""

    # (维度, 强, 中, 弱)
    PHRASE = {
        "anger": ("有火没消", "心里有气", "有点不耐烦"),
        "sadness": ("心里很沉", "心里闷闷的", "有点低落"),
        "fear": ("很不安", "有点不安", "隐隐不太踏实"),
        "affection": ("心里很软", "心里软软的", "心里有点暖"),
        "aversion": ("很抵触", "有点抵触", "有点别扭"),
        "joy": ("心情很好", "心情不错", "有点高兴"),
        "desire": ("很想", "有点想要", "有点想"),
    }

    hits = []
    for key, (strong, mid, weak) in PHRASE.items():
        try:
            gap = float(row[key] or 0) - BASE[key]
        except (TypeError, ValueError):
            continue
        if gap <= 0.06:
            continue
        if gap >= 0.5:
            hits.append((gap, strong))
        elif gap >= 0.2:
            hits.append((gap, mid))
        else:
            hits.append((gap, weak))
    if not hits:
        return "心里是平的。"
    hits.sort(key=lambda x: -x[0])
    return "我%s。" % "，也%s" % hits[1][1] if len(hits) > 1 and hits[1][0] >= 0.2 else "我%s。" % hits[0][1]

def _energy_line(con):
    try:
        import energy

        st = energy.read()
        value = float(st.get("value") or 0)
        mode = str(st.get("mode") or "")
    except Exception:
        return ""
    if mode == "asleep":
        return "我还在睡着。"
    if value >= 70:
        return "身上有劲，愿意多说几句。"
    if value >= 45:
        return "身上还算有劲。"
    if value >= 22:
        return "我有点乏，话会短。"
    return "我困得厉害，只够说一两句。"


def _relation_line(con, owner_key):
    try:
        import profile

        fam = profile.familiarity(str(con.execute("pragma database_list").fetchone()[2]), owner_key)
        stage = int(fam.get("stage") or 0)
        days = int(fam.get("days") or 0)
    except Exception:
        return ""
    if stage >= 5:
        return "他是我你，最熟的那种，不用端着。"
    if stage >= 3:
        return "跟他算熟了，可以随便点。"
    if stage >= 1:
        return "跟他还不算太熟，说话收着点。"
    return "跟他不太熟。"


if __package__:
    from . import life_events as life
else:
    import life_events as life


def _recent_line(con, now_ts):
    rows = []
    try:
        rows = con.execute(
            "SELECT topic FROM self_study WHERE scene_persona=? AND scene_owner=? AND at BETWEEN ? AND ? ORDER BY at DESC LIMIT 4",
            (*life.scope(), now_ts - 30 * 86400, now_ts),
        ).fetchall()
    except sqlite3.Error:
        rows = []
    topics = [_short(r["topic"]) for r in rows if str(r["topic"] or "").strip()]
    if not topics:
        return ""
    return "近一个月查阅过%s，不表示此刻还在看。" % "、".join(topics[:3])


def _interests_line(con):
    try:
        import interests

        items = interests.open_topics(
            str(con.execute("pragma database_list").fetchone()[2]), 4
        )
        topics = [_short(i.get("topic")) for i in items if i.get("topic")]
    except Exception:
        topics = []
    if not topics:
        return ""
    return "心里还惦记着%s。" % "、".join(topics[:3])


def _as_recollection(text: str) -> str:
    """把记忆里第三人称的说法改成她自己的口吻。"""
    body = str(text or "").strip()
    if not body:
        return ""
    body = body.replace("聊天机器人", "我").replace("机器人", "我")
    body = body.replace("你", "我").replace("你", "我")
    _self = __import__("identity_who").self_name()
    if _self:
        body = body.replace(_self, "我")
    body = body.replace("你", "他")

    import re

    def _date(m):
        try:
            return "%d月%d日" % (int(m.group(2)), int(m.group(3)))
        except (TypeError, ValueError):
            return m.group(0)

    body = re.sub(r"(20\d{2})-(\d{1,2})-(\d{1,2})", _date, body)
    # "他 希望对方…" 这种空格是替换留下的，去掉
    body = re.sub(r"\s+", "", body)
    body = body.replace("我我", "我").replace("他他", "他")
    body = body.rstrip("。！？!?；;，,.")
    return body.strip()



def _memories_line(memories) -> str:
    """她记得的事：挑几条，说成自己的记忆。"""
    kept = []
    for item in memories or []:
        body = _as_recollection(item)
        if not body or len(body) < 4:
            continue
        if body in kept:
            continue
        kept.append(body[:70])
        if len(kept) >= 4:
            break
    if not kept:
        return ""
    return "我记得：" + "；".join(kept) + "。"


def compose(
    db: str,
    owner_key: str,
    now_ts: float,
    kind: str = "private",
    memories=None,
) -> str:
    """合成"她此刻的状态"——用她自己的口吻说，不是念一份报告。"""
    if not db:
        return ""
    with closing(_con(db)) as con:
        now = datetime.datetime.fromtimestamp(now_ts)
        hour = now.hour
        if hour < 5:
            when = "这会儿都后半夜了"
        elif hour < 9:
            when = "这会儿刚早上"
        elif hour < 12:
            when = "这会儿上午"
        elif hour < 18:
            when = "这会儿下午"
        elif hour < 23:
            when = "这会儿晚上"
        else:
            when = "这会儿挺晚了"

        bits = [when + "。"]

        mood = _mood(con)
        if mood:
            bits.append(mood)

        energy_line = _energy_line(con)
        if energy_line:
            bits.append(energy_line)

        if kind != "group":
            rel = _relation_line(con, owner_key)
            if rel:
                bits.append(rel)
            remembered = _memories_line(memories)
            if remembered:
                bits.append(remembered)
            recent = _recent_line(con, now_ts)
            if recent:
                bits.append(recent)
            wish = _interests_line(con)
            if wish and not any(w[:2] in "".join(bits) for w in [_short(wish) if False else '']):
                bits.append(wish)

        return "".join(bits)
