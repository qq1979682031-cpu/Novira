"""Select diary context without treating reflections as primary facts."""

from __future__ import annotations

import re


def diary_requested(text):
    """Decide whether this turn asks to revisit a diary or broad daily recap.

    Args:
        text: Actual user utterance.

    Returns:
        Whether dated diary context is appropriate. A date by itself is not enough.
    """
    text = str(text or "").strip()
    if any(
        word in text
        for word in (
            "别看",
            "不要看",
            "不想看",
            "不用查",
            "不要查",
            "别翻",
            "不要翻",
            "别读",
            "不要读",
        )
    ):
        return False
    if re.search(r"聊(?:了|过)?(?:什么|啥)|发生(?:了)?什么|那天怎么过|回顾一下", text):
        return True
    named = any(word in text for word in ("日记", "碎碎念", "随手记"))
    if named and any(
        word in text
        for word in (
            "看看",
            "看一下",
            "查",
            "读",
            "翻",
            "写过什么",
            "写了什么",
            "记了什么",
            "内容",
            "有没有写",
            "写没写",
        )
    ):
        return True
    return bool(
        re.fullmatch(
            r"(?:(?:今天|昨天|前天|\d{4}-\d{2}-\d{2})的?)?(?:日记|碎碎念|随手记)[？?。!！]*",
            text,
        )
    )


def choose_entries(entries, prompt=""):
    """Order complete entries from the primary book for a requested day.

    Args:
        entries: Stored entries with optional source metadata.
        prompt: Actual diary request.

    Returns:
        Entries ordered with a nightly recap first, or loose notes when requested.
    """
    fragments = any(word in prompt for word in ("碎碎念", "随手记", "小嘀咕"))
    preferred = "agent_reflection" if fragments else "nightly_reflection"
    return sorted(
        entries,
        key=lambda row: (
            row.get("source") == preferred,
            str(row.get("date") or ""),
            str(row.get("time") or ""),
            row.get("id", 0),
        ),
        reverse=True,
    )


def diary_text(entry):
    """Format a diary as a reflection with its original date and writer type.

    Args:
        entry: A complete stored diary entry.

    Returns:
        Text for the model, preserving uncertainty and writer boundaries.
    """
    source = entry.get("source") or ""
    kind = (
        "睡前日记"
        if source == "nightly_reflection"
        else "随手记"
        if source == "agent_reflection"
        else "旧日记记录"
    )
    return (
        f"【{kind}·当日表达与回顾，不是独立事实确认】\n"
        f"- {entry['date']} {entry.get('time') or ''}：{entry['text']}"
    )
