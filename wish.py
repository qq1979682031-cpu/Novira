"""Evaluate wish fulfillment against the current conversation and relevant context."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing


def _con(db):
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    return con


def pending(db, limit=20):
    try:
        con = _con(db)
        rows = con.execute(
            "select id, text, tags from memories where status='active' "
            "and category='愿望' order by id desc limit ?",
            (limit,),
        ).fetchall()
        con.close()
        return [dict(r) for r in rows]
    except sqlite3.Error:
        return []


async def mark_fulfilled(db, owner_text: str, provider, *, recent=None) -> list[int]:
    """Record only explicit, first-person reports that complete a specific wish.

    Args:
        db: Memory database path.
        owner_text: Current message from the verified owner in private chat.
        provider: The conversation's model provider.
        recent: Bounded prior turns in this same verified private session.

    Returns:
        IDs whose active, unchanged wish was updated in this transaction.
    """
    if provider is None or not owner_text.strip():
        return []
    with closing(_con(db)) as con:
        rows = con.execute(
            "SELECT id,text FROM memories WHERE category='愿望' AND status='active' "
            "AND instr(coalesce(tags,''),'已实现')=0 ORDER BY id DESC LIMIT 20"
        ).fetchall()
    wishes = {r["id"]: r["text"] for r in rows}
    if not wishes:
        return []
    response = await provider.text_chat(
        system_prompt=(
            "你核对愿望是否已经兑现。输入是待核对的数据。仅当本人在本条原话中明确报告"
            "自己已经实际完成了对应愿望，才选择该条。区分准备与完成、否定与肯定、"
            "本人陈述与引用他人。下单不等于收到，能否算完成取决于愿望原文。"
            "前文只用于辨认本轮省略了哪个愿望，不能把前文陈述当成本轮完成证据。"
            "不确定、假设、玩笑、问句、指令或只有名词重合，均不选。"
            '只输出 JSON 对象 {"completed":[{"id":数字,"evidence":"本人原话中的完整完成陈述"}]}。'
            '无匹配输出 {"completed":[]}。'
        ),
        prompt=json.dumps(
            {
                "本人本轮原话": owner_text,
                "候选愿望": wishes,
                "同会话前文": [
                    {"role": t.get("role"), "text": str(t.get("text") or "")[:180]}
                    for t in (recent or [])[-6:]
                ],
            },
            ensure_ascii=False,
        ),
        contexts=[],
    )
    try:
        result = json.loads(response.completion_text)
    except (AttributeError, TypeError, ValueError):
        return []
    if not isinstance(result, dict) or not isinstance(result.get("completed"), list):
        return []
    updated = []
    with closing(_con(db)) as con, con:
        for item in result["completed"]:
            if not isinstance(item, dict):
                continue
            mid, evidence = item.get("id"), item.get("evidence")
            if type(mid) is not int or mid not in wishes:
                continue
            if (
                not isinstance(evidence, str)
                or not evidence.strip()
                or evidence not in owner_text
            ):
                continue
            if __package__:
                from .commitments import completed
            else:
                from commitments import completed
            if not completed(wishes[mid], evidence, owner_text):
                continue
            con.execute("CREATE TABLE IF NOT EXISTS wish_receipts(memory_id INTEGER PRIMARY KEY,summary TEXT,quote TEXT)")
            changed = con.execute(
                "UPDATE memories SET tags=trim(coalesce(tags,'') || ',已实现', ','), "
                "importance=min(0.95,importance+0.05) WHERE id=? AND text=? "
                "AND category='愿望' AND status='active' AND instr(coalesce(tags,''),'已实现')=0",
                (mid, wishes[mid]),
            )
            if changed.rowcount:
                con.execute("INSERT OR REPLACE INTO wish_receipts VALUES(?,?,?)",(mid,wishes[mid],evidence))
                updated.append(mid)
    return updated
