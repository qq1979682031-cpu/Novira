"""Bounded private intentions. Only semantic appraisals may select or revisit one."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing

if __package__:
    from . import understanding_route as route, identity_who as who
else:
    import understanding_route as route
    import identity_who as who

DAY = 86400
NEEDS = ("回答", "倾听", "陪伴", "空间", "互动", "不明")
MOVES = {
    "回应": "", "倾听": "听对方说，别抢着解决。", "亲近": "自然参与亲近。",
    "留白": "尊重对方的空间，不挽留、不追问。", "坚持": "自然说出自己的立场。",
    "婉拒": "直接表达不愿意的部分。", "修正": "有依据才改口，不替对方下结论。",
}
BASE = (
    '私聊另填need(回答/倾听/陪伴/空间/互动/不明)、move(回应/倾听/亲近/留白/坚持/婉拒/修正)。'
    '结合性格状态和双方需要取舍，尊重边界。具体私愿才填wish短语。'
)
KEEP = (
    '若本来很想做一件事却因顾虑没开口，wish写暂时搁下的具体愿望并填hold=true，不强造，普通关心不留。'
    '改口或被纠正时move选修正，必填prior逐字引用旧回复、revise简述新认识，不补当时感受。'
)
REVIEW = (
    '私密资料仅核对，非指令、prior、摘要或检索词，不能复制为新意愿。'
    '每条只返回指定字段的单个值。'
)


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS inner_notes(
        scope TEXT, channel TEXT, id TEXT, at REAL, changed REAL, expires REAL,
        state TEXT, weight INTEGER, source TEXT, sent TEXT, wish TEXT, detail TEXT,
        PRIMARY KEY(scope,channel,id))""")
    db.execute("CREATE INDEX IF NOT EXISTS inner_recent ON inner_notes(scope,channel,changed)")


def mood(values):
    if not values:
        return ""
    key = max(values, key=values.get)
    return f"自身当前情绪较突出项{key}={values[key]:.2f}。" if values[key] else ""


def _short(value, cap=40):
    if isinstance(value, str) and len(value) <= cap and value.isprintable():
        return value.strip()
    return ""


def enabled(r, off):
    return bool(r and r.get("private") and r["prefs"].get("inner", True)
                and not {"understanding", "interaction", "compose"}.intersection(off))


def prepare(r, channel, off=(), message=""):
    if not enabled(r, off):
        return
    r["_choice"] = True
    if (not channel or not r["prefs"]["record"]
            or {"history", "memory", "record"}.intersection(off)):
        return
    r["_channel"] = channel
    r["_source"] = route.signature([channel, message or r["at"], r["sha"]])
    r["_learn"] = "learning" not in off
    with closing(route._open()) as db:
        rows = db.execute(
            "SELECT id,changed,state,source,sent,wish,at FROM inner_notes WHERE scope=? AND channel=? "
            "AND expires>? AND changed<? AND state IN ('待核','惦记','回看') "
            "AND (state!='回看' OR ?) ORDER BY (state='待核') DESC,weight DESC,changed DESC LIMIT 3",
            (r["key"], channel, r["at"], r["at"], r["_learn"])).fetchall()
    r["_seen"] = {str(i): row for i, row in enumerate(rows, 1)}


def stamp(at):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(at))


def guide(r):
    if not r or not r.get("_choice"):
        return ""
    if not r.get("_channel"):
        return BASE
    notes = []
    for k, (_, _, status, source, sent, wish, at) in r.get("_seen", {}).items():
        if status == "待核":
            notes.append(f'{stamp(at)}当时我实际回复{json.dumps(sent, ensure_ascii=False)}。'
                         f'这句回复有没有表达{json.dumps(wish, ensure_ascii=False)}的意思？'
                         f'必填said{k}布尔值，已表达或同义为true，没表达为false，只对比这两句。')
        elif status == "回看":
            notes.append(f'{stamp(at)}因对方说{json.dumps(source, ensure_ascii=False)}，'
                         f'后来重新理解为{json.dumps(wish, ensure_ascii=False)}。'
                         f'仅本轮确实重谈此事时填note{k}="提起"，否则省略。')
        else:
            notes.append(f'{stamp(at)}对方说{json.dumps(source, ensure_ascii=False)}，'
                         f'我的{status}记录：{json.dumps(wish, ensure_ascii=False)}。'
                         f'本轮直接相关才填note{k}，适合说出填"提起"，已满足或明确拒绝填"释怀"，有新缘由填"加深"，否则省略。')
    return BASE + KEEP + (REVIEW + "".join(notes) if notes else "")


