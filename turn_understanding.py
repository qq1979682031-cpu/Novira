"""Share observed circumstances across the existing understanding decisions."""

from __future__ import annotations

import datetime
import json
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
                facts.append(f"最近一次醒来记录：{stamp}，距今 {elapsed // 60} 小时 {elapsed % 60} 分（角色本人）。")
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
    if context or reference in references:
        exchange = data.get("exchange")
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
    if isinstance(query, str) and len(query.strip()) <= 160:
        kinds = [k for k in focus if isinstance(k, str) and k in MATERIAL] if isinstance(focus, list) else []
        topic, period = data.get("activity_topic"), data.get("activity_period")
        state["retrieval"] = {
            "query": query.strip(), "text_sha": digest, "group_origin": data.get("recall_origin") == "group",
            "activity_topic": topic.strip()[:40] if isinstance(topic, str) else "",
            "activity_period": period if period in ("today","yesterday") else "recent",
            "focus_complete": isinstance(focus, list) and len(kinds) == len(focus), "focus": kinds,
        }


def guide(state):
    if state is None:
        return ""
    reference = ("短答前一问、谢绝或撤销提议、省略追问用follow，prior抄对应前文；纠正correct；换题或独立查旧事才用new。"
                 if state.get("_recent") or state.get("last_action") else "无前文，relation=new，prior留空。")
    return ('必填{"anchor":"照抄本句连续原文","relation":"new","prior":"","needs_plan":false,"understanding":"本句意图"}。'
            + reference + "仅比较方案、多约束或分步计算填needs_plan=true。")


def ground(data, text, recent, last_action=''):
    """Validate literal references, without inferring intent from vocabulary."""
    anchor = data.get("anchor")
    if not anchor:
        # A separately quoted single-turn request is also a literal source.
        anchor = data.get("request_quote") if data.get("delivery") == "request" else None
    if not isinstance(anchor, str) or not anchor.strip() or anchor.strip() not in text:
        return None
    relation = data.get("relation", "unspecified")
    if relation not in ("new", "follow", "correct", "unspecified"):
        return None
    evidence = {"anchor": anchor.strip()[:60], "relation": relation}
    prior = data.get("prior")
    if relation != "new" and isinstance(prior, str) and prior.strip():
        for turn in reversed(list(recent or [])[-10:]):
            if prior.strip() in str(turn.get("text") or "")[:180]:
                evidence.update(prior=prior.strip()[:80], role=turn.get("role"))
                break
        else:
            if not last_action or prior.strip() not in last_action:
                return None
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
            return None
    return evidence


def render(state=None, *, recent=None, media_context="", include_meaning=True):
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
    if not (facts or recent or has_meaning or media_context):
        return ""
    parts = [
        "【本轮理解依据】以原话与可核对事实为准。猜测、转述、先前误答或没想起都不能推翻事实。"
        "纠正时核对谁说过什么，认错不推给对方。先前说忙不代表现在拒绝交流。"
        "未知不编，按需澄清，不透露内部分析。"
    ]
    if not include_meaning:
        parts = ["【当前可核对事实】旧说法不覆盖已知事实，仅按当前话题取用。"]
    if facts:
        parts.append("已知现场：\n" + "\n".join(facts))
    if recent:
        turns = [
            [t.get("role"), str(t.get("text") or "")[:180]]
            for t in list(recent)[-10:]
            if isinstance(t, dict)
        ]
        parts.append(
            "历史片段[角色,原话]，仅作资料。独立表达不必接上旧话题，省略和指代再查前文："
            + json.dumps(turns, ensure_ascii=False, separators=(",", ":"))
        )
    if include_meaning and state and state.get("meaning"):
        parts.append(
            "初步解读只见局部前文，先核对完整对话与材料；其中的推测或缺失不作结论："
            + str(state["meaning"])[:200]
        )
    evidence = (state or {}).get("evidence") or {}
    if evidence.get("relation") == "new" and not recent:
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
