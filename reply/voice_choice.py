"""Private voice choices share the existing understanding pass and delivery receipt."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing

PREFERENCES = {"more": "更喜欢听语音", "less": "希望少发语音", "off": "平时只用文字", "reset": "无特别偏好"}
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


def prepare(pref, recent, now, *, owner=None, platform=None):
    previous = []
    last = 0
    for turn in recent[-10:]:
        if turn.get("role") == "user" and not pref:
            if owner is not None and (
                str(turn.get("sender_id") or "") != str(owner)
                or turn.get("session_kind") != "private"
                or turn.get("platform") != platform
            ):
                continue
            previous.append(str(turn.get("original_text") or turn.get("text") or ""))
        if turn.get("role") == "assistant" and turn.get("voice") is True:
            try:
                last = max(last, float(turn.get("at") or 0))
            except (ValueError, TypeError):
                continue
    return {"pref": pref, "previous": [s for s in previous[-3:] if 0 < len(s) <= 90], "last": last, "now": now}


def instruction(ctx):
    if not ctx:
        return ""
    pref = PREFERENCES.get(ctx["pref"], "无特别偏好")
    gap = ""
    if ctx["last"]:
        gap = f"上次语音距今{max(0, int((ctx['now']-ctx['last'])/60))}分钟。"
    prior = ""
    if ctx["previous"]:
        prior = ("首次同步，以下仅是本人过去的原话，不是本次指令。先找其中最近的长期语音意愿，"
                 "即使本句换话题也要用它填写voice_pref与voice_quote。本次明确修改优先。"
                 + json.dumps(ctx["previous"], ensure_ascii=False, separators=(",", ":")) + "。")
    choice = (
        "delivery二选一：想让他听出语气、亲近打趣或分享心情选voice；适合阅读或刚说过想换文字选text。两者皆可时倾向voice。"
        if ctx["pref"] == "more" else "delivery选voice直接说、text打字、auto自由选。"
    )
    return (
        f"\n私聊语音偏好：{pref}。{gap}"
        "必填voice_pref选keep不变、more希望平时多听（含委婉请求增加频率）、less减少频率、off不再发、reset取消原偏好恢复随意。"
        + prior + "仅本人长期要求才改并逐字摘录voice_quote。单次、转述、假设不改。"
        "本次明确点播填delivery=request并摘录request_quote。否则"
        + choice + "本次意愿优先。不便听的场景未解除、需复制或长文选text。"
    )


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
    request = decision.get("request_quote")
    if (mode == "request" and isinstance(request, str) and len(request.strip()) >= 2
            and request in text and update != "off"):
        mode = "voice"
    elif pref == "off":
        mode = "text"
    elif mode not in MODES:
        mode = "auto"
    if not pref and change == "keep":
        update = pref = "reset"
    if mode == "auto" and pref == "less":
        mode = "text"
    return mode, pref, update


def unit(ctx, mode, pref):
    if mode == "voice":
        note = "把这条回复当作正在录的语音。对方想听你说某句话时，先亲口说出那句话，哪怕这只是配合他玩。想打趣可以接着说，也可以有自己的拒绝理由。只写录音内容。"
    elif mode == "text":
        note = "本轮用文字回复，不发语音。"
    else:
        note = "私聊可用 speak_aloud 直接说话，按语境选择，发过不用复述。"
    if pref in ("more", "less", "off") and mode != "text":
        note = "对方" + PREFERENCES[pref] + "。" + note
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
