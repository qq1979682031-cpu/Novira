"""Use only already admitted memories. Never expand an event by matching words."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3


def annotate(db_path, items, event_frame):
    """Bind dated plans, supplements and corrections before the ordinary budget pass."""
    ids = [
        x["id"] for x in items if type(x.get("id")) is int and x.get("kind") == "memory"
    ]
    if not ids:
        return items
    placeholders = ",".join("?" for _ in ids)
    with closing(
        sqlite3.connect(
            Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.35
        )
    ) as db:
        rows = db.execute(
            f"""SELECT m.id,e.relation_type,e.relation_id,c.details
            FROM memories m JOIN memory_eval e ON e.memory_id=m.id
            JOIN memory_evidence_check c ON c.memory_id=m.id
            WHERE m.id IN ({placeholders}) AND m.status='active'
            AND m.category IN ('事件','里程碑') AND e.state IN ('active','recovered')""",
            ids,
        )
        facts = {}
        for mid, relation, parent, evidence in rows:
            try:
                data = json.loads(evidence)
            except (TypeError, ValueError):
                continue
            if (
                isinstance(data, dict)
                and data.get("quote_match") is True
                and not data.get("issues")
            ):
                facts[mid] = (relation, parent, data)
    out = []
    for item in items:
        mid = item.get("id")
        if mid not in facts:
            out.append(item)
            continue
        relation, parent, evidence = facts[mid]
        frame = event_frame(dict(text=item["text"], event_evidence=evidence))
        labels = []
        if frame["date"]:
            labels.append(str(frame["date"]))
        if frame["claim_status"] == "planned":
            labels.append("当时的计划，不能据此认定已完成")
        if parent in facts and parent != mid and relation in ("revision", "supplement"):
            labels.append(
                ("更正" if relation == "revision" else "补充") + f"记录{parent}"
            )
        if labels or any(
            p == mid and r in ("revision", "supplement") for r, p, _ in facts.values()
        ):
            # References are hints only; omitted parents never contribute text.
            item = {
                **item,
                "text": f"【记录{mid} {' · '.join(labels)}】" + item["text"],
            }
        out.append(item)
    return out
