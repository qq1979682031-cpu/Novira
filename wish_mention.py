"""愿望办到了，她可以自然提一句——不是邀功，是记得。

只在"话题又碰到这件事"时才冒出来，而且一天最多提一次同一条。
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path


def _state_path() -> Path:
    return Path(__import__("paths").PLUGIN_DATA_DIR) / "wish_mention_state.json"


def _grams(s):
    s = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", str(s or ""))
    return {s[i:i + 2] for i in range(max(0, len(s) - 1))}


def _load_state() -> dict:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(data: dict) -> None:
    try:
        _state_path().parent.mkdir(parents=True, exist_ok=True)
        _state_path().write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def mention_unit(db: str, user_text: str, now: float | None = None) -> dict | None:
    """话题碰到"已经办到的愿望"时，给她一句可提可不提的提示。"""
    body = str(user_text or "").strip()
    if not body or len(body) < 3:
        return None
    mine = _grams(body)
    if not mine:
        return None
    moment = float(now or time.time())
    state = _load_state()

    try:
        with closing(sqlite3.connect(db)) as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT id, text, tags FROM memories JOIN wish_receipts w ON w.memory_id=memories.id "
                "AND w.summary=memories.text AND length(trim(w.quote))>0 WHERE status='active' "
                "AND category='愿望' ORDER BY id DESC LIMIT 20"
            ).fetchall()
    except sqlite3.Error:
        return None

    for row in rows:
        tags = str(row["tags"] or "")
        if "已实现" not in tags:
            continue
        other = _grams(row["text"])
        if not other:
            continue
        overlap = len(mine & other) / max(1, min(len(mine), len(other)))
        if overlap < 0.15:
            continue
        last = float(state.get(str(row["id"])) or 0)
        if moment - last < 86400:  # 同一条一天最多提一次
            continue
        state[str(row["id"])] = moment
        _save_state(state)
        return {
            "kind": "nudge",
            "id": "wish_fulfilled",
            "text": (
                "【本人曾报告实现的愿望】\n"
                "「%s」——仅按已核实的范围理解。要是话头正好碰到，可以自然带一句"
                "（“你还真买了”“那次你买了”），不用夸他、别邀功；"
                "没碰到就别硬提，也别拿这事跟他要东西。" % str(row["text"])[:60]
            ),
        }
    return None
