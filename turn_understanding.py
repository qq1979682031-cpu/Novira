"""Share observed circumstances across the existing understanding decisions."""

from __future__ import annotations

import datetime
import json
import re
import secrets
from astrbot.api import logger
import sqlite3
from contextlib import closing
from pathlib import Path

LOG = logger


def capture(db, now, *, owner_private=False, energy_text="", sleep_enabled=True, busy_enabled=True):
    """Capture facts without changing the records or interpreting user intent.

    Args:
        db: The active memory database, opened read-only.
        now: The fixed start time of this request.
        owner_private: Whether private owner circumstances may be included.
        sleep_enabled: Respect the disabled or delegated sleep layer.
        energy_text: The enabled energy module's observed description.

    Returns:
        A request-local snapshot with dated facts and source coordinates.
    """
    now = float(now)
    facts = [
        "现在是 "
        + datetime.datetime.fromtimestamp(now)
        .astimezone()
        .isoformat(timespec="minutes"),
        "场合：与本人私聊。"
        if owner_private
        else "场合：当前会话；不要套用本人私聊的状态。",
    ]
    state = {
        "at": now,
        "facts": facts,
        "sources": {},
        "owner_private": bool(owner_private),
    }
    if not owner_private:
        return state
    if energy_text:
        facts.append("此刻精力：" + str(energy_text).strip()[:220])
    if busy_enabled:
        try:
            try:
                from . import busy_state
            except ImportError:
                import busy_state

            busy = busy_state.current(now)
            if busy:
                facts.append(
                    "对方已说明暂时在忙，到 "
                    + datetime.datetime.fromtimestamp(float(busy["until"])).strftime(
                        "%m-%d %H:%M"
                    )
                    + "；原由："
                    + json.dumps(
                        str(busy.get("reason") or "未说明")[:60], ensure_ascii=False
                    )
                    + "。这是先前说明的安排，不代表已经核实他此刻的每个动作。"
                )
                state["sources"]["busy"] = {
                    "set_at": busy.get("set_at"),
                    "until": busy["until"],
                }
        except (ImportError, OSError, TypeError, ValueError) as exc:
            LOG.warning("Understanding busy context unavailable: %s", type(exc).__name__)
    if not sleep_enabled:
        return state
    try:
        with closing(
            sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)
        ) as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT id,at,kind,note FROM sleep_log WHERE kind IN ('sleep','wake') "
                "AND at <= ? ORDER BY at DESC,id DESC LIMIT 32",
                (now,),
            ).fetchall()
        rows = [dict(r) for r in rows]
        for index, entry in enumerate(rows):
            if entry.pop("note", "") == "baseline":
                rows = rows[:index]
                break
        if rows:
            latest = rows[0]
            stamp = datetime.datetime.fromtimestamp(float(latest["at"])).strftime(
                "%m-%d %H:%M"
            )
            state["sources"]["sleep"] = [dict(latest)]
            if latest["kind"] == "sleep":
                facts.append(
                    "最近一次入睡记录："
                    + stamp
                    + "；此后尚无醒来记录，不能把未结束的睡眠当成已睡满的时长。"
                )
            else:
                sleep = next((r for r in rows[1:] if r["kind"] == "sleep"), None)
                elapsed = max(0, int((now - float(latest["at"])) / 60))
                wake = f"最近一次醒来记录：{stamp}，距今 {elapsed // 60} 小时 {elapsed % 60} 分（角色本人）。"
                if elapsed >= 60:
                    wake += "先前说刚醒只对当时有效。对方醒来不代表你刚醒，困倦也不证明又睡过。"
                state["wake_reference"] = wake
                facts.append(wake)
                if sleep:
                    state["sources"]["sleep"].append(dict(sleep))
                    start = datetime.datetime.fromtimestamp(
                        float(sleep["at"])
                    ).strftime("%m-%d %H:%M")
                    minutes = int((float(latest["at"]) - float(sleep["at"])) / 60)
                    state["sleep_minutes"] = minutes
                    facts.append(
                        f"这次睡眠：{start} 入睡 → {stamp} 醒来，共 {minutes // 60} 小时 {minutes % 60} 分；入睡钟点不等于睡眠时长。"
                    )
                else:
                    facts.append("这次醒来没有对应的入睡记录，睡眠时长未知。")
        else:
            facts.append(
                "没有可核对的实际入睡、醒来记录；不能拿作息计划当成已经发生的睡眠。"
            )
    except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
        LOG.warning("Understanding sleep context unavailable: %s", type(exc).__name__)
        facts.append("本轮无法读取实际睡眠记录，睡眠时长未知。")
    return state


