"""Parse explicit recall requests without requiring the model to guess."""

from __future__ import annotations

import re

RECALL_WORDS = (
    "记得",
    "还记得",
    "记不记得",
    "之前",
    "上次",
    "上回",
    "昨天",
    "前天",
    "说过",
    "提过",
    "约定",
    "记忆",
    "记录",
    "编号",
    "忘了",
    "忘记",
)

# Curated aliases only. Do not use a model to invent equivalences.
SYNONYMS = {
    "人机": ("AI", "像AI"),
    "AI": ("人机",),
    "机器人": ("AI",),
    "微信": ("WeChat", "平台"),
    "回怼": ("怼回去", "反驳"),
    "怼回去": ("回怼", "反驳"),
    "约定": ("说好", "规则"),
    "说好": ("约定",),
}

_ID_PATTERNS = (
    re.compile(r"(?:记忆|记录)\s*#?\s*(\d{1,6})"),
    re.compile(r"第\s*(\d{1,6})\s*条"),
    re.compile(r"#\s*(\d{1,6})"),
)


def parse_recall_query(text: str) -> dict:
    """Return explicit-recall intent, optional memory id, and safe aliases.

    Args:
        text: Actual user message.

    Returns:
        A dict with ``explicit``, ``memory_id``, and ``aliases``.
        This parser never queries the database or calls a model.
    """
    raw = str(text or "").strip()
    memory_id = None
    for pattern in _ID_PATTERNS:
        match = pattern.search(raw)
        if match:
            memory_id = int(match.group(1))
            break
    explicit = memory_id is not None or any(word in raw for word in RECALL_WORDS)
    date_offset = None
    if "前天" in raw:
        date_offset = -2
    elif "昨天" in raw:
        date_offset = -1
    elif "今天" in raw:
        date_offset = 0
    aliases: list[str] = []
    for needle, replacements in SYNONYMS.items():
        if needle in raw:
            aliases.extend(replacements)
    return {
        "explicit": explicit,
        "memory_id": memory_id,
        "aliases": list(dict.fromkeys(aliases)),
        "date_offset": date_offset,
    }


def expand_keywords(keywords: list[str], text: str) -> list[str]:
    """Add curated aliases without inventing new facts."""
    out = list(dict.fromkeys(str(x) for x in keywords if x))
    for alias in parse_recall_query(text)["aliases"]:
        if alias not in out:
            out.append(alias)
    return out
