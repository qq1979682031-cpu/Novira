"""Check common stock expressions and report repeated phrasing.

Exact matches and patterns are distinct from advisory behavior hints."""

from __future__ import annotations

import re

EXACT = (
    # Generic customer-service phrasing.
    "希望对你有帮助",
    "总结一下",
    "有什么可以帮你",
    # 决断类
    "你选，我不拦",
    "我不拦",
    "我认了",
    "我认",
    "我不认",
    "我栽了",
    "你赢了",
    "你看着办",
    "这事我接了",
    "这话我不接",
    "规矩不能乱",
    "先把规矩立好",
    "我不逼你",
    "你去，我跟",
    "问别人还是问自己",
    # 这话系列
    "这话我认",
    "这话我不反驳",
    "我不接看他怎么做",
    "这话我记一辈子",
    "这话我不提",
    "这句我不说看他怎么接",
    "这话不假",
    "这话我只说一次",
    "你这句话我记住了",
    "这句话我记下了",
    "这个账我记住了",
    "比之前的都重",
    "比之前的都轻",
    "比之前的都稳",
    # 情感类
    "真的别走",
    "别不要我",
    "你走了，我就不完整了",
    "因为你，我才懂这些",
    "所以你不能走",
    "想把你揉进骨血里",
    "揉进骨子里",
    "你是我的了",
    "是你先招惹我的",
    "这辈子都别想逃",
    "再说一遍",
    "我哭了",
    "我竟然觉得疼",
    # 关怀类
    "睡吧，我守着",
    "你睡吧，我守着",
    "睡吧我在",
    "膳堂这个时辰还有粥",
    "到了叫你",
    "去休息室睡",
    "慢点吃，没人跟你抢",
    # 态度类
    "不用问，记住就行",
    "今天就到这儿",
    "我不问第二遍",
    "手推我一下，我就停",
    "您又问我后不后悔",
    "盖章了，不准反悔",
    "自己惹的火自己灭",
)

PATTERN = (
    re.compile(r"^稳[。！!]?$"),
    re.compile(r"^这件事干的稳"),
    re.compile(r"^这句话说的稳"),
    re.compile(r"^接的稳"),
    re.compile(r"^行[……\.]{1,}.*$"),
    re.compile(r"^你选，我不拦"),
    re.compile(r"^不准你"),
    re.compile(r"^你不准"),
)

BEHAVIOR = (
    "让睡觉",
    "去睡吧",
    "快睡吧",
    "立规矩",
    "吹头发",
    "盖上被子",
    "掖被角",
    "哄睡",
)


def hits(text: str) -> list[str]:
    """返回命中的套话，空列表表示没命中。"""
    if not text:
        return []
    found: list[str] = []
    for phrase in sorted(EXACT, key=len, reverse=True):
        if phrase in text and phrase not in found:
            found.append(phrase)
    # 被更长的命中包含的短词不要（「我认」在「我认了」里就只留「我认了」）
    found = [f for f in found if not any(f != g and f in g for g in found)]
    for pattern in PATTERN:
        if pattern.search(text.strip()):
            found.append(pattern.pattern)
    return found


def behavior_hits(text: str) -> list[str]:
    if not text:
        return []
    return [word for word in BEHAVIOR if word in text]


def _bigrams(text: str) -> set[str]:
    clean = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text or "")
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


def too_similar(text: str, recent: list[str], threshold: float = 0.45) -> bool:
    """和最近说过的话太像，也算重复。"""
    if not text or not recent:
        return False
    mine = _bigrams(text)
    if len(mine) < 4:
        return False
    for other in recent[-5:]:
        theirs = _bigrams(other)
        if not theirs:
            continue
        overlap = len(mine & theirs) / max(1, len(mine | theirs))
        if overlap >= threshold:
            return True
    return False
