"""场景规则：什么话在群里能说、私下怎么叫。

不靠人填清单——从聊天的原话里抽。抽到的每条都带原话，能在面板上看、
能改、能删。抽不到就什么都不加。

只做两件事：
1. 识别"群里叫主人""别在群里说钱"这类话，存成规则；
2. 按当前场景把该守的规则带进提示词（群里只带群规则，私聊只带私聊规则）。
"""

from __future__ import annotations

import datetime
import re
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


def address_ok(scene, value, evidence):
    """Only an owner-directed naming instruction in the same clause qualifies."""
    if not isinstance(value, str) or not value.strip() or not isinstance(evidence, str):
        return False
    markers = {"private": r"私下|私聊|单独聊天|只有我们", "group": r"群里|群聊|群中|群内|公开场合"}
    if scene not in markers:
        return False
    if re.search(r'[「“『"](?:在|以后|你)?(?:私下|私聊|群里|群聊)|(?:举例|假设|原话是|如果|假如)', evidence):
        return False
    for clause in re.split(r"[。；;\n]|[，,](?=在?(?:私聊|私下|群里|群聊|群中|群内|公开场合))", evidence):
        if re.search(r"如果|假如|要是|他说|她说|别人说|举例|[？?]|[他她它别不没勿]叫我|[他她别不没勿]喊我|别人|同事|朋友|别叫|不要|不许|不用|不能|今天|这次|暂时|我叫你|我喊你|我称呼你",clause):
            continue
        if re.search(markers["group" if scene == "private" else "private"], clause):
            continue
        if not re.search(markers[scene],clause):
            continue
        if re.search(r"(?:^|[，,：:\s]|私下|私聊|群里|群聊|群中|群内|公开场合|以后|你|请|可以|就|都|要|直接|时|时候)(?:叫我|喊我|称呼我为?|管我叫|对我的称呼是|(?:私下|私聊|群里|群聊)(?:你)?(?:就|请|要)?(?:叫|喊))\s*[「“‘『]?"
                     + re.escape(value.strip()) + r"(?=$|[」”’』，,！!、~～]|就好|就行|吧|哦|呀)",clause):
            return True
    return False


def extract(text, decision=None):
    out = []
    items = (decision or {}).get("scene_rules") or []
    if not isinstance(items, list):
        return out
    for item in items[:4]:
        if not isinstance(item, dict):
            continue
        scene, kind, value, quote = (item.get(k) for k in ("scene","kind","value","evidence"))
        if not (isinstance(quote,str) and quote and quote in text and isinstance(value,str)
                and 0 < len(value.strip()) <= 40 and value.strip() in quote):
            continue
        if kind == "address":
            if (item.get("direction") != "role_to_user" or item.get("scope") != "lasting"
                    or not address_ok(scene,value,text) or not address_ok(scene,value,quote)):
                continue
        elif kind != "forbid" or scene != "group" or not re.search(r"群|公开",quote):
            continue
        out.append((scene,kind,value.strip()))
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
                "INSERT INTO scene_rules(scene,kind,value,evidence,at) "
                "VALUES(?,?,?,?,?) ON CONFLICT(scene,kind,value) DO UPDATE SET "
                "evidence=excluded.evidence,at=excluded.at WHERE excluded.at>=scene_rules.at",
                (scene, kind, val, str(evidence or ""), now_ts),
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
                    "SELECT scene,kind,value,evidence FROM scene_rules WHERE scene=? "
                    "ORDER BY at DESC,id DESC",
                    (scene,),
                )
            ]
        except sqlite3.Error:
            return []


def unit_for(store, scene, *, owner=True):
    rules = rules_for(store, scene)
    if not rules:
        return None
    chosen = False
    lines = []
    for rule in rules:
        if rule["kind"] == "address":
            if not owner or chosen or not address_ok(scene,rule["value"],rule["evidence"]):
                continue
            chosen = True
            where = "群里" if rule["scene"] == "group" else "私下"
            lines.append("· %s叫他「%s」" % (where, rule["value"]))
        else:
            lines.append("· 群里不能说：%s" % rule["value"])
    if not lines:
        return None
    return {
        "kind": "scene",
        "id": "scene:%s" % scene,
        "text": "【这个场景的规矩】\n"
        + "\n".join(lines)
        + "\n只适用于当前场景，称呼只用于本人，不用于其他群成员。新纠正优先，称呼冲突时按当前人设，拿不准可省略称呼。",
    }


def style_ok(rule, evidence=""):
    body = str(rule or "").removeprefix("说话方式约定：").strip()
    if len(body.strip("。！？ ")) < 2:
        return False
    origin = str(evidence or body)
    if re.search(r"以后|今后|一直|每次|平时|从今|撤销|取消|不再|改回|长期",origin):
        return True
    return not re.search(r"这次|这条|这回|今天|今晚|本次|这一句|下一条|发(?:条|一条|个|一个)(?:语音|语言)|说点其[他它]的|展示思考过程",origin+body)


def address_review(turns, query):
    """Anchor a challenge to the last outgoing salutation, including after a puzzled reply."""
    line = str(query or "").strip()
    if not re.search(r"谁是|是谁|你叫谁|你喊谁|你叫我|怎么叫|为什么叫|叫错|叫反", line):
        return ""
    for row in reversed(list(turns or [])[-6:]):
        if row.get("role") != "assistant":
            continue
        previous = str(row.get("text") or "").strip()
        for piece in re.split(r"[，,。！!？?~～、\s]+", previous):
            if 2 <= len(piece) <= 12 and piece in line and piece not in ("怎么","怎么啦","是谁","谁是","你叫我"):
                return "对方追问的「%s」出现在你刚才发出的消息中。先核对你称呼的是谁，别把自己说过的话归给对方。"%piece
    return ""
