"""复读守卫：她反复用同一句口头禅时，这轮换个说法。

"我在这儿呢""我陪着你"这种句子，一句是暖，连着四轮就是模板。
只认这些固定短句，不碰正常表达。
"""

from __future__ import annotations

STOCK = (
    "我在这儿",
    "我就在这儿",
    "我陪着你",
    "我陪着你呢",
    "陪着你待",
    "等你睡着",
    "睡熟",
    "我在这儿陪着",
    "我就在这儿待着",
    "我在这儿呢",
    "不出声了",
)


def repeated(text: str, recent_lines, window: int = 6) -> str:
    """这句里有没有"最近几轮刚说过"的口头禅。返回命中的那句，没有就空。"""
    body = str(text or "")
    if not body:
        return ""
    recent = " ".join(str(x or "") for x in list(recent_lines or [])[-window:])
    if not recent:
        return ""
    for phrase in STOCK:
        if phrase in body and phrase in recent:
            return phrase
    return ""