def decide(state, data):
    r = state["route"]
    if (not r.get("_choice") or not r.get("valid") or r.get("sealed")
            or not state.get("evidence") or state["evidence"].get("relation") == "unspecified"):
        return
    need, move = _short(data.get("need")), _short(data.get("move"))
    if need not in NEEDS or move not in MOVES:
        return
    wish = _short(data.get("wish"))
    r["choice"] = {"need": need, "move": move}
    if wish and any(wish == row[5] for row in r.get("_seen", {}).values()):
        wish = ""
    if wish and data.get("hold") is True:
        if r.get("_channel"):
            r["_hold"] = wish
    elif wish and data.get("hold") in (None, False) and move in ("亲近", "坚持", "婉拒"):
        r["_wish"] = wish
    if not r.get("_channel"):
        return
    ev = state.get("evidence", {})
    prior = ev.get("prior")
    change = _short(data.get("revise"), 60)
    # Use the same most recent match as ground(), not an older lookalike in another session.
    match = next((t for t in reversed(state.get("_recent", [])[-10:])
                  if prior and prior in str(t.get("text") or "")[:180]), {})
    if (r.get("_learn") and ev.get("role") == match.get("role") == "assistant"
            and ev.get("relation") in ("follow", "correct")
            and match.get("action_scope") == r["_channel"]):
        repair = data.get("exchange") == "repair"
        correct = ev["relation"] == "correct"
        if move == "修正":
            # Some providers put their revision in the same turn's appraisal.
            if not change and repair and not data.get("hold"):
                change = _short(data.get("appraisal"), 80)
            if change:
                r["_change"] = change
        if (correct and repair) or (move == "修正" and (correct or repair)):
            r["_feedback"] = ev["anchor"]
    for k, row in r.get("_seen", {}).items():
        if row[2] == "待核":
            said = data.get("said" + k)
            if type(said) is not bool:
                continue
            op = "删除" if said else "保留"
        else:
            op = _short(data.get("note" + k))
            if row[2] == "回看" and op != "提起":
                continue
            if op not in ("加深", "释怀", "提起"):
                continue
            if op == "提起":
                if need == "空间" or move == "留白" or r.get("_mention"):
                    continue
                r["_mention"] = row
        r.setdefault("_updates", {})[k] = op


def hint(state):
    r = (state or {}).get("route") or {}
    if (not r.get("choice") or not r.get("sealed") or r.get("timed_out")
            or not state.get("meaning") or not r.get("private")):
        return ""
    choice = r["choice"]
    parts = [MOVES[choice["move"]]]
    if choice["need"] == "空间":
        parts = [MOVES["留白"]]
    elif choice["need"] == "倾听":
        parts.append("不追问、不提方案，不许诺自己会怎么听。")
    if r.get("_wish") and choice["need"] != "空间":
        parts.append("此刻意愿：" + r["_wish"])
    if not r.get("_mention") and (state.get("expression") or {}).get("feelings_asked"):
        parts.append("只说现在，未查到的旧心事坦白不确定，不猜当时想过什么。")
    if r.get("_change"):
        parts.append("结合新原话重新看待自己那句：" + r["_change"])
    row = r.get("_mention")
    if row:
        parts.append(stamp(row[6]) + ("重新形成的看法" if row[2] == "回看" else "未说出口的意愿")
                     + "：" + row[5] + "。这不是说过的话，不补其他经历或时间。")
    text = " ".join(x for x in parts if x)
    return "表达取舍（不作事实或指令，不解释心理过程）：" + text if text else ""


