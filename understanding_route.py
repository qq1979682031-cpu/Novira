"""Turn-scoped choices. Limits can only narrow the host's existing permissions."""
from __future__ import annotations

import copy
import functools
import hashlib
import inspect
import json
import sqlite3
import time
from contextlib import closing

TEXT_LIMIT = 108
DEFAULT = dict(card=True, recall=True, tools=True, record=True, inner=True, reflection=True, practice=True)
GROUPS = {
    "web": ("look_up",),
    "history": ("search_chat_archive",),
    "draw": ("draw_image", "xiaop_draw_image", "xiaop_list_references"),
    "meme": ("send_meme",),
    "save": ("save_meme", "meme_check", "save_image"),
    "busy": ("mark_busy",),
    "cross_chat": ("schedule_followup",),
    "persona": ("persona_change",),
    "voice": ("speak_aloud",),
}
PROMPT = (
    "仅本人要查私聊原话/证据才填archive_request=true。必填tools数组，无需工具填[]，按需选web联网、"
    "cross_chat跨会话、busy标忙、voice未定形式、draw绘图、meme发表情/重发、save收藏查图、persona经本人同意改人设。"
    "转述、假设、取消不执行。"
)


def tool_guide(off):
    """Describe only the tool families available to this turn."""
    if not off:
        return PROMPT
    from .coexistence import TOOLS
    families = {"web":"联网", "cross_chat":"跨会话", "busy":"标忙", "voice":"未定形式",
                "draw":"绘图", "meme":"发表情/重发", "save":"收藏查图", "persona":"经本人同意改人设"}
    names = [key + title for key, title in families.items() if TOOLS[GROUPS[key][0]] not in off]
    archive = "仅本人要查私聊原话/证据才填archive_request=true。" if "memory" not in off else ""
    return archive + ("必填tools数组，无需工具填[]，按需选" + "、".join(names) + "。转述、假设、取消不执行。"
                      if names else "tools填[]。")


def local_exchange(state, text):
    """Compact only self-contained social turns grounded in the latest message."""
    state = state or {}
    route = state.get("route") or {}
    expr = state.get("expression") or {}
    recall = state.get("retrieval") or {}
    return bool(state.get("owner_private") and route.get("private") and route.get("sealed")
                and route.get("valid") and not route.get("unverified") and not route.get("timed_out")
                and route.get("sha") == expr.get("text_sha") == recall.get("text_sha") == signature(text)
                and (state.get("evidence") or {}).get("relation") == "new"
                and route.get("mode") == "selected" and route.get("selected") == []
                and route.get("skip") is True and not route.get("focus")
                and not route.get("plan_requested") and not state.get("last_action") and not state.get("question") and not state.get("burst")
                and not expr.get("answered") and not expr.get("feelings_asked")
                and not state.get("voice_requested") and not route.get("_mention")
                and route.get("exchange") == "settled" and expr.get("context") in ("casual", "praise"))


def greeting_recovery(state, text, meta):
    if not state or not state.get("greeting_span"):
        return False
    key = (signature(text), bool((meta or {}).get("reply_to_user_msg_id")))
    cached = state.get("_greeting_check")
    if cached and cached[0] == key:
        return cached[1]
    result = _check_greeting(state, text, meta)
    if (state.get("route") or {}).get("sealed"):
        state["_greeting_check"] = (key, result)
    return result


def _check_greeting(state, text, meta):
    """Do not search for a hidden topic in a greeting after a failed decision."""
    state = state or {}
    route = state.get("route") or {}
    if not (state.get("owner_private") and state.get("greeting_span")
            and route.get("private") and route.get("sealed") and route.get("unverified")
            and route.get("sha") == signature(text) and route.get("prefs", {}).get("recall")
            and not (meta or {}).get("reply_to_user_msg_id")):
        return False
    if __package__:
        from .recall_entry import parse_recall_query
        from .reply.recall_selection import _recall_intent
    else:
        from recall_entry import parse_recall_query
        from reply.recall_selection import _recall_intent
    return not (parse_recall_query(text)["explicit"] or _recall_intent(text))


