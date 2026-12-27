"""Determine whether the current private conversation can end quietly."""

from __future__ import annotations

import asyncio
import json
import re

INSTRUCTION = (
    "结合人设与前文，确认回应的是哪句话。自然收尾、事情已完且不再回复也合适才选silence。"
    "提问求助、操作、重要确认、陪伴、托记、话题延续或转变选reply。"
    "短句、表情、晚安、谢谢本身不决定收尾，拿不准就回。"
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