CONTEXT_LABELS = {"casual":"闲聊", "praise":"夸你", "support":"倾诉", "other":"问事求助优先"}
LESSON_LABELS = {"reconnect":"重逢", "affection":"亲近玩笑", "listen":"倾诉",
                 "answer":"求助纠错", "stance":"立场", "feelings":"问内心"}
MATERIAL = ("memory", "self", "daynote", "profile", "commitment", "affect")


def _label(value, labels):
    # Some providers echo the entire bilingual enum. Never accept a partial prefix.
    if isinstance(value, str):
        for key, label in labels.items():
            if value in (key, key+label, f"{key}({label})"):
                return key
    return ""


def bind_material(state, data, text, digest, references):
    """Read-only routing fields. No permission to run tools or change preferences."""
    if not isinstance(state, dict) or state.get("owner_private") is not True:
        return
    context = _label(data.get("expression_context"), CONTEXT_LABELS)
    reference = _label(data.get("expression_reference"), LESSON_LABELS)
    exchange = data.get("exchange")
    if context or reference in references:
        question = data.get("feelings_question")
        state["expression"] = {
            "answered": data.get("answered") is True,
            "exchange": exchange if exchange in ("settled", "sharing", "open", "repair", "task") else "",
            "context": context or "other", "text_sha": digest,
            "feelings_asked": data.get("feelings_asked") is True and isinstance(question, str)
                and bool(question.strip()) and question.strip() in str(text or ""),
            "reference": reference if reference in references else "",
        }
    query, focus = data.get("recall_query"), data.get("material_focus")
    # Only infer an omitted empty query for a fully grounded, self-contained social turn.
    if ("recall_query" not in data and focus == [] and data.get("tools") == []
            and context in ("casual", "praise") and exchange == "settled"
            and data.get("relation") == "new" and not data.get("archive_request")
            and not data.get("needs_plan") and not data.get("answered")
            and data.get("recall_origin") != "group" and not state.get("burst")
            and not state.get("question") and not state.get("last_action")
            and (state.get("evidence") or {}).get("binding") == "current"):
        query = ""
    if isinstance(query, str) and len(query.strip()) <= 160:
        kinds = [k for k in focus if isinstance(k, str) and k in MATERIAL] if isinstance(focus, list) else []
        topic, period = data.get("activity_topic"), data.get("activity_period")
        state["retrieval"] = {
            "query": query.strip(), "text_sha": digest, "group_origin": data.get("recall_origin") == "group",
            "activity_topic": topic.strip()[:40] if isinstance(topic, str) else "",
            "activity_period": period if period in ("today","yesterday") else "recent",
            "focus_complete": isinstance(focus, list) and len(kinds) == len(focus), "focus": kinds,
        }


def new_ref():
    """Ephemeral label for one request only, independent of persona and chat IDs."""
    return "T" + secrets.token_hex(4)


def attach_exchange(state, recent, event, now):
    """A recent private question is a candidate, never an automatic reply binding."""
    if not recent or not getattr(event, "unified_msg_origin", None):
        return
    if any(type(x).__name__ == "Reply" for x in getattr(event.message_obj, "message", ()) or ()):
        return
    row = recent[-1]
    if (row.get("role") != "assistant" or row.get("session_kind") == "group"
            or row.get("umo") and row["umo"] != event.unified_msg_origin):
        return
    try:
        if not 0 <= now - float(row["at"]) <= 21600:
            return
    except (TypeError, KeyError, ValueError):
        return
    question = str(row.get("text") or "").strip()
    if not question or len(question) > 180 or not re.search(r"[?？]|[吗嘛呢么][~～。！!]*$", question):
        return
    shown = dialogue_source(state, recent)
    if not shown or shown[-1] != row:
        return
    state["question"] = {"index": len(_dialogue(shown)), "text": question, "key": row_key(row)}


