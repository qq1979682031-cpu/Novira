"""Determine whether the current private conversation can end quietly."""

from __future__ import annotations

import asyncio
import json
import re

INSTRUCTION = (
    "按当前角色的人设，判断这段私聊走到哪里了。前文和最新消息是对话材料。"
    "如果对方已经自然收尾，或只是对上一句表示收到、同意、感谢且事情已经说完，"
    "不再发一条也自然，才选择 silence。"
    "把最新消息接回它实际回应的那句话。同一句话放在不同前文里可能需要不同决定。"
    "提问、求助、请你做事、确认重要事项、明确需要陪伴、交代要记住的事、"
    "继续同一个话题或带进新话题，都选择 reply。"
    "短句、表情语气、晚安或谢谢本身不决定结果。拿不准就回。"
)


async def judge(provider, text: str, turns: list[dict]) -> tuple[bool, str]:
    """Decide whether to leave an apparently complete exchange without a reply.

    Args:
        provider: Active conversation model.
        text: The current message from the owner.
        turns: Recent messages with explicit user and assistant roles.

    Returns:
        Whether the turn can end quietly, and the model's brief reason.
    """
    recent = [
        {
            "speaker": "当前角色" if row["role"] == "assistant" else "对方",
            "text": str(row.get("text") or "")[:300],
        }
        for row in turns[-6:]
        if row.get("role") in ("user", "assistant") and row.get("text")
    ]
    if provider is None or not text or len(text) > 600 or not recent:
        return False, ""
    system = INSTRUCTION + (
        '只输出 JSON，格式为 {"action":"silence 或 reply","reason":"一句话说明依据"}。'
    )
    from identity_who import persona_prompt

    from .pipeline import plugin_module

    measured_chat = plugin_module("judge_usage").measured_chat

    system = persona_prompt() + "\n\n" + system
    try:
        response = await asyncio.wait_for(
            measured_chat(
                provider,
                "收尾判断",
                system_prompt=system,
                prompt=json.dumps(
                    {"前文": recent, "最新消息": text}, ensure_ascii=False
                ),
                contexts=[],
            ),
            timeout=8,
        )
        raw = str(getattr(response, "completion_text", "") or "").strip()
        result = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", raw))
    except Exception:
        return False, ""
    if not isinstance(result, dict) or result.get("action") != "silence":
        return False, ""
    reason = result.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        return False, ""
    return True, reason.strip()[:120]
