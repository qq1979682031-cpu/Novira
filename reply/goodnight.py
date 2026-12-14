"""Evaluate conversation endings and the associated quiet period."""

from __future__ import annotations

WORDS = (
    "晚安",
    "安安",
    "睡了",
    "睡啦",
    "要睡",
    "去睡",
    "先睡",
    "睡了",
    "困了",
    "困死",
    "撑不住",
    "眼皮",
    "关灯",
    "睡觉了",
    "睡吧",
    "眯一会",
    "躺下",
    "我下了",
    "下线",
    "拜拜",
)

# 出现这些就不是道晚安，是在问问题或者聊天
QUESTION_MARKS = (
    "？",
    "?",
    "吗",
    "呢",
    "多久",
    "几点",
    "什么时候",
    "为什么",
    "为啥",
    "怎么",
    "是不是",
    "有没有",
    "记不记得",
    "多少",
)

# 否定 / 睡不着，都不是要走
NEGATIONS = (
    "没睡",
    "不睡",
    "睡不着",
    "还没",
    "别睡",
    "不要睡",
    "不想睡",
)

# 一句话超过这个长度，只有告别词落在句尾才算（多数时候是句尾说的）
LONG_SENTENCE = 20
TAIL_WINDOW = 12

# 说的是"睡了多久/睡了好久/刚醒"——在聊已经睡完的事，不是要走
PAST_MARKS = (
    "刚醒",
    "醒了",
    "睡醒",
    "睡了好久",
    "睡了很久",
    "睡了多久",
    "睡够",
    "睡得好",
    "睡的好",
    "睡到",
    "起床",
)

DEFAULT_MUTE_HOURS = 8


def _llm_is_leaving(body: str) -> bool | None:
    """让模型判断：这句是他要去睡，还是在问她。判不了返回 None。"""
    try:
        import json as _json
        from pathlib import Path as _P

        try:
            import httpx
        except ImportError:  # pragma: no cover
            from ..soft_deps import Missing as _Missing

            httpx = _Missing("httpx")

        cfg = _json.loads(
            _P(str(__import__("model_source").config_path())).read_text(
                encoding="utf-8-sig"
            )
        )
        src = __import__("model_source").records()[0]
        prov = __import__("model_source").records()[1]
        url = (src.get("api_base") or "https://api.deepseek.com/v1").rstrip("/")
        prompt = (
            "下面这句话是你对女儿说的。他是在告诉她自己要去睡了，还是在问她睡没睡/什么时候睡？\n"
            "句子：%s\n"
            '只输出 JSON：{"i": "leaving" 或 "asking" 或 "unclear"}' % body[:120]
        )
        r = httpx.post(
            url + "/chat/completions",
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + src["key"][0],
            },
            json={
                "model": prov.get("model") or "deepseek-chat",
                "temperature": 0,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
            },
            timeout=20,
            trust_env=False,
        )
        r.raise_for_status()
        verdict = str(
            _json.loads(r.json()["choices"][0]["message"]["content"]).get("i") or ""
        )
        if verdict == "leaving":
            return True
        if verdict == "asking":
            return False
        return None
    except Exception:
        return None


def is_goodnight(text: str) -> bool:
    body = str(text or "").strip()
    if not body:
        return False
    if any(mark in body for mark in QUESTION_MARKS):
        return False
    if any(word in body for word in NEGATIONS):
        return False
    if any(mark in body for mark in PAST_MARKS):
        return False

    hits = [word for word in WORDS if word in body]
    if not hits:
        return False

    # ① 看主语：睡这个词前面出现"你"，且没有"我/你"，就是在问她
    pos = min(body.find(w) for w in hits)
    head = body[:pos]
    has_you = ("你" in head) or ("妳" in head)
    has_me = any(w in head for w in ("我", "俺", "爸"))
    if has_you and not has_me:
        return False

    # 光秃秃一个告别词（「安安。」「睡啦。」）就是走
    import re as _re2

    _core = _re2.sub(r"[。！!～~…,.、\s]", "", body)
    if _core in WORDS:
        return True

    # ② 两句告别词叠着说，基本是走
    if len(hits) >= 2 and len(body) <= LONG_SENTENCE:
        return True

    # ③ 只认句尾或短句里的告别词；判不了就不算——宁可少静音，
    # 也不要再把她主动找话的路堵住。
    word = hits[0]
    if len(body) <= LONG_SENTENCE:
        return True
    return body.rfind(word) >= len(body) - TAIL_WINDOW
    # ④ 判不了：按原来的长度规则来，但默认不算告别（别再乱静音）
    word = hits[0]
    if len(body) <= LONG_SENTENCE:
        return False
    return False


def mute_until(now: float, hours: float = DEFAULT_MUTE_HOURS) -> int:
    return int(now + max(1.0, float(hours)) * 3600)
