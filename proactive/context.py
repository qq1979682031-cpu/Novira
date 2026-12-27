"""Scope ordinary contact to the destination, independently of the scoring policy."""


def owner_target(row, owner):
    dest = str(row.get("umo") or "")
    return bool(owner and dest.endswith(":FriendMessage:" + owner)
                and row.get("session_kind") == "private"
                and row.get("session_id") in (owner, dest))


def chat_lines(history, row, owner):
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
            lines.append(("- 对方：" if t["role"] == "user" else "- 我：") + body)
    return lines[-8:]


def instructions(private, limit):
    scene = "这是你们的私聊。" if private else "仅使用当前会话公开可说的内容，勿引用私人关系、称呼或私聊经历。"
    return (scene + "依据你的人设和眼下状态，判断现在是否想开口。沉默时长不代表对方有空。"
            "尊重对方想安静的意思。时机不对、只会重复或没想说的，只输出 [SKIP]。"
            "想说就自然地说，不催回复。只用有依据的经历，查过不等于做过，旧事不当作刚发生。"
            f"只输出消息本身，最多{limit}字。\n")


def message(value, limit):
    text = str(value or "").strip()
    return "" if "[SKIP]" in text.upper() else text[:limit]