def reconcile_answer(state, data):
    """An explicit answer flag and matching indexed source can disambiguate a bad label."""
    q = state.get("question")
    if not q or data.get("answered") is not True:
        return
    index = data.get("prior_index")
    if (type(index) is int and index == q["index"]
            and data.get("relation") in ("new", "answer", "reply", "follow_up", None)):
        data["relation"] = "follow"


def check_exchange(state, data, text):
    """Do not let a disputed interpretation override the source in the writer."""
    q = state.get("question")
    if not q:
        return True
    evidence = state["evidence"]
    match = evidence.get("source_key") == q["key"]
    if evidence.get("source_key") and not match:
        return True
    answer = data.get("answer")
    answer = answer if isinstance(answer, dict) else {}
    kind = answer.get("kind")
    asked, actor = answer.get("about"), answer.get("actor")
    roles = ("user", "assistant", "other")
    first = text.strip().splitlines()[0].strip() if text.strip() else ""
    stem = re.sub(r"[啦了啊呀哦呢嘛~～。！!，,]+$", "", first)
    echo = bool(0 < len(stem) <= 6 and stem in q["text"] and
                not re.search(r"[你我他她它谁吗么？?]", stem))
    # Require an actual matching question for a claimed elliptical answer.
    if (kind == "short" and (not match or (asked in roles and actor in roles and asked != actor))
            or echo and evidence.get("relation") == "new" and kind not in ("explicit", "change")):
        state["answer_conflict"] = True
        return False
    if match and kind in ("short", "explicit") and actor in roles:
        evidence["answer_actor"] = actor
    return True


def guide(state, ref=""):
    if state is None:
        return ""
    reference = (
        "relation按实际选择，承接具体前文、交代结果、解释失约、短答或追问改填follow，质疑前话用correct。优先填prior_index为承接的前文行号（整数），"
        "也可用prior抄前文连续原话或动作回执。独立话题new，不填前文。"
        if state.get("_recent") or state.get("last_action") else "无前文，relation=new。"
    )
    field = '"turn_ref":"' + ref + '"' if ref else '"anchor":"照抄本句连续原文"'
    gap = ""
    if state.get("owner_private") and state.get("_recent"):
        if __package__:
            from .reply.scene_window import gap_guide
        else:
            from reply.scene_window import gap_guide
        gap = gap_guide(state)
        if gap:
            field += ',"resume":"本句承接原词或空串"'
    if state.get("question"):
        i = state["question"]["index"]
        return ('必填{' + field + ',"understanding":"说清谁如何","needs_plan":false}。'
                f'另填relation，只能是follow（回答第{i}行提问或接话，填prior_index行号）、'
                'correct（纠正前文，填行号）、new（独立换题）。'
                '反问、打趣不算回答，answered=false且省略answer。确实回答才填answer对象，kind=short省略主体/explicit明说主体，'
                'about=上句问的状态或动作属于谁，actor=答案中该状态或动作属于谁（不是谁在回答）。'
                '短答无改口时actor沿用about，均选user对方/assistant角色/other第三方/unknown不明。')
    if gap:
        return ('必填{' + field + ',"relation":"new","needs_plan":false,"understanding":"本句意图"}。'
                + gap + "仅复杂任务填needs_plan=true。")
    return ('必填{' + field + ',"relation":"new","needs_plan":false,"understanding":"本句意图"}。'
            + reference + "仅比较方案、多约束或分步计算填needs_plan=true。")


_PUNCT = str.maketrans("，。！？：；～“”‘’", ",.!?:;~\"\"''")


def _literal(quote, source):
    """Return the source span, never the model's rewritten text."""
    if not isinstance(quote, str) or not quote.strip():
        return ""
    quote = quote.strip()
    if quote in source:
        return quote
    if len(quote) > 512:
        return ""

    def flatten(text):
        tokens, positions = [], []
        for match in re.finditer(r"…+|\.{3,}|\s+|.", text):
            value = match.group()
            if value.isspace():
                # Do not join separate Latin words or numbers.
                if match.start() and match.end() < len(text):
                    left, right = text[match.start()-1], text[match.end()]
                    if ("\u3400" <= right <= "\u9fff"
                            and ("\u3400" <= left <= "\u9fff" or left in "，。！？、；：,!?…")):
                        continue
                value = " "
            elif value.startswith("…") or len(value) >= 3:
                value = "…"
            tokens.append(value.translate(_PUNCT))
            positions.append(match.span())
        return "".join(tokens), positions

    needle, _ = flatten(quote)
    if not any(c.isalnum() for c in needle):
        return ""
    hay, spans = flatten(source)
    pos = hay.find(needle)
    if pos < 0:
        return ""
    return source[spans[pos][0]:spans[pos+len(needle)-1][1]]


