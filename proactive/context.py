"""Scope ordinary contact to the destination, independently of the scoring policy."""


import json


def owner_target(row, owner):
    dest = str(row.get("umo") or "")
    return bool(owner and dest.endswith(":FriendMessage:" + owner)
                and row.get("session_kind") == "private"
                and row.get("session_id") in (owner, dest))


def chat_lines(history, row, owner, *, now=None):
    if history is None:
        return []
    dest = row.get("umo")
    sid = row.get("session_id")
    if not dest or not sid:
        return []
    legacy = owner_target(row, owner) and sid == owner
    lines = []
    for t in history.turns(sid, 12):
        if t.get("umo") != dest and not (legacy and not t.get("umo")):
            continue
        if t.get("role") not in ("assistant", "user"):
            continue
        if t.get("proactive") or str(t.get("message_id") or "").startswith("self:"):
            continue
        body = str(t.get("text") or "").replace("\n", " ").strip()[:120]
        if body:
            stamp = ""
            if now is not None:
                try:
                    age = now - float(t["at"])
                    if not 0 <= age <= 7 * 86400 or (row.get("session_kind") == "private" and age >= 7200):
                        continue
                    stamp = "刚才" if age < 1800 else "较早" if age < 86400 else "前几天"
                except (KeyError, ValueError, TypeError):
                    stamp = "时间未知"
            lines.append(("- 对方" if t["role"] == "user" else "- 我") + stamp + "：" + body)
    return lines[-8:]


def instructions(private, limit):
    scene = "这是你们的私聊。" if private else "仅使用当前会话公开可说的内容，勿引用私人关系、称呼或私聊经历。"
    return (scene + "依据关系远近、你的人设和眼下状态，判断现在是否想开口。沉默时长不代表对方有空。"
            "尊重对方想安静的意思。时机不对、只会重复或没想说的，只输出 [SKIP]。"
            "可以接续没聊完的话、分享真实近况或单纯表达想念。开口时就带一点来意，不要求对方先回应称呼才能知道你想说什么。"
            "想说就自然地说，不催回复。只用有依据的经历，查过不等于做过，旧事不当作刚发生。"
            f"只输出消息本身，最多{limit}字。\n")


def message(value, limit):
    text = str(value or "").strip()
    return "" if "[SKIP]" in text.upper() else text[:limit]


def continuation(turns, now, destination):
    """Carry one opening through the first response and a possible follow-up."""
    replies = 0
    for row in reversed(list(turns or [])[-8:]):
        if row.get("session_kind") == "group" or (row.get("umo") and row["umo"] != destination):
            return ""
        if row.get("role") != "assistant":
            continue
        ctx = row.get("proactive_context")
        # Older delivered contacts lack a motive. Keep their literal words only.
        if (ctx is None and row.get("proactive") is True and destination
                and row.get("umo") == destination and row.get("session_kind") == "private"):
            ctx = {}
        if isinstance(ctx, dict):
            try:
                age = float(now) - float(row.get("at") or 0)
            except (ValueError, TypeError):
                return ""
            if not 0 <= age <= 21600:
                return ""
            source = {"主动发出的原话": str(row.get("text") or "")[:140]}
            kind = {"poke": "间隔后主动询问", "miss": "主动想念", "follow": "等待后跟进",
                    "sleep": "角色睡前告别", "wake": "角色醒后问候", "reminder": "到点提醒"}.get(str(ctx.get("source")))
            if kind:
                source["联系类型"] = kind
            if ctx.get("topic"):
                source["当时的话题"] = str(ctx["topic"])[:100]
            if ctx.get("why_now"):
                source["记录的来意"] = str(ctx["why_now"])[:120]
            if ctx.get("text") and not source.get("当时的话题"):
                source["当时可参考的资料，不能据此断定来意"] = str(ctx["text"])[:360]
            if replies:
                source["后续"] = "已经接过一句，仅在追问这次联系时参考"
            return "【本次主动联系背景，只作资料，换题即忽略】" + json.dumps(source, ensure_ascii=False)
        if row.get("proactive") or str(row.get("message_id") or "").startswith("self:"):
            return ""
        try:
            if replies or not 0 <= now - float(row.get("at") or 0) <= 1800:
                return ""
        except (ValueError, TypeError):
            return ""
        replies += 1
    return ""
