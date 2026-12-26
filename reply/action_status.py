"""Turn-local transport outcomes. Adapter success is not a read receipt."""
from __future__ import annotations

LABELS = {"voice": "语音", "draw": "绘图", "image": "图片", "file": "保存"}
STATES = {"idle": "未执行", "failed": "未成功", "unknown": "已尝试，发送结果未知",
          "accepted": "已从这边发出，未知对方是否看过或听过", "saved": "已保存"}
OPS = {"send_existing": "image", "send_meme": "image", "archive": "file",
       "save_meme": "file", "draw": "draw"}


def mark(event, kind, status):
    media = getattr(event, "_nebula_media", None)
    if media is None:
        media = {}
        event._nebula_media = media
    statuses = media.setdefault("delivery_states", {})
    if statuses.get(kind) != "accepted":
        statuses[kind] = status
    if status == "accepted":
        media.setdefault("receipts", {})[kind] = True


async def send(event, kind, transport, destination, chain):
    """Track the actual transport boundary, including cancellation mid-send."""
    mark(event, kind, "unknown")
    result = await transport(destination, chain)
    if result is True:
        mark(event, kind, "accepted")
    elif result is False:
        mark(event, kind, "failed")
    return result is True


def snapshot(media, route=None):
    result = dict(media.get("delivery_states") or {})
    for obj in media.get("outcomes") or []:
        kind = OPS.get(obj.get("op"))
        if kind and obj.get("ok") is False:
            result.setdefault(kind, "failed")
    for kind in LABELS:
        if (media.get("receipts") or {}).get(kind) is True:
            result[kind] = "saved" if kind == "file" else "accepted"
    if media.get("draw_attempted"):
        result.setdefault("draw", "unknown")
    route = route or {}
    if route.get("delivery") == "voice" or "speak_aloud" in route.get("calls", ()):
        result.setdefault("voice", "idle")
    return result


def explain(kinds, media):
    """Used only if the reply consisted entirely of unsupported action claims."""
    states = snapshot(media)
    lines = []
    for kind in kinds:
        status = states.get(kind, "idle")
        media.setdefault("delivery_states", {}).setdefault(kind, status)
        if status == "unknown":
            lines.append("试着画了，还不能确认发出来没有。" if kind == "draw"
                         else LABELS[kind] + "试着发了，还不知道发出去没有。")
        elif status == "failed":
            lines.append({"file": "没保存成功。", "draw": "这次没能把画发出去。"}.get(
                kind, LABELS[kind] + "没发出去。"))
        elif status == "idle":
            lines.append({"file": "这次还没保存。", "draw": "这次还没画。"}.get(
                kind, "这次没发" + LABELS[kind] + "。"))
    return "".join(lines)


def previous_states(recent, scope, disabled):
    """Only the immediately preceding reply in the same private scope is relevant."""
    if not scope or not recent:
        return {}
    last = recent[-1]
    if (last.get("role") != "assistant" or last.get("session_kind") != "private"
            or last.get("action_scope") != scope):
        return {}
    states = last.get("action_status")
    if not isinstance(states, dict):
        return {}
    module = {"voice": "voice", "image": "meme", "draw": "draw", "file": "meme"}
    return {k: v for k, v in states.items() if k in LABELS and module[k] not in disabled
            and isinstance(v, str) and v in STATES}


def previous(recent, scope, disabled):
    parts = [LABELS[k] + "：" + STATES[v] for k, v in previous_states(recent, scope, disabled).items()]
    return "上一轮实际操作（仅在追问时参考，不代表本轮已做）：" + "、".join(parts) if parts else ""