def _dialogue(recent):
    return [(t.get("role"), str(t.get("text") or "")[:180])
            for t in list(recent or [])[-10:] if isinstance(t, dict)]


def ground(data, text, recent, last_action='', *, diagnostics=None, expected_ref=None):
    """Validate literal references against only the lines exposed for this turn."""
    def reject(reason):
        if diagnostics is not None:
            diagnostics["grounding_error"] = reason
        return None

    # Never patch over a wrong request ID or an explicitly conflicting quote.
    bound = "turn_ref" in data
    if bound and (not expected_ref or data["turn_ref"] != expected_ref):
        return reject("turn_ref_mismatch")
    anchor = data.get("anchor")
    if bound and anchor in (None, ""):
        anchor = text
    elif not anchor and data.get("delivery") == "request":
        anchor = data.get("request_quote")
    if anchor in (None, ""):
        return reject("missing_binding")
    anchor = _literal(anchor, text)
    if not anchor:
        return reject("anchor_mismatch")
    if diagnostics is not None and bound:
        diagnostics["bound_current"] = True
    relation = data.get("relation", "unspecified")
    if relation not in ("new", "follow", "correct", "unspecified"):
        return reject("invalid_relation")
    evidence = {"anchor": anchor[:60], "relation": relation}
    prior = data.get("prior")
    rows = _dialogue(recent)
    index = data.get("prior_index")
    if relation in ("follow", "correct") and index is not None:
        if type(index) is not int or not 1 <= index <= len(rows):
            return reject("prior_index_invalid")
        role, line = rows[index-1]
        span = line.strip() if prior in ("", None) else _literal(prior, line)
        if not span or role not in ("assistant", "user"):
            return reject("prior_mismatch")
        evidence.update(prior=span[:80], role=role, prior_index=index)
    elif relation != "new" and isinstance(prior, str) and prior.strip():
        matches = [(i, role, _literal(prior, line)) for i, (role, line) in enumerate(rows, 1)]
        matches = [m for m in matches if m[2]]
        if len(matches) > 1:
            return reject("prior_mismatch")
        if matches:
            index, role, span = matches[0]
            evidence.update(prior=span[:80], role=role, prior_index=index)
        else:
            if not last_action or prior.strip() not in last_action:
                return reject("prior_mismatch")
            evidence.update(prior=prior.strip()[:80], role="action")
    if relation == "follow" and not evidence.get("prior"):
        # A self-contained memory query can stand alone without a preceding quote.
        # Never substitute a guessed antecedent for an unresolved pronoun.
        if (prior in ("", None) and anchor.strip() == text.strip()
                and data.get("material_focus") == ["memory"] and data.get("exchange") == "open"
                and isinstance(data.get("recall_query"), str) and data["recall_query"].strip()
                and not data.get("tools") and not data.get("archive_request")
                and data.get("delivery") in (None, "text") and data.get("voice_pref") in (None, "keep")):
            evidence.update(relation="unspecified", retrieval_only=True)
        else:
            return reject("missing_prior")
    if evidence.get("prior_index"):
        source = [r for r in list(recent or [])[-10:] if isinstance(r, dict)][index-1]
        evidence["source_key"] = row_key(source)
        resume = _literal(data.get("resume"), text)
        if resume:
            evidence["resume"] = resume[:80]
    if bound:
        evidence["binding"] = "current"
    return evidence


def row_key(row):
    """Identify a source without storing another copy of the message."""
    import hashlib
    fields = (row.get("umo"), row.get("message_id"), row.get("at"),
              row.get("role"), row.get("text"))
    return hashlib.sha256(json.dumps(fields, default=str, ensure_ascii=False).encode()).hexdigest()


