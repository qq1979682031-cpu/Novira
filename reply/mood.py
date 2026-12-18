"""Shared mood cues for private replies, proactive contact and panel estimates."""

import math

if "." in __package__:
    from .. import affect_ledger as ledger
    from ..affect_cfg import speak_up_at
else:
    import affect_ledger as ledger
    from affect_cfg import speak_up_at


def _relative_strengths(dims):
    """Compare each axis with its own neutral value and range."""
    for name in ledger.DIMS:
        try:
            value = float((dims or {}).get(name))
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(value):
            base = float(ledger.BASELINE[name])
            span = max(1e-6, float(ledger.PROFILE[name][1]) - base)
            yield name, min(1.0, max(0.0, (value - base) / span))


def peak_strength(dims) -> float:
    """Return the strongest departure from the neutral state."""
    top = max((v for _, v in _relative_strengths(dims)), default=0.0)
    return top


def mood_text(dims, *, limit=1):
    """Render current disposition, without assigning a cause or scripting a reply."""
    ranked = sorted(_relative_strengths(dims), key=lambda pair: -pair[1])
    if limit not in (1, 3) or not ranked or ranked[0][1] < 0.10:
        return ""
    peak = ranked[0][1]
    tones = {
        "joy": "愉快",
        "anger": "恼火",
        "sadness": "低落",
        "fear": "不安",
        "affection": "想亲近",
        "aversion": "抗拒",
        "desire": "有期待",
    }
    cues = [
        ("明显" if strength >= 0.65 else "有点" if strength < 0.30 else "")
        + tones[name]
        for name, strength in ranked[:limit]
        if strength >= max(0.10, peak * 0.5)
    ]
    # Describe a disposition, never a trigger, target, line of dialogue or action.
    agency = ""
    if peak >= speak_up_at():
        agency = {
            "joy": "兴致好，说话可以轻快些，随兴接梗。",
            "anger": "耐心少些，可以有棱角或拒绝，分清在气谁，不迁怒。",
            "sadness": "兴致偏低，不必强打精神逗人。",
            "fear": "有顾虑可以迟疑，不凭空猜出危险。",
            "affection": "更愿意主动靠近、撒娇，想要什么直接说，也能拒绝。",
            "aversion": "不情愿的事可以拒绝，不必勉强答应。",
            "desire": "有自己想争取的事可以主动提。",
        }[ranked[0][0]]
    return (
        "【当下心境】"
        + "、".join(cues)
        + "。只影响口气和意愿，不是要讲的内容，也不能据此推测发生过什么。"
        + agency
    )
