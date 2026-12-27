"""Separate owner-authored group observations from global private memories."""

import json

try:
    from . import scene_recall
except ImportError:
    import scene_recall

import sqlite3
from contextlib import closing

try:
    from . import identity_who as identity
except ImportError:
    import identity_who as identity


def slots(turns, scopes):
    """Show active preference identifiers only to the extraction step."""
    groups = {str(t.get("group_id")) for t in turns if t.get("session_kind")=="group"}
    if not groups:
        return ""
    try:
        from pathlib import Path
        try:
            from . import paths
        except ImportError:
            import paths
        db_uri=Path(paths.MEMORY_DB).resolve().as_uri()+"?mode=ro"
        hints=[]
        with closing(sqlite3.connect(db_uri,uri=True,timeout=0.3)) as db:
            for gid in sorted(groups):
                rows=db.execute("SELECT substr(slot,6),body FROM group_scene_notes WHERE persona=? AND gid=? AND sender=? AND slot LIKE 'pref:%' AND body!='' ORDER BY stamp DESC LIMIT 5",(identity.persona_id(),gid,identity.owner_id())).fetchall()
                if rows:
                    hints.append([scopes.get("group:"+gid),rows])
        return "已有群要求（会话编号、主题和内容）"+json.dumps(hints,ensure_ascii=False) if hints else ""
    except (sqlite3.Error,OSError):
        return ""


def instructions(turns, scopes):
    """Use the active, fingerprint-checked persona summary as background only."""
    try:
        from reply.understanding_profile import cached
        profile = cached(identity.persona_prompt())[:400]
    except (ImportError, OSError, ValueError, TypeError, AttributeError):
        profile = ""
    return (
        "\n记忆范围：逐条按场景、发言者和真实意图判断，跨会话不可拼接。"
        "人设摘要仅作已有设定参考，不能当作本轮证据：" + json.dumps(profile, ensure_ascii=False)
        + "\n照人设行动、日常称呼、顺口回应、玩笑或当次扮演不推出长期习惯，省略。"
        "对方明确新增或修改长期要求才记，保留适用场合。每条普通候选增加"
        "novelty：新事实用fact，明确持久新要求用preference，既有设定用persona，临时互动用moment。"
        "群聊仅记本人明确说的，引用user原话。来源与适用范围分开，逐条给memory_scope："
        "跨场景本人的稳定喜好、事实用person，仅本群要求用group，发生的事情用episode。"
        "公开场合说过也未必能公开转述，另判visibility，public可公开，private或secret仅本人私聊可用。"
        "topics给简短同义词、上位主题和相关问法字符串。"
        "群内长期要求另给slot（同一要求沿用同一简短主题标识），撤销用novelty=cancel和原slot。"
        "不得将群内专属互动推成通用要求或私聊约定。"+slots(turns,scopes)
    )


def label(t):
    """Expose the conversation boundary without disclosing account numbers."""
    return {"private": "私聊", "group": "群聊"}.get(t.get("session_kind"), "未知")


def classify(card, turns):
    """Determine scope from server-side turns, never a model-supplied group ID."""
    ev = card.get("eval") or {}
    refs = ev.get("evidence_refs") or []
    if not isinstance(refs, list):
        refs = []
    pairs = []
    for ref in refs:
        idx = ref.get("turn") if isinstance(ref, dict) else None
        if type(idx) is not int or not 0 <= idx < len(turns) or ref.get("role") not in ("user","assistant"):
            pairs = []
            break
        pairs.append((turns[idx], ref["role"]))
    novelty = card.get("novelty")
    if novelty in ("persona","moment"):
        return "skip", []
    if not pairs:
        return ("skip" if any(t.get("session_kind")=="group" for t in turns) else "private"), []
    if all(t.get("session_kind") != "group" for t,_ in pairs):
        if card.get("category") in ("相处","习惯","喜好") and all(role=="assistant" for _,role in pairs) and novelty!="fact":
            return "skip", []
        return "private", []
    gid = str(pairs[0][0].get("group_id") or "")
    owner = identity.owner_id()
    if not owner or not gid:
        return "skip", []
    for t,role in pairs:
        if (t.get("session_kind")!="group" or t.get("session_id")!="group:"+gid
            or str(t.get("group_id"))!=gid or str(t.get("user_sender_id"))!=owner
            or not t.get("user_msg_id") or not str(t.get(role) or "").strip()
            or t.get("platform")!="qq"):
            return "skip", []
    if not any(role=="user" for _,role in pairs) or ev.get("claim_owner")!="user":
        return "skip", []
    if (novelty not in ("preference","fact","cancel") or ev.get("source_type")!="explicit"
        or card.get("decision")!="keep" or (card.get("visibility")!="public"
            and not (card.get("memory_scope") in ("person","group","episode")
                     and card.get("scene_visibility") in ("private","secret")))
        or ev.get("relation_type") in ("conflict","insufficient")
        or ev.get("retention")=="short" or ev.get("valid_until")):
        return "skip", []
    return "group", [t for t,r in pairs if r=="user"]


