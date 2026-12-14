"""Resolve only a unique, recent, explicitly named recall topic."""

from __future__ import annotations

import re

_ACK = {
    "嗯",
    "嗯嗯",
    "嗯呢",
    "好",
    "好的",
    "好呀",
    "好哦",
    "哦",
    "哦哦",
    "知道了",
    "明白了",
    "对",
    "是的",
    "对的",
    "哈哈",
    "哈哈哈",
    "等等",
    "等一下",
}


def resolve_recall(text, history, people=(), terms=(), now=0.0):
    """Resolve a pronoun without refreshing its original context timestamp.

    Args:
        text: Current user utterance.
        history: Actual prior user (text, timestamp) pairs from this session.
        people: Names backed by explicit private introductions.
        terms: Quoted terms from admitted memories.
        now: Current timestamp.

    Returns:
        Query and decision metadata. Generic events are left ambiguous.
    """
    text = str(text or "").strip()
    term_query = any(
        x in text
        for x in ("那个称呼", "那个词", "那三个字", "那个口头禅", "那句话", "这个称呼")
    )
    term_query = term_query or text.startswith("这个称呼")
    person_query = bool(re.search(r"^(?:他|她|那个人|那位|那个朋友)", text)) and any(
        x in text for x in ("以前", "之前", "当时", "怎么", "说过", "是谁", "叫什么")
    )
    vague = (
        term_query
        or person_query
        or bool(re.search(r"那个(?:事|东西)|那次(?:的事|经历)", text))
    )
    result = {
        "query": text,
        "vague": vague,
        "resolved": False,
        "kind": None,
        "reason": "direct",
    }
    if not vague:
        return result
    result["reason"] = "insufficient_context"
    pool = people if person_query else terms if term_query else ()
    _alias_re = "|".join(__import__("identity_who").self_names() + __import__("identity_who").owner_names() + ["你"])
    explicit_text = re.sub(r"^(?:" + _alias_re + r")[，,。.!！？\s]+", "", text)
    direct = {str(p) for p in pool if p and str(p) in explicit_text}
    direct = {p for p in direct if not any(p != q and p in q for q in direct)}
    if len(direct) == 1:
        result.update(vague=False, reason="explicit_anchor")
        return result
    for prior, timestamp in reversed(history):
        if timestamp > now or now - timestamp > 300:
            continue
        cleaned = re.sub(r"[\s，。！？、,.!?~…]+", "", str(prior or ""))
        if cleaned in _ACK:
            continue
        if any(x in str(prior) for x in ("那个称呼", "那个词", "那句话")) or re.match(
            r"^(?:他|她)(?:以前|之前|当时)", str(prior)
        ):
            continue
        anchors = sorted(
            {str(p) for p in pool if p and str(p) in str(prior)},
            key=lambda p: (-len(p), p),
        )
        # A name nested in a longer name is not a second person.
        anchors = [p for p in anchors if not any(p != q and p in q for q in anchors)]
        quoted = re.findall(r"[“\"‘]([^”\"’]{2,12})[”\"’]", str(prior))
        if term_query and len(set(quoted)) > 1:
            result["reason"] = "multiple_anchors"
            return result
        if person_query and len(anchors) == 1:
            anchor = re.escape(anchors[0])
            if re.search(
                rf"{anchor}(?:和|跟|、|还有|以及)[\u4e00-\u9fa5A-Za-z]{{2,6}}|[\u4e00-\u9fa5A-Za-z]{{2,6}}(?:和|跟|、|还有|以及){anchor}",
                str(prior),
            ):
                result["reason"] = "multiple_anchors"
                return result
        if len(anchors) == 1:
            result.update(
                query=anchors[0] + " " + text,
                resolved=True,
                kind="person" if person_query else "term",
                reason="unique_explicit_anchor",
            )
        elif len(anchors) > 1:
            result["reason"] = "multiple_anchors"
        else:
            result["reason"] = "topic_changed_or_no_anchor"
        return result
    return result
