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


GUIDE = (
    '必填前四项：{"anchor":"逐字抄最新原话核心片段","relation":"new","prior":"","needs_plan":false}。'
    "relation选new(独立或回忆旧事)、follow(承接)、correct(纠正)。follow须用prior逐字引用可见前文，不引本句。未提供前文、仅提起旧偏好或要查旧事填new，prior留空。"
    "仅比较方案、多约束或分步计算填needs_plan=true。"
)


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
