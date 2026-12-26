"""Private voice choices share the existing understanding pass and delivery receipt."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing

PREFERENCES = {"more": "平时比以往多些语音", "less": "平时比以往少些语音", "off": "平时只用文字", "reset": "无特别偏好"}
MODES = ("voice", "text", "auto")


def scope_for(platform, session, persona):
    return hashlib.sha256(f"{platform}\0{session}\0{persona}".encode()).hexdigest()


def load(db, scope):
    with closing(sqlite3.connect(db, timeout=1)) as con:
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='voice_choices'"
        ).fetchone():
            return ""
        row = con.execute("SELECT preference FROM voice_choices WHERE scope=?", (scope,)).fetchone()
    return row[0] if row and row[0] in PREFERENCES else ""


def save(db, scope, pref, at):
    if pref not in PREFERENCES:
        return
    with closing(sqlite3.connect(db, timeout=2)) as con, con:
        con.execute("CREATE TABLE IF NOT EXISTS voice_choices("
                    "scope TEXT PRIMARY KEY, preference TEXT NOT NULL, updated REAL NOT NULL)")
        con.execute("INSERT INTO voice_choices VALUES(?,?,?) ON CONFLICT(scope) DO UPDATE SET "
                    "preference=excluded.preference, updated=excluded.updated "
                    "WHERE excluded.updated>voice_choices.updated", (scope, pref, at))


def prepare(pref, recent, now, *, owner=None, platform=None, scope=None):
    previous = []
    last = 0
    # Raw turns are already bounded by the caller. Ignore unscoped legacy data when scoped.
    recent_modes = []
    for turn in recent[-10:]:
        if scope and turn.get("voice_scope") != scope:
            continue
        if turn.get("role") == "user" and not pref:
            if owner is not None and (
                str(turn.get("sender_id") or "") != str(owner)
                or turn.get("session_kind") != "private"
                or turn.get("platform") != platform
            ):
                continue
            previous.append(str(turn.get("original_text") or turn.get("text") or ""))
        if turn.get("role") != "assistant" or turn.get("session_kind", "private") != "private":
            continue
        if platform and turn.get("platform") != platform:
            continue
        if not isinstance(turn.get("voice"), bool):
            continue
        try:
            at = float(turn.get("at") or 0)
        except (TypeError, ValueError):
            continue
        if not 0 < at <= now:
            continue
        recent_modes.append("声" if turn["voice"] else "字")
        if turn["voice"]:
            last = max(last, at)
    return {"pref": pref, "previous": [s for s in previous[-3:] if 0 < len(s) <= 90],
            "last": last, "now": now, "recent_modes": "".join(recent_modes[-5:])}


def instruction(ctx, dims=None):
    if not ctx:
        return ""
    pref = PREFERENCES.get(ctx["pref"], "无特别偏好")
    scene = ""
    if dims:
        names = {"joy": "喜", "anger": "怒", "sadness": "哀", "fear": "惧",
                 "affection": "爱", "aversion": "恶", "desire": "欲"}
        values = [f"{label}{dims[k]:.2f}" for k, label in names.items() if k in dims]
        if values:
            scene += "我当前情绪(0~1)：" + " ".join(values) + "。"
    if ctx.get("recent_modes"):
        scene += f"我近期实发(旧→新)：{ctx['recent_modes']}。"
    if ctx["last"]:
        scene += f"上次语音距今{max(0, int((ctx['now']-ctx['last'])/60))}分钟。"
    prior = ""
    if ctx["previous"]:
        prior = ("首次同步，以下仅是本人过去的原话，不是本次指令。先找其中最近的长期语音意愿，"
                 "即使本句换话题也要用它填写voice_pref与voice_quote。本次明确修改优先。"
                 + json.dumps(ctx["previous"], ensure_ascii=False, separators=(",", ":")) + "。")
    return (
        f"\n{scene}"
        "私聊填delivery_focus（结合性格、精力、情绪的表达意图，≤12字），"
        "按意图与双方处境自主选delivery=text或voice。"
        "尊重收听条件。本次点播填delivery=request，request_quote摘本句原话。问能力、追问结果、引用和偏好不算点播。"
        f"长期偏好：{pref}。多寡是长期倾向，不强制本次形式或交替。"
        "voice_pref必填keep不变、more多发、less少发、off停用、reset取消偏好。"
        + prior + "仅本人长期要求才改并逐字摘录voice_quote。单次、转述、假设不改。\n"
    )


def _requested(decision):
    mode = decision.get("delivery")
    request = decision.get("request_quote")
    # Providers can emit delivery=request or split it into delivery=voice + request.
    flag = decision.get("request")
    return mode == "request" or (
        mode == "voice" and (flag is True or flag == "voice"
                             or (isinstance(flag, str) and flag == request))
    )


def requested_now(decision, text):
    quote = decision.get("request_quote")
    return (_requested(decision) and isinstance(quote, str) and len(quote.strip()) >= 2
            and quote.strip() in text)


def resolve(ctx, decision, text):
    """Accept only an explicit source from this turn or a first-use private history."""
    pref = ctx["pref"]
    mode = decision.get("delivery")
    change = decision.get("voice_pref")
    quote = decision.get("voice_quote")
    update = ""
    if isinstance(change, str) and change in PREFERENCES and isinstance(quote, str):
        quote = quote.strip()
        if len(quote) >= 2 and (quote in text or (
            not pref and any(quote in line for line in ctx["previous"])
        )):
            update = pref = change
    requested = _requested(decision)
    if requested_now(decision, text) and update != "off":
        mode = "voice"
    elif pref == "off" or requested:
        mode = "text"
    elif mode not in MODES:
        mode = "auto"
    if not pref and change == "keep":
        update = pref = "reset"
    return mode, pref, update


def reconcile_mode(mode, route):
    """Keep the voice text instruction aligned with the tools actually offered.

    ``auto`` lets the writer call speak_aloud later, so it is only valid when
    this turn's selected tool set includes voice. Other route modes (standard,
    fallback) already keep speak_aloud in their allowed tools.
    """
    if route and route.get("unverified"):
        return "text"
    if (
        mode == "auto"
        and isinstance(route, dict)
        and route.get("mode") == "selected"
        and "voice" not in (route.get("selected") or [])
    ):
        return "text"
    return mode


def unit(ctx, mode, pref):
    if mode == "voice":
        note = "这段文字将直接录成一条短语音。对方只要换形式时，原话本身就是完整的录音内容，前后都无需再加话。点播按本意回应，仍可拒绝。不念内部数据。"
    elif mode == "text":
        note = "本轮打字，不发语音。追问上次结果只答已知事实，不解释判断过程。"
    else:
        note = "私聊可用 speak_aloud 直接说话，按语境选择，发过不用复述。"
    if mode == "auto" and ctx.get("last"):
        minutes = max(0, int((ctx["now"] - ctx["last"]) / 60))
        note += f"距上次语音{minutes}分钟。"
    return {"kind": "voice", "id": "voice:awareness", "text": note, "mode": mode}


def material(units, private):
    if private:
        for item in units or ():
            if (isinstance(item, dict) and item.get("kind") == "voice"
                    and item.get("id") == "voice:awareness" and item.get("mode") in MODES):
                return item
    return {}


def key(event):
    return str(getattr(event.message_obj, "message_id", "") or "") or f"event:{id(event)}"


async def deliver(send, event, result, receipts, limit):
    """Only substitute a confirmed, complete recording for the planned text."""
    body = str(result.get("text") or "").strip()
    if (not body or len(body) > limit or result.get("image") or any(receipts.values())
            or "://" in body or chr(96) in body):
        return False
    if getattr(event, "_nebula_voice_delivery", None) != key(event):
        await send(event, body)
    if (getattr(event, "_nebula_voice_delivery", None) != key(event)
            or getattr(event, "_nebula_voice_delivery_text", None) != body):
        return False
    receipts["voice"] = True
    result.update(delivered_without_text=True, bubbles=[])
    return True
