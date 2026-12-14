"""场景规则：什么话在群里能说、私下怎么叫。

不靠人填清单——从聊天的原话里抽。抽到的每条都带原话，能在面板上看、
能改、能删。抽不到就什么都不加。

只做两件事：
1. 识别"群里叫主人""别在群里说钱"这类话，存成规则；
2. 按当前场景把该守的规则带进提示词（群里只带群规则，私聊只带私聊规则）。
"""

from __future__ import annotations

import datetime
import sqlite3
from contextlib import closing

DDL = """
CREATE TABLE IF NOT EXISTS scene_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scene TEXT NOT NULL,
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    evidence TEXT DEFAULT '',
    at REAL DEFAULT 0,
    UNIQUE(scene, kind, value)
);
"""


def extract(text, decision=None):
    """Validate owner-bound semantic commands instead of matching surface words.

    Args:
        text: Exact current owner message.
        decision: Existing understanding output, never a retrieved memory.

    Returns:
        Source-qualified scene rules for this message only.
    """
    out = []
    items = (decision or {}).get("scene_rules") or []
    if not isinstance(items, list):
        return out
    for item in items[:4]:
        if not isinstance(item, dict):
            continue
        scene, kind, value, quote = (
            item.get(k) for k in ("scene", "kind", "value", "evidence")
        )
        if (
            scene in ("private", "group")
            and kind in ("address", "forbid")
            and isinstance(value, str)
            and 0 < len(value.strip()) <= 40
            and isinstance(quote, str)
            and quote.strip()
            and quote in str(text)
            and value.strip() in quote
        ):
            out.append((scene, kind, value.strip()))
    return list(dict.fromkeys(out))


def save(store, rules, now_ts, evidence=""):
    db = str(getattr(store, "db_path", "") or "")
    if not db or not rules:
        return 0
    added = 0
    with closing(sqlite3.connect(db, timeout=10)) as con, con:
        con.executescript(DDL)
        for scene, kind, val in rules:
            cur = con.execute(
                "INSERT OR IGNORE INTO scene_rules(scene,kind,value,evidence,at) "
                "VALUES(?,?,?,?,?)",
                (scene, kind, val, str(evidence or "")[:80], now_ts),
            )
            added += int(cur.rowcount or 0)
    return added


def rules_for(store, scene):
    db = str(getattr(store, "db_path", "") or "")
    if not db:
        return []
    with closing(sqlite3.connect(db, timeout=10)) as con:
        con.row_factory = sqlite3.Row
        try:
            return [
                dict(r)
                for r in con.execute(
                    "SELECT scene,kind,value FROM scene_rules WHERE scene=? "
                    "ORDER BY id DESC LIMIT 6",
                    (scene,),
                )
            ]
        except sqlite3.Error:
            return []


def unit_for(store, scene):
    rules = rules_for(store, scene)
    if not rules:
        return None
    lines = []
    for rule in rules:
        if rule["kind"] == "address":
            where = "群里" if rule["scene"] == "group" else "私下"
            lines.append("· %s叫他「%s」" % (where, rule["value"]))
        else:
            lines.append("· 群里不能说：%s" % rule["value"])
    return {
        "kind": "scene",
        "id": "scene:%s" % scene,
        "text": "【这个场景的规矩】\n"
        + "\n".join(lines)
        + "\n这些是他亲口交代的，按这个来。",
    }
