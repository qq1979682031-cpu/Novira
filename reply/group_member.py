"""群成员认识：把他说的话变成"关于他这个人的记忆"。

以前群里只抽主人说的话，所以群友在记忆里是零条——画像上的熟悉度永远是 0，
她也就永远只认识一个"群友"标签，不知道这个人是谁。

这里只做一件事：拿这个人在群里说过的话，抽一条关于他本人的稳定信息
（怎么称呼、口头禅、身份、喜好），存成 subject_id = qq:group:<群号>:<号> 的记忆。
隐私档固定 private：这是他的事，不是两个人的事，也不该在群里展开说。
"""

from __future__ import annotations

import asyncio
import datetime
import json
import re
import sqlite3
import time
from contextlib import closing

PROMPT = """下面是群里一个人说过的话。抽一条关于**他本人**的稳定信息。

只能抽这些类型：怎么称呼他、他的口头禅/说话习惯、他的身份或职业、
他的固定喜好、他跟群主的关系。
不要抽"他今天说了什么"这种一次性的事；没有稳定信息就输出空数组。

他说过：
{lines}

只输出 JSON：{{"facts": ["...", "..."]}}（最多两条，每条不超过 30 字）
"""


def _existing(db: str, key: str) -> set[str]:
    try:
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as con:
            rows = con.execute(
                "SELECT text FROM memories WHERE subject_id=? AND status='active'",
                (key,),
            ).fetchall()
        return {str(r[0]).strip() for r in rows}
    except sqlite3.Error:
        return set()


def store_fact(db: str, key: str, text: str) -> bool:
    body = str(text or "").strip()
    if not body or body in _existing(db, key):
        return False
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    try:
        with closing(sqlite3.connect(db, timeout=10)) as con, con:
            cur = con.execute(
                "INSERT INTO memories(text, category, tags, importance, confidence, "
                "source, created_at, protected, status, subject_id, visibility) "
                "VALUES(?,?,?,?,?,?,?,0,'active',?,?)",
                (
                    body[:200],
                    "习惯",
                    json.dumps(["群成员"], ensure_ascii=False),
                    0.5,
                    0.6,
                    "group",
                    now,
                    key,
                    "private",
                ),
            )
            con.execute(
                "UPDATE memories SET group_id=? WHERE id=?",
                (cur.lastrowid, cur.lastrowid),
            )
        return True
    except sqlite3.Error:
        return False


def rows_for(db: str, sender_id: str, limit: int = 8, *, group_id="") -> list[str]:
    try:
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as con:
            from .group_context import source_rows

            if not group_id:
                return []
            rows = source_rows(con, limit=limit, group_id=group_id, sender=sender_id)
    except sqlite3.Error:
        return []
    return [str(r[3]).strip() for r in rows if str(r[3] or "").strip()]


async def learn(provider, db: str, sender_id: str, *, group_id="") -> int:
    """抽一次，返回新存了几条。"""
    if provider is None or not db or not sender_id:
        return 0
    lines = await asyncio.to_thread(rows_for, db, sender_id, group_id=group_id)
    if len(lines) < 3:
        return 0  # 话说太少，抽不出稳定信息，先别写
    prompt = PROMPT.format(lines="\n".join("- " + t[:60] for t in lines))
    try:
        from .. import judge_usage

        resp = await judge_usage.measured_chat(
            provider,
            "群成员印象",
            prompt=prompt,
            contexts=[],
            system_prompt="你只抽取关于说话人本人的稳定信息，只输出紧凑 JSON。",
        )
        raw = str(getattr(resp, "completion_text", "") or "")
        match = re.search(r"\{.*\}", raw, re.S)
        if not match:
            return 0
        data = json.loads(match.group(0))
        facts = data.get("facts") or []
    except Exception:
        return 0
    saved = 0
    key = f"qq:group:{group_id}:{sender_id}"
    for fact in facts[:2]:
        if await asyncio.to_thread(store_fact, db, key, str(fact)):
            saved += 1
    return saved