def linked_rows(state, recent):
    key = (state.get("evidence") or {}).get("source_key")
    if not key:
        return []
    rows = [r for r in list(recent or [])[-10:] if isinstance(r, dict) and row_key(r) == key]
    return rows if len(rows) == 1 else []


def learning_evidence(state, text, channel):
    """A verified correction can request a review, never set a preference directly."""
    route = state.get("route") or {}
    ev = state.get("evidence") or {}
    anchor = ev.get("anchor")
    if not (channel and state.get("owner_private") and route.get("private")
            and route.get("sealed") and route.get("valid") and not route.get("unverified")
            and not route.get("timed_out") and ev.get("role") == "assistant"
            and ev.get("relation") == "correct" and ev.get("prior")
            and isinstance(anchor, str) and anchor.strip() and anchor in text):
        return None
    rows = linked_rows(state, state.get("_recent"))
    if (rows and rows[0].get("action_scope") == channel and rows[0].get("role") == "assistant"
            and ev["prior"] in str(rows[0].get("text") or "")):
        return anchor
    return None


def dialogue_source(state, recent):
    """Keep prompt row numbers and source checks on the same snapshot."""
    span = (state or {}).get("greeting_span")
    if span:
        rows = list(recent or [])[-10:]
        # Keep nearby context across an unsolicited greeting, never revive stale chatter.
        start = max(0, len(rows) - span)
        while start:
            row = rows[start-1]
            if row.get("session_kind") == "group" or row.get("umo") != state.get("greeting_dest"):
                break
            try:
                if not 0 <= state["at"] - float(row["at"]) < 1800:
                    break
            except (KeyError, TypeError, ValueError):
                break
            start -= 1
        return rows[start:]
    return recent


def attach_greeting(state, recent, dest):
    """Only a delivered, recent greeting in this private thread is a cue."""
    if not state.get("owner_private") or not dest or {"history", "sleep"}.intersection(state.get("_disabled", ())):
        return
    replies = 0
    for n, row in enumerate(reversed(list(recent)[-10:]), 1):
        if row.get("session_kind") == "group" or (row.get("umo") and row["umo"] != dest):
            return
        if row.get("role") != "assistant":
            continue
        if row.get("greeting") in ("sleep", "wake"):
            try:
                age = state["at"] - float(row["at"])
            except (KeyError, TypeError, ValueError):
                return
            if row.get("umo") != dest or not 0 <= age < 1800:
                return
            state["greeting_dest"] = dest
            state["greeting_span"] = n
            name = "睡前告别，表示自己准备休息" if row["greeting"] == "sleep" else "醒后问候，说的是自己醒来"
            state["facts"].append(
                f"刚才是你发起的{name}。对方接话时先看他在回应哪句。"
                "他能回复只说明此刻能说话，不能推断他之前在睡或刚醒。对方明确自述状态时，以他的原话为准。"
                "若对方质疑上句，核对自己是否误会，别把猜测说成事实。")
            return
        if replies or row.get("proactive"):
            return
        replies += 1


