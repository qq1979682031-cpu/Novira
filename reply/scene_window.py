"""Keep a time boundary in private chat without deleting or rewriting history."""

import math
import re

from .timectx import DEFAULT_GAP_SECONDS

try:
    from ..turn_understanding import row_key
except ImportError:
    from turn_understanding import row_key

# A narrow shortcut for self-contained arrivals. Never guess whether a question,
# correction, quoted message, or a report of an outcome refers to earlier turns.
_PRESENT = re.compile(
    r"(?:我)?(?:今天|现在|这会儿)?(?:我)?(?:真的|有点|好|太|特别|很|真)?(?:累|困)(?:坏|死|极|得不行)?[了呀啊啦~～。！!]*"
)
_ARRIVAL = re.compile(
    r"(?:(?!不是|如果|等到|假如|听说|他说|她说|以为|说)[\w·]{1,5}[，,！! ]?(?=我))?(?:我)?(?:回来了|回来啦|回来咯|到家了|回来喽)[呀啊啦~～。！!]*"
)


def _boundary(rows, now):
    """A proactive message alone cannot restart a two-way conversation."""
    try:
        edge = float(now)
        for i in range(len(rows)-1, -1, -1):
            row = rows[i]
            stamp = float(row.get("at") or 0)
            if not math.isfinite(stamp) or not 0 < stamp <= edge:
                continue
            if edge - stamp >= DEFAULT_GAP_SECONDS:
                return i + 1
            if row.get("role") == "user":
                edge = stamp
    except (TypeError, ValueError, AttributeError, OverflowError):
        pass
    return 0


def gap_guide(state):
    if not state or not state.get("owner_private"):
        return ""
    rows = state.get("_recent") or []
    if not _boundary(rows, state.get("at")):
        return ""
    return ("必填relation。隔时说起先前计划的结果（含改变计划）、解释失约、回答旧问题都用follow，纠正用correct；"
            "这两类必填prior_index为旧话行号，resume摘本句承接词。仅回来、忙完、倾诉新状态用new，旧事不续。")


def for_judge(rows, text, now, quoted=False):
    line = str(text or "").strip()
    if quoted or not rows or not (_ARRIVAL.fullmatch(line) or _PRESENT.fullmatch(line)):
        return rows
    return rows[_boundary(rows, now):]


def for_writer(rows, state, meta, now, text=""):
    if not rows:
        return rows
    text = str(text or "").strip()
    meta = meta if isinstance(meta, dict) else {}
    cut = _boundary(rows, now)
    if not cut:
        return rows
    state = state or {}
    route = state.get("route") or {}
    ev = state.get("evidence") or {}
    ref = str((meta or {}).get("reply_to_user_msg_id") or "")
    source = ev.get("source_key") if not (ref or route.get("unverified")) else None
    # A verified index alone can describe reconnecting with a person. For an
    # older topic require a current excerpt or an identifiable old subject in
    # the interpretation. A date alone is not a request to reopen the archive.
    if source and not (ev.get("resume") or ev.get("relation") == "correct" or ev.get("answer_actor")):
        prior = str(ev.get("prior") or "")
        meaning = str(state.get("meaning") or "")
        if not any(prior[i:i+3] in meaning for i in range(len(prior)-2)):
            source = None
    if source or ref:
        keep = [r for r in rows[:cut] if (ref and str(r.get("message_id") or "") == ref)
                or (source and row_key(r) == source)]
        if keep or ref:
            return keep + rows[cut:]
    # The judge may mark a report of an outcome as new while explicitly
    # requesting its old subject. Admit only a unique, verbatim match in
    # BOTH the interpretation and the requested search, never a fuzzy guess.
    lookup = str((state.get("retrieval") or {}).get("query") or "")
    if (not route.get("unverified") and lookup and route.get("exchange") == "sharing"
            and not _ARRIVAL.fullmatch(text) and not _PRESENT.fullmatch(text)):
        meaning = str(state.get("meaning") or "")
        spans = {lookup[i:i+3] for i in range(len(lookup)-2)
                 if lookup[i:i+3].isalnum() and lookup[i:i+3] in meaning}
        matches = [r for r in rows[:cut] if any(s in str(r.get("text") or "") for s in spans)]
        if len(matches) == 1:
            return matches + rows[cut:]
    if text:
        from .recall_selection import _recall_intent
        try:
            from ..recall_entry import parse_recall_query
        except ImportError:
            from recall_entry import parse_recall_query
        query = parse_recall_query(text)
        if (query["memory_id"] is not None or _recall_intent(text)
                or (query["explicit"] and route.get("exchange") in ("open","repair","task"))):
            return rows
    if ("history" in (route.get("selected") or ())
            or state.get("archive_request") or (not route.get("unverified") and
                (state.get("retrieval") or {}).get("query") and route.get("exchange") in ("open","repair","task"))):
        return rows
    return rows[cut:]


def trim_facts(state, retained):
    """Remove auxiliary copies of retired questions and proactive openings."""
    if not state:
        return state
    scoped = dict(state, _recent=retained)
    source = (state.get("evidence") or {}).get("source_key")
    if source and not any(row_key(r) == source for r in retained):
        scoped.pop("evidence", None)
        scoped.pop("meaning", None)
    key = (state.get("question") or {}).get("key")
    if key and not any(row_key(r) == key for r in retained):
        scoped.pop("question", None)
    if state.get("contact"):
        source = next((r for r in reversed(state.get("_recent") or [])
                       if r.get("proactive") or r.get("proactive_context") is not None), None)
        if source not in retained:
            scoped.pop("contact", None)
    return scoped


def quoted(event):
    for part in getattr(getattr(event, "message_obj", None), "message", ()) or ():
        if type(part).__name__ == "Reply":
            return {"reply_to_user_msg_id": str(getattr(part, "id", "") or "")}
    return {}


def event_hint(event):
    return wait_hint(getattr(event, "_novira_wait", None), getattr(event, "_novira_missed", 0))


def wait_hint(snapshot, missed=0):
    snap = snapshot or {}
    count = max(int(missed or 0), int(snap.get("sent") or 0))
    if not count:
        return ""
    elapsed = ("，距首次约%d分钟" % snap["minutes"]) if "minutes" in snap else ""
    return (f"之前主动联系过{count}次{elapsed}，现在对方回话了。"
            "间隔不是一直在等，不编等到几点。结合关系和眼下需要，次数不定情绪，可不提。")
