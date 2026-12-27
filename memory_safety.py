"""Keep scope, authorship and event time attached to automatically extracted facts."""
import hashlib
import json
import re
from datetime import datetime, timedelta

_LEVELS = ("public", "private", "secret")
_CONFIDENTIAL = re.compile(
    r"保密|只有[你我咱俩两]{1,4}知道|(?:别|不许|不要|不能|不准|勿|不想|不让|禁止|严禁)"
    r".{0,12}(?:透露|外传|公开|泄露|转发|告诉别人|告诉其他|跟别人|让别人|群里|在群|说出去|跟群|往外|对外)")
_RELATIVE = re.compile(r"大前天|前天|昨天|昨日|昨晚|今天|今日|今晚|明天|明日|明晚|后天")
_OFFSET = {"大前天": -3, "前天": -2, "昨天": -1, "昨日": -1, "昨晚": -1,
           "明天": 1, "明日": 1, "明晚": 1, "后天": 2}


def restrict(first, second):
    """A merge or a background repair cannot silently widen visibility."""
    return max((str(v) if v in _LEVELS else "private" for v in (first, second)), key=_LEVELS.index)


def tighten(con, mid, level):
    if level not in ("private", "secret"):
        return
    con.execute("UPDATE memories SET visibility=? WHERE id=? AND "
                "(visibility='public' OR (visibility='private' AND ?='secret'))", (level, mid, level))


def public_verified(source, text, details):
    """Legacy automatic entries may have been made public by a category fallback."""
    if source not in ("auto", "auto_repair"):
        return True
    try:
        check = json.loads(details or "{}")
        return (check.get("public_text_sha256") == hashlib.sha256(text.encode()).hexdigest()
                and check.get("binding") == "server_original_message_v1"
                and check.get("quote_match") is True and not check.get("issues"))
    except (ValueError, TypeError, AttributeError):
        return False


def date_text(text, stamp):
    """Resolve relative dates only in the summary supplied to the model, never its source."""
    if not _RELATIVE.search(text) or text.startswith("【旧记录，日期未核实】"):
        return text
    try:
        base = datetime.fromisoformat(str(stamp)).date()
    except (ValueError, TypeError):
        return "【旧记录，日期未核实】" + text
    def absolute(match):
        word = match.group()
        value = base + timedelta(days=_OFFSET.get(word, 0))
        if re.match(r"[（(]\d{4}[-年]", text[match.end():]):
            return ""
        return value.isoformat() + ("晚" if word.endswith("晚") else "")
    return _RELATIVE.sub(absolute, text)


def confidential(card, turns):
    return bool(_CONFIDENTIAL.search(str(card.get("text") or "")) or any(
        _CONFIDENTIAL.search(str(t.get("user") or "")) for t in turns))


def protect(card, turns):
    ev = card["eval"]
    if not isinstance(ev.get("evidence_check"), dict):
        ev["evidence_check"] = {}
    check = ev["evidence_check"]
    level = card.get("scene_visibility", card.get("visibility"))
    if level not in _LEVELS:
        level = restrict("private", card.get("visibility"))
    elif "visibility" in card:
        level = restrict(level, card["visibility"])
    if "visibility" in ev:
        level = restrict(level, ev["visibility"])
    if confidential(card, turns):
        level = "secret"
    card["visibility"] = ev["visibility"] = level
    matches = check.get("matches") or []
    users = [m for m in matches if m.get("role") == "user"]
    # A casual offer to suggest something to the other party is not part of
    # the speaker's own preference. Keep the full offer in the original quote.
    if (card.get("category") == "喜好" and ev.get("relation_type") == "none"
            and check.get("claim_owner") == "user" and users):
        parts = re.fullmatch(
            r"(.+?最(?:喜欢|爱)[^。；]+?)[，,](?:并|也)?(?:愿意|可以|乐意)[^，,。；]{0,28}推荐[^，,。；]{0,14}[。]?",
            card.get("text") or "")
        if parts and any(re.search(r"可以.{0,6}推荐给你|可以帮你推荐|可以给你推荐", m.get("quote") or "")
                         for m in users):
            card["text"] = parts[1] + "。"
    stamps = [str(m.get("occurred_at") or m.get("captured_at") or "") for m in users]
    if not ev.get("fact_revision") and _RELATIVE.search(card.get("text") or ""):
        stamp = stamps[0] if len({s[:10] for s in stamps}) == 1 else ""
        # Only limit a whole temporary statement, never expire a mixed preference.
        if (len(users) == 1 and ev.get("relation_type") == "none"
                and re.search(r"仅限今天|只限今天|今天临时|只在今天|就今天", card["text"])
                and not re.search(r"最爱|平时|长期|以后|一直|明天|后天", card["text"])):
            try:
                end = datetime.fromisoformat(stamp).replace(hour=23, minute=59, second=59, microsecond=0)
                prior = ev.get("valid_until")
                if not prior or datetime.fromisoformat(prior).astimezone() > end.astimezone():
                    prior = end.isoformat()
                ev.update(retention="short", window_days=None, valid_until=prior)
            except (TypeError, ValueError):
                ev.update(state="review", always_inject=False, reason="临时记录缺少有效日期")
        card["text"] = date_text(card["text"], stamp)
    check.pop("public_text_sha256", None)
    if level == "public" and check.get("quote_match") and not check.get("issues"):
        check["public_text_sha256"] = hashlib.sha256(card["text"].encode()).hexdigest()
    owner = check.get("claim_owner")
    if card.get("decision") == "discard":
        return
    # A verified outgoing message proves speech, not a physical event.
    if not users or owner == "assistant":
        ev.update(state="review", always_inject=False, reason="角色说过不等于事情发生，缺少独立印证")
    elif owner == "user" and any(m.get("role") == "assistant" for m in matches):
        ev.update(state="review", always_inject=False, reason="个人事实混入角色发言，需核对归属")
    elif owner in ("user", "shared") and all(
        re.search(r"[?？]$|^(?:你|您)(?:平时|平常|最近|一般|晚上|通常|今天)?.{0,10}(?:吗|呢|什么|怎样|怎么)$",
                  str(m.get("quote") or "").strip()) for m in users
    ):
        ev.update(state="review", always_inject=False, reason="仅有提问，无法确认个人事实")
    elif owner == "shared" and any(m.get("role") == "assistant" and m.get("delivery_verified") is not True for m in matches):
        ev.update(state="review", always_inject=False, reason="共同经历缺少回复送达凭证")