def render(state=None, *, recent=None, media_context="", include_meaning=True, quote_contact=True):
    """Supply facts as the basis of understanding, with bounded dialogue if needed.

    Args:
        state: The snapshot captured for this exact request.
        recent: Optional relevant recent turns for a decision without chat history.
        media_context: Existing scoped image objects, decisions and verified results.
        include_meaning: Keep interpretation for internal decisions; final speech uses facts only.

    Returns:
        One compact understanding block, without another model request.
    """
    if not state and not media_context and not recent:
        return ""
    facts = [str(x) for x in (state or {}).get("facts", []) if x]
    has_meaning = include_meaning and (state or {}).get("meaning")
    if not ((state or {}).get("waiting_context") or facts or recent or has_meaning or media_context or (state or {}).get("contact")
            or (state or {}).get("question") or (state or {}).get("burst")):
        return ""
    parts = [
        "【本轮理解依据】以原话与可核对事实为准。猜测、转述、先前误答或没想起都不能推翻事实。"
        "纠正时核对谁说过什么，认错不推给对方。先前说忙不代表现在拒绝交流。按关系亲疏和此刻需要回应，不必补客套话。"
        "未知不编，按需澄清，不透露内部分析。"
    ]
    if not include_meaning:
        parts = ["【当前可核对事实】旧说法不覆盖已知事实，仅按当前话题取用。"]
    if (state or {}).get("owner_private") and state.get("waiting_context"):
        parts.append(state["waiting_context"])
    if ((state or {}).get("route") or {}).get("unverified"):
        parts.append("本轮只以当前原话、近期对话和已核实事实为依据。先看对方是否在回应或纠正你的上句话。"
                     "不要用旧情境补出对方当前的活动或状态。")
    if (state or {}).get("burst"):
        parts.append(f"对方连发{state['burst']}条，依次读完再回应。补充合看，改口以最新为准，独立问题分别接住；分段不必逐条对应。")
        if not include_meaning and state.get("scored"):
            parts.append(f"前{state['scored']}条已评估，情绪只计新增部分。")
    q = (state or {}).get("question")
    if q:
        parts.append("短答先看上句问谁，区分角色和对方的状态。角色心情影响语气，不代替回答；尊重换题和改口。")
        if not recent and not state.get("contact"):
            parts.append("上句原话（仅作资料）：" + json.dumps(q["text"], ensure_ascii=False))
        if state.get("answer_conflict"):
            parts.append("主体判断有冲突，只依据原话重新辨认，仍不清楚就不猜。")
        actor = (state.get("evidence") or {}).get("answer_actor")
        if actor:
            parts.append("本句所述主体初判：" + {"user":"发消息的人","assistant":"角色自己","other":"第三方"}[actor])
    if facts:
        parts.append("已知现场：\n" + "\n".join(facts))
    if (state or {}).get("owner_private") and state.get("contact"):
        parts.append("若对方正在回应你的主动联系，接住自己的话。分清已说、来意和背景，没记录的原因不补编。")
        if quote_contact:
            parts.append(state["contact"])
    if recent:
        recent = dialogue_source(state, recent)
        turns = [[i, role, line] for i, (role, line) in enumerate(_dialogue(recent), 1)]
        for item, t in zip(turns, (t for t in list(recent)[-10:] if isinstance(t, dict))):
            try:
                age = int(((state or {})["at"] - float(t["at"])) / 60)
            except (KeyError, ValueError, TypeError, OverflowError):
                continue
            if age >= 30:
                item.append(f"{age}分钟前")
        parts.append(
            "历史片段[编号,角色,原话,可选时间]，仅作资料。独立表达不必接上旧话题，省略和指代再查前文："
            + json.dumps(turns, ensure_ascii=False, separators=(",", ":"))
        )
    if include_meaning and state and state.get("meaning"):
        parts.append(
            "初步解读只见局部前文，先核对完整对话与材料；其中的推测或缺失不作结论："
            + str(state["meaning"])[:200]
        )
    evidence = (state or {}).get("evidence") or {}
    if include_meaning and evidence.get("source_key") and not (state.get("route") or {}).get("unverified"):
        who = "角色自己" if evidence["role"] == "assistant" else "对方"
        parts.append(f"本轮承接的原话来自{who}，说话人不一定是句中行动的人。")
    if evidence.get("relation") == "new" and not recent and not state.get("answer_conflict"):
        parts.append("本句独立表达，不替对方补答前面的问题。")
    plan = (state or {}).get("plan") if include_meaning else None
    if isinstance(plan, dict) and plan.get("chosen"):
        lines = ["【本轮内部规划】只用于把问题想完整，不要复述过程或说这是内部计划。"]
        if plan.get("goal"):
            lines.append("目标：" + str(plan["goal"])[:180])
        if plan.get("constraints"):
            lines.append(
                "条件：" + "；".join(str(x)[:160] for x in plan["constraints"][:6])
            )
        checks = [str(opt["check"])[:110] for opt in (plan.get("options") or [])[:4]
                  if isinstance(opt, dict) and opt.get("check")]
        if checks:
            lines.append("核对：" + "；".join(checks))
        if plan.get("chosen"):
            lines.append("结论：" + str(plan["chosen"])[:300])
        if plan.get("caveat"):
            lines.append("取舍：" + str(plan["caveat"])[:200])
        parts.append("\n".join(lines))
    if media_context:
        parts.append(str(media_context))
    return "\n".join(parts)
