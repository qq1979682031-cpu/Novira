"""Bounded evidence for optional private expression guidance, never persona edits."""
import hashlib
import re
import unicodedata

if __package__:
    from . import understanding_route as route
else:
    import understanding_route as route

DAY = 86400
WINDOW = 60 * DAY
LESSONS = {
    "listen": "先听完，再看是否需要建议",
    "tone": "留意玩笑的分寸",
    "space": "给对方留些空间",
    "assume": "区分原话和自己的猜测",
    "stance": "保留自己的立场，不勉强答应",
}


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS inner_evidence(
        scope TEXT, channel TEXT, event TEXT, at REAL, code TEXT, origin TEXT,
        source TEXT, prior TEXT, PRIMARY KEY(scope,channel,event))""")
    db.execute("CREATE INDEX IF NOT EXISTS evidence_time ON inner_evidence(scope,at)")


def fingerprint(text):
    normalized = unicodedata.normalize("NFKC", text).casefold()
    normalized = re.sub(r"[\W_]+", "", normalized)
    return hashlib.sha256(normalized.encode()).hexdigest() if len(normalized) >= 2 else ""


def eligible(rows):
    """A review can corroborate direct feedback, never certify itself."""
    return any(abs(a[0] - b[0]) >= DAY and a[1] != b[1] and a[2] != b[2]
               for a in rows if a[3] == "user" for b in rows)


def available(db, key, channel, now, *, reviews=True):
    groups = {}
    for code, at, source, prior, origin in db.execute(
            "SELECT code, at, source, prior, origin FROM inner_evidence "
            "WHERE scope=? AND channel=? AND at>? AND at<? ORDER BY at DESC",
            (key, channel, now-WINDOW, now)):
        if origin == "review" and not reviews:
            continue
        if code in LESSONS and origin in ("user", "review"):
            groups.setdefault(code, []).append((at, source, prior, origin))
    return [code for code, rows in groups.items() if eligible(rows)]


def add(db, key, channel, event, at, code, source, prior, origin):
    src, old = fingerprint(source), fingerprint(prior)
    if code not in LESSONS or (origin != "reset" and (not src or not old or len(source) >= route.TEXT_LIMIT)):
        return False
    if db.execute("SELECT 1 FROM inner_evidence WHERE scope=? AND channel=? "
                  "AND (event=? OR ((source=? OR prior=?) AND origin!='reset') "
                  "OR (origin='reset' AND code=? AND at>=?))",
                  (key, channel, event, src, old, code, at)).fetchone():
        return False
    db.execute("INSERT INTO inner_evidence VALUES(?,?,?,?,?,?,?,?)",
               (key, channel, event, at, code, origin, src, old))
    db.execute("DELETE FROM inner_evidence WHERE rowid IN (SELECT rowid FROM inner_evidence "
               "WHERE scope=? ORDER BY at DESC,rowid DESC LIMIT -1 OFFSET 48)", (key,))
    return True


def guide(r):
    if "_skills" not in r:
        return ""
    text = ""
    if r.get("recent"):
        text = ("对方明确纠正我刚才的表达时，relation填correct，prior必抄被纠正的那句回复，exchange填repair，lesson仅填英文代号："
                "抢给建议=listen、玩笑过头=tone、追问=space、臆断=assume、迎合=stance。事实纠正、引用、临时请求不填。")
    if r["_skills"]:
        text += "仅本人明确长期改变才撤下并填undo逐字抄本条完整原话，引用、假设、单次要求不撤。"
        for key in r["_skills"]:
            text += f'经验“{LESSONS[key]}”，必填{key}三选一：同类且合当下需求填“参考”，长期改变填“撤下”，否则“略过”。'
    return text


def route_text_complete(r):
    # A clipped request may end in an exception that reverses its meaning.
    return route.signature(r["text"]) == r["sha"]


def decide(r, data, matched):
    if "_skills" not in r:
        return
    code = next((k for k in r["_skills"] if data.get(k) == "撤下"), None)
    quote = data.get("undo")
    if (code and isinstance(quote, str) and len(quote.strip()) >= 4
            and quote.strip() == r["text"].strip() and route_text_complete(r)
            and data.get("exchange") != "task"):
        r["_retire"] = code
        return
    code = data.get("lesson")
    if (r.get("_feedback") and route_text_complete(r) and matched
            and isinstance(code, str) and code in LESSONS
            and data.get("relation") == "correct" and fingerprint(str(data.get("prior") or ""))):
        r["_mistake"] = (code, str(matched.get("text") or ""))
        return
    code = next((k for k in r["_skills"] if data.get(k) == "参考"), None)
    choice = r["choice"]
    if (not code or r.get("_lesson") or r.get("_feedback") or r.get("_change")
            or r.get("_mention") or choice["move"] in ("修正", "留白")
            or choice["need"] in ("空间", "不明") or data.get("exchange") in ("repair", "task")
            or (code == "listen" and (choice["need"] not in ("倾听", "陪伴")
                                      or data.get("exchange") == "open"))
            or (code == "stance" and choice["move"] not in ("坚持", "婉拒"))):
        return
    r["_apply"] = code


def remember(db, r, report):
    if "_skills" not in r or not r.get("_spoken") or r.get("_signals"):
        return
    key, channel, at = r["key"], r["_channel"], r["at"]
    db.execute("DELETE FROM inner_evidence WHERE scope=? AND at<=?", (key, at-WINDOW))
    if code := r.get("_retire"):
        db.execute("DELETE FROM inner_evidence WHERE scope=? AND channel=? AND code=? AND at<=?",
                   (key, channel, code, at))
        add(db, key, channel, r["_source"], at, code, "", "", "reset")
        db.execute("UPDATE inner_notes SET state='释怀',changed=? WHERE scope=? AND channel=? "
                   "AND wish=? AND state IN ('反思','调整') AND changed<=?",
                   (at, key, channel, LESSONS[code], at))
        report["practice"] = ["撤下", LESSONS[code]]
    elif pair := r.get("_mistake"):
        code, prior = pair
        if add(db, key, channel, r["_source"], at, code, r["text"], prior, "user"):
            live = available(db, key, channel, at+0.001, reviews=r["prefs"]["reflection"])
            report["practice"] = ["可参考" if code in live else "待印证", LESSONS[code]]
    elif code := r.get("_apply"):
        report["practice"] = ["本轮参考", LESSONS[code]]