def bind(card, turns):
    """Route scoped cards before the private evidence validator runs."""
    route, sources = classify(card, turns)
    if route=="private":
        return False
    for key in ("behavior_update","experience_update","experience_feedback","contact_opportunity"):
        card.pop(key,None)
    if route=="skip":
        card["decision"]="discard"
    else:
        ev=card["eval"]
        ev.update(always_inject=False,evidence=sources[0]["user"],evidence_role="user",
                  evidence_check=dict(binding="group_original",quote_match=True,
                  matches=[dict(quote=t["user"],role="user",session_id=t["session_id"],
                  message_id=str(t["user_msg_id"]),sender_id=t["user_sender_id"]) for t in sources]))
    return True


def route_card(store, card, turns):
    """Persist verified group facts only in their original scope."""
    route, sources=classify(card, turns)
    if route=="private":
        return None
    result=dict(memory_id=None,state="discarded",reused=False,card=card)
    if route!="group":
        return result
    t=sources[-1]
    persona=identity.persona_id()
    if not persona or any(x.get("scene_persona")!=persona for x in sources):
        return result
    key=(persona,str(t["group_id"]),str(t["user_sender_id"]))
    slot=str(card.get("slot") or "").strip()[:64]
    scope = card.get("memory_scope")
    if scope not in ("person","group","episode"):
        scope = "group"
    visibility = card.get("scene_visibility")
    if visibility not in ("public","private","secret"):
        visibility = "private"
    try:
        from .memory_safety import confidential, date_text
    except ImportError:
        from memory_safety import confidential, date_text
    if confidential(card, turns):
        visibility = "secret"
    topics = card.get("topics")
    topics = topics[:100] if isinstance(topics,str) else ""
    if card["novelty"]=="fact" and not (scope=="person" and slot):
        slot="fact:"+str(t["user_msg_id"])+":"+str(card.get("text") or "")[:64]
    elif not slot:
        return result
    else:
        slot="pref:"+("person:" if scope=="person" else "")+slot.removeprefix("person:")
    text=date_text(str(card.get("text") or "").strip(), t.get("occurred_at") or t.get("captured_at"))
    if not text or len(text)>320 or not t.get("captured_at"):
        return result
    with closing(store._conn()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS group_scene_notes(
            persona TEXT,gid TEXT,sender TEXT,slot TEXT,body TEXT,original TEXT,stamp TEXT,
            PRIMARY KEY(persona,gid,sender,slot))""")
        scene_recall.migrate(db)
        db.execute("""INSERT INTO group_scene_notes
            (persona,gid,sender,slot,body,original,stamp,scope,visibility,topics)
            VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(persona,gid,sender,slot) DO UPDATE SET
            body=excluded.body,original=excluded.original,stamp=excluded.stamp,
            scope=excluded.scope,visibility=CASE
              WHEN 'secret' IN (group_scene_notes.visibility, excluded.visibility) THEN 'secret'
              WHEN 'private' IN (group_scene_notes.visibility, excluded.visibility) THEN 'private'
              ELSE excluded.visibility END,topics=excluded.topics
            WHERE excluded.stamp>group_scene_notes.stamp""",
            (*key,slot,"" if card["novelty"]=="cancel" else text,
             json.dumps([(x["user_msg_id"],x["user"]) for x in sources],ensure_ascii=False),t["captured_at"],scope,visibility,topics))
    result["state"]="group_scoped"
    return result


def unit(store, meta, query="", targeted=False):
    """Share only with the verified owner in the active persona."""
    sender = str(meta.get("sender_id") or "")
    persona = identity.persona_id()
    gid = str(meta.get("group_id") or "")
    kind = meta.get("session_kind", "group")
    if not persona or not sender or sender != identity.owner_id():
        return
    if str(meta.get("owner_id", sender)) != sender:
        return
    if kind == "private":
        if gid or str(meta.get("session_id")) != sender:
            return
    elif kind != "group" or not gid or meta.get("session_id", "group:"+gid) != "group:"+gid:
        return
    return scene_recall.recall(store, persona, sender, gid, query, targeted and not gid)