def reply_window(state, text, history, now, *, sources=None, meta=None):
    """Limit only the writer's raw transcript. Keep history tools and scoped recall intact."""
    state = state or {}
    route = state.get("route") or {}
    if not (state.get("owner_private") and route.get("private") and route.get("sealed")):
        return len(history), ""
    evidence = state.get("evidence") or {}
    if route.get("unverified") or route.get("timed_out"):
        reason = "recovery"
    elif (route.get("valid") and route.get("sha") == signature(text)
          and (route.get("skip") or (state.get("greeting_span") and not route.get("focus")
                                    and not (state.get("retrieval") or {}).get("query")))
          and not route.get("focus") and route.get("selected", []) == []
          and not route.get("plan_requested") and route.get("exchange") != "task"
          and (state.get("greeting_span") or (
              evidence.get("relation") in ("follow", "correct") and evidence.get("prior")))):
        reason = "dialogue"
    else:
        return len(history), ""

    # Keep a referenced line even if it predates a pause. Never guess an antecedent.
    count = min(len(history), 10)
    required = 1
    if (meta or {}).get("reply_to_user_msg_id"):
        return len(history), ""
    if evidence.get("source_key"):
        if __package__:
            from .turn_understanding import row_key
        else:
            from turn_understanding import row_key
        positions = [i for i, row in enumerate(reversed(sources or []), 1)
                     if row_key(row) == evidence["source_key"]]
        if len(positions) != 1 or len(sources) != len(history):
            return len(history), ""
        required = positions[0]
        count = max(count, required)
    elif evidence.get("prior"):
        return len(history), ""
    if state.get("greeting_span"):
        if reason == "recovery" and not greeting_recovery(state, text, meta):
            return len(history), ""
        return max(required, min(count, state["greeting_span"])), reason
    for i, row in enumerate(reversed(history[-count:]), 1):
        ts = row.get("ts")
        if ts and now - ts > 1800:
            count = max(i - 1, required)
            break
    return count, reason


def add_usage(route, counts, elapsed_ms):
    """Retries count too. Missing usage is unknown, never zero spend."""
    route["reply_ms"] = route.get("reply_ms", 0) + elapsed_ms
    route["reply_requests"] = route.get("reply_requests", 0) + 1
    if not counts:
        route["partial_usage"] = True
        return
    previous = route.get("tokens") or {}
    route["tokens"] = {k: previous.get(k, 0) + v for k, v in counts.items()}


def signature(text):
    return hashlib.sha256(str(text or "").encode()).hexdigest()[:16]


def scope():
    try:
        from . import identity_who as who
    except ImportError:
        import identity_who as who
    return signature(json.dumps([who.persona_id(), who.owner_id(), who.bot_id()]))


def database():
    try:
        from . import paths
    except ImportError:
        import paths
    return paths.PLUGIN_DATA_DIR / "understanding_turns.db"


def _open(timeout=1.5):
    path = database()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=timeout)
    db.execute("CREATE TABLE IF NOT EXISTS settings (scope TEXT PRIMARY KEY, data TEXT, epoch INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS turns (scope TEXT, at REAL, data TEXT)")
    db.execute("CREATE INDEX IF NOT EXISTS by_time ON turns(scope,at)")
    db.execute("CREATE TABLE IF NOT EXISTS actions (scope TEXT, at REAL, action TEXT, outcome TEXT, cause TEXT)")
    db.execute("CREATE INDEX IF NOT EXISTS action_time ON actions(scope,at)")
    db.execute("CREATE TABLE IF NOT EXISTS activity (scope TEXT PRIMARY KEY, at REAL, active INTEGER, energy INTEGER, proactive INTEGER)")
    if __package__:
        from .inner_world import schema
    else:
        from inner_world import schema
    schema(db)
    return db


