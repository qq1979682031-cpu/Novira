"""Extract the role/user relationship from an AstrBot persona card.

No names are hardcoded here. The caller passes the active persona text.
"""

from __future__ import annotations

import re

PATTERNS = (
    ("父女", (r"你[^。；\n]{0,20}女儿", r"父亲[^。；\n]{0,20}女儿", r"女儿[^。；\n]{0,20}你")),
    ("父子", (r"你[^。；\n]{0,20}儿子", r"父亲[^。；\n]{0,20}儿子", r"儿子[^。；\n]{0,20}你")),
    ("母女", (r"妈妈[^。；\n]{0,20}女儿", r"母亲[^。；\n]{0,20}女儿", r"女儿[^。；\n]{0,20}妈妈")),
    ("母子", (r"妈妈[^。；\n]{0,20}儿子", r"母亲[^。；\n]{0,20}儿子", r"儿子[^。；\n]{0,20}妈妈")),
    ("夫妻", (r"夫妻", r"丈夫", r"妻子", r"老公", r"老婆")),
    ("情侣", (r"情侣", r"恋人", r"恋爱中", r"男朋友", r"女朋友", r"爱人")),
    ("姐妹", (r"姐姐[^。；\n]{0,20}妹妹", r"妹妹[^。；\n]{0,20}姐姐", r"姐妹")),
    ("兄弟", (r"哥哥[^。；\n]{0,20}弟弟", r"弟弟[^。；\n]{0,20}哥哥", r"兄弟")),
    ("姐弟", (r"姐姐[^。；\n]{0,20}弟弟", r"弟弟[^。；\n]{0,20}姐姐")),
    ("兄妹", (r"哥哥[^。；\n]{0,20}妹妹", r"妹妹[^。；\n]{0,20}哥哥")),
    # 「主人」这个词以前直接判成主仆关系——可人设卡里写的是
    # 「群里叫主人、私聊叫你」，那是群里的称呼规矩，不是他俩的关系。
    # 真要有主仆关系，得明写「主仆」两个字才算。
    ("主仆", (r"主仆",)),
    ("师徒", (r"师父", r"师傅", r"徒弟", r"师徒")),
    ("朋友", (r"朋友", r"好友", r"挚友", r"知己")),
)


def extract_relation(persona_text: str) -> dict:
    text = str(persona_text or "")
    if not text.strip():
        return {"label": "陪伴", "evidence": "", "confidence": 0.2}
    # 称呼规矩（「群里叫主人」「别在群里喊你」）不算关系描述
    text = re.sub(r"[^。；\n]*群[^。；\n]*[。；\n]?", "", text)

    for label, patterns in PATTERNS:
        for pattern in patterns:
            match = re.search(pattern, text)
            if not match:
                continue
            start = max(0, text.rfind("。", 0, match.start()) + 1)
            end = text.find("。", match.end())
            sentence = text[start : end + 1 if end >= 0 else len(text)].strip()
            return {
                "label": label,
                "evidence": sentence[:180],
                "confidence": 0.9 if "是" in sentence or "关系" in sentence else 0.7,
            }
    # 兜底：整张卡里只有「你」和她自己的名字/女儿，也算父女
    if "你" in text and ("女儿" in text or "宝" in text):
        start = text.find("你")
        end = text.find("。", start)
        sentence = text[max(0, start - 40) : end + 1 if end >= 0 else start + 80].strip()
        return {"label": "父女", "evidence": sentence[:180], "confidence": 0.7}

    return {"label": "陪伴", "evidence": "", "confidence": 0.3}
