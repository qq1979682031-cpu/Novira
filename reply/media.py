"""图片理解。

语音转文字 AstrBot 核心已经做了（`provider_stt_settings.enable=true`），不用重复。
图片描述只在群聊上下文里做，私聊得自己补——这里补的就是私聊这一块。

拿不到描述就返回空，绝不影响回复本身。
"""

from __future__ import annotations


def _plain_of(chain) -> str:
    try:
        from astrbot.api.message_components import Plain
    except Exception:
        return ""
    parts: list[str] = []
    for comp in chain or []:
        if isinstance(comp, Plain):
            parts.append(str(getattr(comp, "text", "") or ""))
    return "".join(parts).strip()


def extract_context(event) -> str:
    """Collect quotes and forwarded messages for direct provider calls."""
    try:
        from astrbot.api.message_components import Forward, Nodes, Reply
    except Exception:
        return ""

    notes: list[str] = []
    try:
        for comp in getattr(event.message_obj, "message", []) or []:
            if isinstance(comp, Reply):
                text = str(getattr(comp, "message_str", "") or "").strip()
                if not text:
                    text = _plain_of(getattr(comp, "chain", None))
                if text:
                    who = str(getattr(comp, "sender_nickname", "") or "")
                    notes.append(f"（他引用了{who or '一条消息'}：{text[:200]}）")
            elif isinstance(comp, (Forward, Nodes)):
                count = 0
                for node in getattr(comp, "nodes", None) or []:
                    count += 1
                if count:
                    notes.append(f"（他转来了一段聊天记录，共 {count} 条）")
                else:
                    notes.append("（他转来了一段聊天记录）")
    except Exception:
        return ""
    return " ".join(notes)


async def describe_images(
    provider, event, limit: int = 2, items_out: list | None = None
) -> str:
    """把这条消息里的图片变成一句中文描述。失败返回空串。"""
    try:
        from astrbot.api.message_components import Image
    except Exception:
        return ""

    refs: list[str] = []
    origins = {}
    try:
        try:
            from astrbot.api.message_components import Reply
        except ImportError:
            Reply = ()
        for comp in getattr(event.message_obj, "message", []) or []:
            parts = (
                [comp]
                if isinstance(comp, Image)
                else (getattr(comp, "chain", []) or [])
                if isinstance(comp, Reply)
                else []
            )
            for image in parts:
                if not isinstance(image, Image):
                    continue
                ref = getattr(image, "url", None) or getattr(image, "file", None)
                if ref:
                    refs.append(str(ref))
                    origins[str(ref)] = (
                        "received" if isinstance(comp, Image) else "quoted"
                    )
    except Exception:
        return ""
    if not refs:
        return ""

    import json
    import re

    notes: list[str] = []
    for ref in refs[:limit]:
        try:
            resp = await provider.text_chat(
                prompt=(
                    "如实识别图片内容、动作、文字和视觉用途。区分聊天表情、绘画作品、照片、截图；"
                    "卡通不一定是表情，绘画也可能用于表情。视觉外观不能证明是谁创作的。"
                    '只输出JSON：{"description":"不超过90字的客观描述",'
                    '"media_kind":"sticker/drawing/photo/screenshot/other/unknown",'
                    '"visible_text":"原样抄字或空"}'
                ),
                image_urls=[ref],
                contexts=[],
                system_prompt=(
                    "你只负责如实看图和抄字。看不清的地方就说看不清，不要补。"
                    "只按可见内容判断；来源由程序记录，不猜创作者。"
                ),
            )
            raw = str(getattr(resp, "completion_text", "") or "").strip()
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            try:
                detail = json.loads(match.group(0) if match else raw)
            except ValueError:
                detail = {"description": raw, "media_kind": "unknown"}
            text = str(detail.get("description") or "").strip()
            media_kind = detail.get("media_kind", "unknown")
            if media_kind not in (
                "sticker",
                "drawing",
                "photo",
                "screenshot",
                "other",
                "unknown",
            ):
                media_kind = "unknown"
            if items_out is not None:
                items_out.append(
                    {
                        "ref": ref,
                        "caption": "（对方发来图片：" + text[:120] + "）",
                        "media_kind": media_kind,
                        "origin": origins.get(ref, "received"),
                    }
                )
        except Exception:
            text = ""
        if text:
            notes.append(text[:120])

    if not notes:
        return ""
    return "（对方发来图片：" + "；".join(notes) + "）"