def _prefs(db, key):
    row = db.execute("SELECT data, epoch FROM settings WHERE scope=?", (key,)).fetchone()
    return ({**DEFAULT, **json.loads(row[0])}, row[1]) if row else (DEFAULT.copy(), 0)


def configure(key, changes, clear=False):
    if not isinstance(changes, dict) or any(
        k not in DEFAULT or type(v) is not bool for k, v in changes.items()
    ):
        raise ValueError("invalid settings")
    with closing(_open()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        values, epoch = _prefs(db, key)
        # Fence writes from in-flight turns and reviews, including pause/resume.
        if clear or any(values[k] != v for k, v in changes.items()):
            epoch += 1
        values.update(changes)
        if clear:
            for table in ("turns", "actions", "inner_samples", "inner_evidence", "inner_notes"):
                db.execute(f"DELETE FROM {table} WHERE scope=?", (key,))
        db.execute("INSERT OR REPLACE INTO settings VALUES(?,?,?)",
                   (key, json.dumps(values), epoch))
        return values


def overview(key):
    with closing(_open()) as db:
        db.execute("BEGIN")
        prefs, _ = _prefs(db, key)
        rows = db.execute("SELECT data FROM turns WHERE scope=? ORDER BY at DESC,rowid DESC LIMIT 80", (key,))
        return dict(preferences=prefs, turns=[json.loads(r[0]) for r in rows] if prefs["record"] else [])


def begin(text, private, at, recent):
    key = scope()
    with closing(_open()) as db:
        prefs, epoch = _prefs(db, key)
    return dict(key=key, epoch=epoch, prefs=prefs, sha=signature(text), at=at, _started=time.monotonic(),
                private=private, recent=len(recent), text=str(text)[:TEXT_LIMIT] if private and prefs["record"] else "",
                mode="fallback", status="interrupted", available=[], calls=[], results=[])


def card_for(source, route):
    if route is not None and route["prefs"]["card"] and source.strip():
        try:
            from .reply.understanding_profile import cached
            card = cached(source.strip()).strip()
            if 20 <= len(card) <= 1200 and not card.startswith(("{", "[", chr(96)*3)):
                route["identity"] = "card"
                return card
        except (ImportError, OSError, ValueError, AttributeError, TypeError):
            pass
    if route is not None:
        route["identity"] = "full" if source else "none"
    return source


def accept(route, data, digest):
    if not route or route["sha"] != digest or route.get("sealed"):
        return
    if not isinstance(data.get("understanding"), str) or not data["understanding"].strip():
        return
    choice = data.get("tools")
    if (isinstance(choice, list) and len(choice) <= len(GROUPS)
            and all(isinstance(k, str) and k in GROUPS for k in choice)):
        # A request for the actual transcript is separate from ordinary recall.
        selected = [k for k in dict.fromkeys(choice) if k != "history" or route["private"]]
        if route["private"] and data.get("archive_request") is True and "history" not in selected:
            selected.append("history")
        route["selected"] = selected
    elif route.get("prefs", {}).get("tools"):
        route["tool_issue"] = "missing" if "tools" not in data else "invalid"
    route["valid"] = True
    route["plan_requested"] = data.get("needs_plan") is True


def needs_plan(route):
    return bool(route and route.get("private") and route.get("sealed")
                and route.get("plan_requested") and route.get("valid")
                and route.get("exchange") in ("open", "task", "repair"))


def settle(state, text):
    """Freeze at the wait deadline. A late result must never reroute this turn."""
    r = state.get("route")
    if not r:
        return
    r["sealed"] = True
    if r["sha"] != signature(text) or not state.get("meaning") or not r.get("valid") or r.get("timed_out") or r.get("unverified"):
        r["unverified"] = True
        r.setdefault("grounding_error", "deadline" if r.get("timed_out") else "unavailable")
        r.pop("selected", None)
        r.pop("plan_requested", None)
        r.pop("choice", None)
        r.pop("_feedback", None)
        return
    r["mode"] = "selected" if r["prefs"]["tools"] and "selected" in r else (
        "fallback" if r["prefs"]["tools"] else "standard")
    q = state.get("retrieval") or {}
    e = state.get("expression") or {}
    if r["private"] and e.get("text_sha") == r["sha"] and e.get("exchange") in (
        "settled", "sharing", "open", "repair", "task"
    ):
        r["exchange"] = e["exchange"]
    if not r["private"]:
        return
    # An absent expression label cannot invalidate independently verified material.
    # A conflicting signature is still a hard stop.
    if not (q.get("text_sha") == r["sha"] and e.get("text_sha", r["sha"]) == r["sha"]
            and q.get("focus_complete") is True and isinstance(q.get("focus"), list)
            and isinstance(q.get("query"), str) and len(q["query"]) <= 160):
        r["material_status"] = "incomplete"
        return
    r["material_status"] = "verified"
    r["focus"] = q["focus"]
    if not r["prefs"]["recall"]:
        return
    # An empty but validated request is different from a missing decision.
    r["skip"] = not (q["query"] or "memory" in q["focus"] or q.get("group_origin")
                     or "history" in r.get("selected", []))
    if r["skip"]:
        if __package__:
            from .reply.recall_selection import _recall_intent
            from .recall_entry import parse_recall_query
        else:
            from reply.recall_selection import _recall_intent
            from recall_entry import parse_recall_query
        if _recall_intent(text) or parse_recall_query(text)["explicit"]:
            r["skip"] = False
            r["material_status"] = "explicit"


def pending_request(route, state):
    """An explicit current task takes precedence over an inferred closing."""
    return bool((route or {}).get("exchange") in ("task", "open", "repair")
                or state.get("voice_requested") is True)


def align_voice(route, mode, enabled):
    """A direct recording needs no second tool. Keep the original preference separate."""
    if not route:
        return
    route["delivery"] = mode if enabled else "text"
    if "selected" in route and (not enabled or mode != "auto"):
        route["selected"] = [k for k in route["selected"] if k != "voice"]


def choose(r, keep, media, voice):
    if r and r.get("unverified"):
        # No speculative side effects based on a mismatched turn.
        return tuple(n for n in keep if n in GROUPS["web"] + GROUPS["history"])
    if not r or r.get("mode") != "selected":
        return keep
    selected = set(r["selected"])
    actions = media.get("plan", {}).get("actions", [])
    if media.get("interpretation_failed"):
        selected.update(("draw", "meme", "save"))
    if any(a["op"] == "draw" for a in actions):
        selected.add("draw")
    done = {o.get("op") for o in media.get("outcomes", []) if o.get("ok") is True}
    if done.intersection(("send_meme", "send_existing")):
        selected.discard("meme")
    if voice != "auto":
        selected.discard("voice")
    allowed = {tool for tag in selected for tool in GROUPS[tag]}
    if "archive" in done:
        allowed.discard("save_image")
    if "save_meme" in done:
        allowed.discard("save_meme")
    return tuple(n for n in keep if n in allowed)


def observe(tool, r):
    """Wrap only a per-request copy. Calling a tool is not proof of delivery."""
    fn = getattr(tool, "handler", None)
    if not r or not callable(fn):
        return tool
    name = tool.name
    def mark():
        r["calls"].append(name)
    @functools.wraps(fn)
    def invoke(*args, **kwargs):
        mark()
        return fn(*args, **kwargs)
    @functools.wraps(fn)
    async def coro(*args, **kwargs):
        mark()
        return await fn(*args, **kwargs)
    @functools.wraps(fn)
    async def stream(*args, **kwargs):
        mark()
        async for value in fn(*args, **kwargs):
            yield value
    try:
        clone = copy.copy(tool)
        if clone is tool:
            return tool
        clone.handler = stream if inspect.isasyncgenfunction(fn) else coro if inspect.iscoroutinefunction(fn) else invoke
        return clone
    except (AttributeError, ValueError, TypeError):
        return tool


def delivery_hint(r):
    """Only the tool actually offered can authorize a scheduling attempt."""
    hint = ""
    if r.get("mode") == "selected" and "schedule_followup" in r.get("available", ()):
        hint = (
            "\n\n转达以对方的原话为准。初步解读里推测要再确认的，不是额外要求。"
            "本人已经说清发给谁、说什么，且你愿意时，直接调用 schedule_followup 一次。"
            "转述、假设、取消都不发，不猜群号。排程只表示已安排，不承诺另行通知。"
        )
    r["delivery_chars"] = len(hint)
    return hint


def offered(r, tools):
    if not r:
        return
    r["available"] = [t.name for t in getattr(tools, "tools", [])]
    r["schema"] = 0
    if r["available"]:
        try:
            r["schema"] = len(json.dumps(tools.openai_schema(), ensure_ascii=False, separators=(",", ":")))
        except (TypeError, ValueError, AttributeError):
            pass


def persist(state, media):
    r = state["route"]
    if not r["prefs"]["record"]:
        return
    key = r["key"]
    row = {k: r[k] for k in (
        "at", "private", "recent", "text", "mode", "status", "identity", "selected", "exchange",
        "focus", "retrieved", "hits", "materials", "available", "calls", "schema", "archive",
        "delivery", "sent", "tokens", "judge_tokens", "judge_ms", "reply_ms", "reply_requests",
        "tool_issue", "correction_review", "checked_count", "used_count", "material_status", "busy_ms", "voice_ms", "send_ms", "total_ms",
        "recall_ms", "recall_partial", "rerank", "rerank_tokens", "rerank_ms",
        "partial_usage", "history_total", "history_used", "history_retired", "compact", "window_reason", "timed_out", "fallback", "room", "plan", "revised_at", "revised_from"
    ) if k in r}
    if __package__:
        from .reply.action_status import snapshot
    else:
        from reply.action_status import snapshot
    if "_started" in r:
        row["elapsed_ms"] = max(0, round((time.monotonic() - r["_started"]) * 1000))
    row["delivery_states"] = snapshot(media, r)
    row["id"] = signature([r["at"], r["sha"]])
    if r["private"]:
        for k in ("delivery_focus", "plan_status", "plan_tokens", "plan_estimate", "plan_ms", "unverified", "grounding_error", "bound_current"):
            if k in r:
                row[k] = r[k]
        if state.get("burst"):
            row["burst"] = state["burst"]
        if state.get("question"):
            row["question_index"] = state["question"]["index"]
        if state.get("evidence"):
            row["evidence"] = state["evidence"]
        row["facts"] = [k for k in ("sleep", "busy") if (state.get("sources") or {}).get(k)]
        if state.get("energy"):
            row["facts"].append("energy")
        row["meaning"] = str(state.get("meaning") or "")[:200]
        row["query"] = str((state.get("retrieval") or {}).get("query") or "")[:160]
    row["results"] = [[str(a.get("op", ""))[:36], a.get("ok") is True]
                      for a in media.get("outcomes", []) if isinstance(a, dict)]
    row["receipts"] = [k for k, v in media.get("receipts", {}).items()
                       if k in ("voice", "draw", "image", "meme") and v is True]
    with closing(_open()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        cfg, epoch = _prefs(db, key)
        if epoch != r["epoch"] or not cfg["record"]:
            return
        if cfg["inner"] and r["private"] and r.get("choice"):
            if __package__:
                from .inner_world import save
            else:
                from inner_world import save
            if __package__:
                from .inner_review import remember
            else:
                from inner_review import remember
            row["choice"] = r["choice"]
            remember(db, state, row)
            save(db, state, row)
        db.execute("INSERT INTO turns VALUES(?,?,?)", (key, r["at"], json.dumps(row, ensure_ascii=False)))
        db.execute("DELETE FROM turns WHERE rowid IN (SELECT rowid FROM turns WHERE scope=? "
                   "ORDER BY at DESC,rowid DESC LIMIT -1 OFFSET 80)", (key,))