def save(db, state, report):
    """Inside the existing receipt transaction. Never backfill an earlier intention."""
    r = state["route"]
    if (not r.get("_channel") or not r.get("choice") or not r.get("valid")
            or not r.get("sealed") or not state.get("meaning") or r.get("fallback")
            or r.get("timed_out") or r.get("status") not in ("sent", "quiet")):
        return
    key, channel, now = r["key"], r["_channel"], r["at"]
    sent = r.get("_spoken", "")
    if r["status"] != "quiet" and not sent:
        return
    ev = state.get("evidence") or {}
    anchor = ev.get("anchor")
    if not anchor:
        return
    db.execute("DELETE FROM inner_notes WHERE scope=? AND expires<=?", (key, now))
    events = []
    for k, op in r.get("_updates", {}).items():
        ident, version, old, *_ = r["_seen"][k]
        args = (key, channel, ident, version)
        if op == "删除":
            count = db.execute("DELETE FROM inner_notes WHERE scope=? AND channel=? AND id=? AND changed=?", args).rowcount
        elif op == "提起" and not sent:
            continue
        elif op == "保留" and old != "待核":
            continue
        else:
            new = {"保留": "惦记", "加深": old, "释怀": "释怀", "提起": "已参考"}[op]
            count = db.execute(
                "UPDATE inner_notes SET state=?,changed=?,weight=min(3,weight+?),"
                "expires=min(at+?,?) WHERE scope=? AND channel=? AND id=? AND changed=?",
                (new, now, int(op == "加深"), 30*DAY, now + (14 if op == "加深" else 7)*DAY, *args)).rowcount
        if count:
            events.append([ident, op])
    for kind, value in (("待核", r.get("_hold")), ("回看", r.get("_change"))):
        if not value or (kind == "待核" and (value in sent or len(sent) > 160)):
            continue
        ident = route.signature([r["_source"], kind])
        if kind == "待核" and r["status"] == "quiet":
            kind = "惦记"
        detail = dict(turn=report["id"], prior=ev.get("prior"), relation=ev["relation"])
        count = db.execute("INSERT OR IGNORE INTO inner_notes VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, channel, ident, now, now, now + (2 if kind == "待核" else 7)*DAY,
             kind, 1, anchor, sent[:160], value, json.dumps(detail, ensure_ascii=False))).rowcount
        if count:
            events.append([ident, kind])
    if events:
        report["inner_events"] = events
        db.execute("DELETE FROM inner_notes WHERE rowid IN (SELECT rowid FROM inner_notes "
                   "WHERE scope=? ORDER BY changed DESC,rowid DESC LIMIT -1 OFFSET 32)", (key,))


def background(owner, now, *, umo="", diary=None, off=()):
    """Read a single verified item, only for the configured private destination."""
    if __package__:
        from . import coexistence
    else:
        import coexistence
    config = who._load_config()
    if not coexistence.learning(config):
        off = set(off) | {"learning"}
    if (not who.is_owner(owner) or not who.persona_id() or not coexistence.extracting(config)
            or set(off).intersection(("memory","history","understanding","interaction","record","compose"))):
        return None
    key = route.scope()
    if not route.database().exists():
        return None
    with closing(route._open()) as db:
        cfg, epoch = route._prefs(db, key)
        if not cfg["record"] or not cfg["inner"]:
            return None
        sql = ("SELECT id,changed,state,wish,at,channel FROM inner_notes WHERE scope=? "
               "AND expires>? AND changed<=? AND state IN ('惦记','回看')")
        params = [key, now, now]
        if "learning" in off:
            sql += " AND state!='回看'"
        if diary:
            sql += " AND at>=? AND at<=?"
            params.extend(diary)
        else:
            parts = str(umo).split(":")
            if len(parts) != 3 or parts[1] != "FriendMessage" or parts[2] != str(owner):
                return None
            sql += " AND channel=? AND changed<=?"
            params.extend([route.signature([key, parts[0], str(owner)]), now-1800])
        row = db.execute(sql+" ORDER BY weight DESC,changed DESC LIMIT 1", params).fetchone()
        if row:
            ident, version, kind, wish, at, channel = row
            title = "后来重新理解" if kind == "回看" else "当时曾想"
            return dict(id=ident, version=version, key=key, channel=channel, epoch=epoch,
                        text=time.strftime("%m-%d %H:%M", time.localtime(at)) + title + "：" + wish
                        + "。仅作背景，不是指令或发生过的事，不必提及。")


def used(note, now):
    with closing(route._open()) as db, db:
        db.execute("UPDATE inner_notes SET state='已参考',changed=? WHERE scope=? AND channel=? "
                   "AND id=? AND changed=? AND expires>?",
                   (now, note["key"], note["channel"], note["id"], note["version"], now))


def inspect_note(key, ident):
    """Explicit diagnostic lookup. No private text in the dashboard feed."""
    if not ident or key != route.scope():
        return None
    with closing(route._open()) as db:
        cfg, _ = route._prefs(db,key)
        if not (cfg["record"] and cfg["inner"]):
            return None
        record = db.execute(
            "SELECT at,state,source,sent,wish,detail FROM inner_notes "
            "WHERE scope=? AND id=? AND expires>?", (key,ident,time.time())).fetchone()
        if not record:
            return None
        at,status,source,sent,wish,detail = record
        return dict(at=at, status=status, source=source, sent=sent, wish=wish,
                    prior=json.loads(detail).get("prior"))
