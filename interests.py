"""她自己的兴趣。

不是我们给她配一份清单，是她自己攒的：
看完一个东西觉得还想看，就记一条；看乏了，就划掉。
这里的 weight 只记"她还想不想继续"，权重加减都由她自己那次判断决定。
"""

from __future__ import annotations

import datetime
import pathlib
import re
import sqlite3
from contextlib import closing

# 两个月没人再提，就当她放下了：不是删除，是收进 stale，
# 不再出现在她的清单里，也不再进提示词。哪天她又想起，重新搜到就会再记一条。
STALE_DAYS = 60

DDL = """
CREATE TABLE IF NOT EXISTS interests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    weight REAL NOT NULL DEFAULT 0.5,
    at REAL NOT NULL,
    last_at REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open',
    UNIQUE(topic)
);
"""


def _con(db: str) -> sqlite3.Connection:
    con = sqlite3.connect(db, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def ensure(db: str) -> None:
    if not db:
        return
    try:
        with closing(_con(db)) as con, con:
            con.executescript(DDL)
    except sqlite3.Error:
        pass


def open_topics(db: str, limit: int = 8) -> list[dict]:
    """她现在还惦记着的事，按"想继续"的程度排。

    超过 STALE_DAYS 没人再提的，顺手收进 stale：她自己放下的东西，
    不该一直挂在清单里占位置，也不该一直进她的提示词。
    """
    if not db:
        return []
    now = datetime.datetime.now().timestamp()
    cutoff = now - STALE_DAYS * 86400
    try:
        with closing(_con(db)) as con:
            con.executescript(DDL)
            try:
                con.execute(
                    "UPDATE interests SET status='stale' "
                    "WHERE status='open' AND last_at > 0 AND last_at < ?",
                    (cutoff,),
                )
                con.commit()
            except sqlite3.Error:
                pass
            rows = con.execute(
                "SELECT topic, note, weight, at, last_at FROM interests "
                "WHERE status='open' AND last_at >= ? "
                "ORDER BY weight DESC, last_at DESC LIMIT ?",
                (cutoff, int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]
    except sqlite3.Error:
        return []


def remember(db: str, topic: str, note: str, delta: float, now: float) -> None:
    """记一条兴趣。delta>0 是还想看，delta<0 是看乏了。

    "看乏了"就是终局：当场划掉，不再出现在清单里，也不搞"慢慢扣分"。
    她哪天又想起来，重新搜到、重新说想看，就再回来。
    """
    topic = str(topic or "").strip()[:40]
    if not db or not topic:
        return
    try:
        with closing(_con(db)) as con, con:
            con.executescript(DDL)
            row = con.execute(
                "SELECT id, weight FROM interests WHERE topic=?", (topic,)
            ).fetchone()
            base = float(row["weight"]) if row else 0.5
            weight = max(-1.0, min(3.0, base + float(delta)))
            if delta < 0:
                status = "dropped"
                weight = min(weight, -0.1)
            else:
                status = "open"
                weight = max(weight, 0.1)
            if row:
                con.execute(
                    "UPDATE interests SET weight=?, note=?, last_at=?, status=? WHERE id=?",
                    (weight, str(note or "")[:120], float(now), status, int(row["id"])),
                )
            else:
                con.execute(
                    "INSERT INTO interests(topic,note,weight,at,last_at,status) "
                    "VALUES(?,?,?,?,?,?)",
                    (
                        topic,
                        str(note or "")[:120],
                        weight,
                        float(now),
                        float(now),
                        status,
                    ),
                )
    except sqlite3.Error:
        pass


def harvest(db: str, now: float, days: int = 7) -> int:
    """从他提过、她记着的事情里，挑出"值得她得空去弄明白"的题目。

    以前的毛病：只认"句子里有引号、又有去搜/查查"的写法，
    换个说法就什么也捞不到。

    现在按重要程度取候选（不看新旧），让她自己判断哪几条值得她得空去看：
    - 要的是"没完的事""他特意提过想让她了解的事"
    - 不要闲聊琐事，也不要"现在就去查"那种临时吩咐
    """
    if not db:
        return 0

    candidates = []
    try:
        with closing(_con(db)) as con:
            con.executescript(DDL)
            rows = con.execute(
                "SELECT text, category, importance FROM memories "
                "WHERE status='active' "
                "AND COALESCE(source,'') != 'self_study' "
                "AND text NOT LIKE '我查过%' "
                "AND category IN ('约定','喜好','关系','疼爱','自我','愿望','事件') "
                "ORDER BY importance DESC, id DESC LIMIT 80"
            ).fetchall()
            candidates = [
                (str(r["text"] or ""), str(r["category"] or "")) for r in rows
            ]
    except sqlite3.Error:
        return 0
    if not candidates:
        return 0

    listing = "\n".join(
        "%d. [%s] %s" % (i + 1, cat, text[:80])
        for i, (text, cat) in enumerate(candidates)
    )
    prompt = (
        "下面是她记住的事情（按重要程度排，不是按时间）。\n"
        "挑出最多 3 条：她还没弄明白、或者你提过希望她自己去了解的事——"
        "适合她得空的时候去看看。\n"
        "规则：\n"
        "- 只挑对她重要、还没结的事；今天吃了什么、随口一句玩笑这种琐事，不要\n"
        "- 你说「你没事的时候去搜搜看 X」这种，要挑\n"
        "- 你说「现在去查 X」这种临时吩咐，不要挑（那是当场办的）\n"
        "- 已经在兴趣清单里的，不要重复挑\n\n"
        + listing
        + "\n\n每条给一个不超过 20 字的题目（能拿去搜的那种），不要照抄整条记忆。\n"
        '只输出 JSON：{"topics": [{"index": 序号, "topic": "题目", "why": "十个字以内"}]}'
    )
    picked = []
    try:
        import json as _json

        try:
            import httpx
        except ImportError:  # pragma: no cover
            from .soft_deps import Missing as _Missing

            httpx = _Missing("httpx")

        cfg = _json.loads(
            pathlib.Path(str(__import__("model_source").config_path())).read_text(
                encoding="utf-8-sig"
            )
        )
        src = __import__("model_source").records()[0]
        prov = __import__("model_source").records()[1]
        url = (src.get("api_base") or "https://api.deepseek.com/v1").rstrip("/")
        r = httpx.post(
            url + "/chat/completions",
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + src["key"][0],
            },
            json={
                "model": prov.get("model") or "deepseek-chat",
                "temperature": 0,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
            },
            timeout=40,
            trust_env=False,
        )
        r.raise_for_status()
        data = _json.loads(r.json()["choices"][0]["message"]["content"])
        for item in data.get("topics") or []:
            topic = str(item.get("topic") or "").strip()[:40]
            if topic:
                picked.append(topic)
                continue
            try:
                idx = int(item.get("index")) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= idx < len(candidates):
                picked.append(candidates[idx][0][:40])
    except Exception:
        return 0

    added = 0
    existing = []
    try:
        with closing(_con(db)) as con:
            existing = [
                str(r[0] or "")
                for r in con.execute(
                    "SELECT topic FROM interests WHERE status!='dropped'"
                ).fetchall()
            ]
    except sqlite3.Error:
        existing = []

    import difflib as _difflib

    def _too_close(a: str, b: str) -> bool:
        """两个题目像不像同一个：只看字面相似度，不靠引号。"""
        ra = _difflib.SequenceMatcher(None, a, b).ratio()
        return ra >= 0.7

    for text in picked:
        topic = str(text).strip()[:40]
        if not topic:
            continue
        if any(_too_close(topic, e) for e in existing if e):
            continue
        try:
            remember(db, topic, text[:60], 1.0, float(now))
            added += 1
            existing.append(topic)
        except Exception:
            continue
    return added


def text_for_prompt(db: str, limit: int = 5) -> str:
    """给她自己看的一行：手上还惦记着什么。"""
    items = open_topics(db, limit)
    if not items:
        return ""
    parts = []
    for item in items:
        note = str(item.get("note") or "").strip()
        parts.append(
            "「%s」%s" % (item["topic"], ("（%s）" % note[:30]) if note else "")
        )
    return "我最近自己惦记着的：" + "、".join(parts)


def day_summary(db: str, now: float, limit: int = 3) -> list[dict]:
    """今天她自己看的（给"今天干了什么"那条常驻材料用）。"""
    if not db:
        return []
    try:
        with closing(_con(db)) as con:
            rows = con.execute(
                "SELECT topic, line, at FROM self_study WHERE day=? "
                "ORDER BY at DESC LIMIT ?",
                (
                    datetime.datetime.fromtimestamp(float(now)).strftime("%Y-%m-%d"),
                    int(limit),
                ),
            ).fetchall()
            return [dict(r) for r in rows]
    except sqlite3.Error:
        return []
