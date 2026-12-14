"""Read-path arbitration: group candidates before injection."""

from __future__ import annotations

KIND_PRIORITY = {
    "promise": 6,
    "relation": 5,
    "boundary": 5,
    "fact": 4,
    "event": 3,
    "pref": 2,
    "emotion": 1,
}


def primary_hits(semantic, keyword, core_ids, group):
    """Choose the primary candidates before expansion.

    Semantic has priority when it has passed its own threshold; otherwise the
    strongest keyword candidates are used. Explicit group ids are collapsed.
    """
    raw = [semantic[0]] if semantic else list(keyword[:2])
    return group([m for m in raw if m.get("id") not in core_ids])[:2]


def semantic_candidates(
    *,
    store,
    text_q,
    qdir,
    semantic_url,
    min_score,
    margin,
    explicit,
    semantic_ok,
    direction_ok,
    reference_blocked=None,
):
    """Build semantic candidates and apply threshold/margin abstention."""
    reference_blocked = list(reference_blocked or [])
    candidates = []
    raw_ids = []
    trace = []
    state_blocked = direction_blocked = below_threshold = 0
    if semantic_ok:
        seen = set()
        for item in store.semantic_search(text_q, semantic_url, 6):
            raw_ids.append(item["id"])
            decision = {"id": item["id"], "score": item.get("score"), "reason": "candidate"}
            trace.append(decision)
            if item["id"] in seen:
                decision["reason"] = "duplicate_retrieval_id"
                continue
            row = store.get(item["id"])
            if not row or row.get("status") != "active" or not store.injectable(item["id"]):
                decision["reason"] = "state_blocked"
                state_blocked += 1
                continue
            if not store.recall_eligible(row, text_q):
                decision["reason"] = "scope_blocked"
                reference_blocked.append(item["id"])
                continue
            ev = store.eval_of(item["id"]) or {}
            row = dict(row)
            row["semantic_score"] = item["score"]
            row["historical"] = ev.get("state") == "recovered"
            if not direction_ok(row, qdir):
                decision["reason"] = "direction_blocked"
                direction_blocked += 1
                continue
            candidates.append(row)
            if float(item["score"]) < min_score:
                below_threshold += 1
            seen.add(item["id"])
    candidates.sort(key=lambda x: x.get("semantic_score", 0), reverse=True)
    limit = min(min_score, 0.50) if explicit else min_score
    margin_value = None
    margin_abstain = False
    if len(candidates) >= 2 and float(candidates[0].get("semantic_score", 0)) >= limit:
        margin_value = float(candidates[0].get("semantic_score", 0)) - float(
            candidates[1].get("semantic_score", 0)
        )
        if margin_value < margin:
            candidates = []
            margin_abstain = True
    candidates = [x for x in candidates if float(x.get("semantic_score", 0)) >= limit]
    return {
        "candidates": candidates,
        "raw_ids": raw_ids,
        "trace": trace,
        "state_blocked": state_blocked,
        "direction_blocked": direction_blocked,
        "below_threshold": below_threshold,
        "reference_blocked": reference_blocked,
        "margin_value": margin_value,
        "margin_abstain": margin_abstain,
        "min": limit,
    }


def keyword_candidates(raw, *, keywords, explicit, floor, qdir, text_q, store, direction_ok):
    """Filter and cut off keyword candidates without touching storage."""
    state_blocked = [m["id"] for m in raw if not store.injectable(m["id"])]
    direction_blocked = [
        m["id"]
        for m in raw
        if store.injectable(m["id"]) and not direction_ok(m, qdir)
    ]
    candidates = [
        m
        for m in raw
        if (explicit or direction_ok(m, qdir))
        and store.injectable(m["id"])
        and store.recall_eligible(m, text_q)
        and (
            m.get("keyword_score", 1) >= floor
            or (len(keywords) == 1 and keywords[0] in (m.get("text") or ""))
        )
    ]
    before = len(candidates)
    if candidates:
        top = max(m.get("keyword_score", 0) for m in candidates)
        cutoff = max(floor, top * 0.7)
        candidates = [m for m in candidates if m.get("keyword_score", 0) >= cutoff]
    return {
        "candidates": candidates,
        "state_blocked": state_blocked,
        "direction_blocked": direction_blocked,
        "weak_blocked": before - len(candidates),
    }


def expand_hits(
    hits,
    *,
    store,
    core_ids,
    keywords,
    qdir,
    text_q,
    direction_ok,
    proactive,
    days,
    group,
):
    """Expand one or two primary hits with related or older candidates."""
    hits = list(hits)
    if hits:
        related = store.related([h["id"] for h in hits], limit=3)
        seen = {h["id"] for h in hits} | core_ids
        for item in related:
            if len(hits) >= 2:
                break
            if item["id"] in seen or not store.is_relevant(item, keywords):
                continue
            if not direction_ok(item, qdir) or not store.recall_eligible(item, text_q):
                continue
            if not store.injectable(item["id"]):
                continue
            hits.append(item)
            seen.add(item["id"])
    if proactive and len(hits) < 2:
        old = store.old_candidates(keywords, days, 1)
        seen_ids = {m["id"] for m in hits} | core_ids
        old = [m for m in old if m["id"] not in seen_ids]
        old = [
            m
            for m in old
            if direction_ok(m, qdir)
            and store.recall_eligible(store.get(m["id"]) or {}, text_q)
        ]
        if old:
            hits.extend(old[: 2 - len(hits)])
    return group([m for m in hits if store.injectable(m["id"])])[:2]


def representative_hits(hits):
    """Keep one representative per known event group."""
    groups = {}
    for item in hits or []:
        item = dict(item)
        key = item.get("group_id") or item.get("id")
        old = groups.get(key)
        if old is None:
            groups[key] = item
            continue
        old_score = (
            KIND_PRIORITY.get(old.get("kind"), 0),
            float(old.get("confidence") or 0),
            float(old.get("importance") or 0),
            len(str(old.get("text") or "")),
        )
        new_score = (
            KIND_PRIORITY.get(item.get("kind"), 0),
            float(item.get("confidence") or 0),
            float(item.get("importance") or 0),
            len(str(item.get("text") or "")),
        )
        if new_score > old_score:
            groups[key] = item
    return list(groups.values())
