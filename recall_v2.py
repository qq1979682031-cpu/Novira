"""Explicit recall path: direct ID and cue-based candidate arbitration."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

from .recall_entry import expand_keywords, parse_recall_query


def _fmt(memory):
    day = str(memory.get("_date") or memory.get("created_at") or "")[:10]
    prefix = f"{day} " if day else ""
    return f"#{memory['id']} [{memory.get('category')}] {prefix}{memory.get('text', '')}"


def _tags(row):
    raw = row.get("tags")
    if isinstance(raw, list):
        return {str(x) for x in raw if str(x).strip()}
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return set()
    return {str(x) for x in value if str(x).strip()} if isinstance(value, list) else set()


def _tokens(text):
    value = re.sub(r"\s+", "", str(text or ""))
    return {value[i : i + 2] for i in range(max(0, len(value) - 1))}


def _jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _same_event(a, b):
    if a.get("_date") and b.get("_date") and a["_date"] != b["_date"]:
        return False
    return _jaccard(a.get("_tags") or set(), b.get("_tags") or set()) >= 0.25 or _jaccard(
        a.get("_tokens") or set(), b.get("_tokens") or set()
    ) >= 0.45


def _groups(candidates):
    parent = list(range(len(candidates)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(candidates)):
        for j in range(i + 1, len(candidates)):
            same_group = (
                candidates[i].get("group_id")
                and candidates[i].get("group_id") == candidates[j].get("group_id")
            )
            if same_group or _same_event(candidates[i], candidates[j]):
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[rj] = ri
    grouped: dict[int, list[dict]] = {}
    for i, item in enumerate(candidates):
        grouped.setdefault(find(i), []).append(item)
    return list(grouped.values())


def explicit_units(store, text: str, keywords: list[str]) -> list[dict] | None:
    """Return units for explicit recall, or None for ordinary chat."""
    recall = parse_recall_query(text)
    if not recall["explicit"]:
        return None
    mid = recall.get("memory_id")
    if mid:
        row = store.get(mid)
        if not row:
            return [{"kind": "recall_hint", "id": "forced_memory_missing", "text": "【指定编号没有记录】\n没有找到这个编号的记忆。不要编造；明确说没找到。"}]
        if not store.injectable(mid):
            return [{"kind": "recall_hint", "id": "forced_memory_unavailable", "text": "【指定记忆当前不可用】\n库里有这条记录，但当前状态不能作为普通事实使用。说明有记录但不可用，不要复述其内容，也不要编造。"}]
        return [{"kind": "memory", "id": mid, "text": "【指定记忆】\n" + _fmt(row)}]

    terms = expand_keywords(list(keywords), text)
    seen: dict[int, dict] = {}
    for term in terms:
        for row in store.recall([term], 30):
            if not store.injectable(row["id"]):
                continue
            item = dict(row)
            full = store.get(row["id"]) or {}
            item["_date"] = str(full.get("created_at") or "")[:10]
            item["_tags"] = _tags(row)
            item["_tokens"] = _tokens(row.get("text"))
            item["_tag_hit"] = any(term and term in (row.get("tags") or "") for term in terms)
            item["_alias_hit"] = term in (row.get("tags") or "") or term in str(row.get("text") or "")
            old = seen.get(item["id"])
            if old is None or item.get("keyword_score", 0) > old.get("keyword_score", 0):
                seen[item["id"]] = item

    candidates = list(seen.values())
    offset = recall.get("date_offset")
    if offset is not None:
        target = (date.today() + timedelta(days=offset)).isoformat()
        dated = [c for c in candidates if c.get("_date") == target]
        if dated:
            candidates = dated

    def score(item):
        tag = 6 if item.get("_tag_hit") else 0
        alias = 2 if item.get("_alias_hit") else 0
        length = 1 if len(str(item.get("text") or "")) >= 60 else 0
        return (
            tag,
            alias,
            int(item.get("keyword_score") or 0),
            float(item.get("importance") or 0),
            length,
            int(item.get("id") or 0),
        )

    # Same-event records compete as one group; the representative is chosen
    # inside the group, not by whichever record happened to score first.
    groups = _groups(candidates)
    representatives = []
    for group in groups:
        group.sort(
            key=lambda x: (
                float(x.get("importance") or 0),
                len(str(x.get("text") or "")),
                int(x.get("id") or 0),
            ),
            reverse=True,
        )
        representatives.append(group[0])
    representatives.sort(key=score, reverse=True)
    if len(representatives) >= 2:
        first, second = score(representatives[0])[:-1], score(representatives[1])[:-1]
        if first == second:
            return [
                {
                    "kind": "recall_hint",
                    "id": "recall_ambiguous",
                    "text": (
                        "【有几条相近记忆，不能确定是哪条】\n"
                        "不要挑一条当成确定事实。说明“我这边有几条相近记录，"
                        "但不确定是哪次”，必要时问一个最小的确认问题。"
                    ),
                }
            ]
    selected = representatives[:1]
    if not selected:
        return [{"kind": "recall_hint", "id": "recall_not_found", "text": "【这次没检索到可用记忆】\n不要补造当时的话、日期或承诺。可以明确说没找到，或问一个最小的确认问题。"}]
    return [{"kind": "memory", "id": item["id"], "text": "【相关记忆·按当前线索召回】\n" + _fmt(item)} for item in selected]
