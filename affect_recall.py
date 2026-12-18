"""心情会影响她想起什么。

人生气的时候更容易想起让他气的事，心里软的时候更容易想起暖的事。
这里只加"同调的记忆更容易被想起来"，不做压制——心情好也能想起难过的事，
那才是人。幅度小，只影响排序，不改内容。
"""

from __future__ import annotations

import sqlite3

DIM_KEYS = ("joy", "anger", "sadness", "fear", "affection", "aversion", "desire")
BASE = {
    "joy": 0.10,
    "anger": 0.03,
    "sadness": 0.03,
    "fear": 0.03,
    "affection": 0.20,
    "aversion": 0.03,
    "desire": 0.10,
}

# 哪些词让一条记忆带哪种味道
TONE_WORDS = {
    "anger": ("生气", "火", "吵", "烦", "讨厌", "骂", "不理", "冷战", "敷衍", "凶"),
    "aversion": ("抵触", "不想", "别扭", "拒绝", "烦人", "恶心", "受不了"),
    "sadness": ("难受", "哭", "委屈", "失落", "难过", "心沉", "舍不得", "怕"),
    "fear": ("怕", "不敢", "担心", "不安", "紧张", "慌"),
    "affection": ("抱", "亲", "软", "乖", "疼", "喜欢", "想他", "暖"),
    "joy": ("开心", "高兴", "笑", "好玩", "好玩儿", "挺好", "舒服"),
}


def config() -> dict:
    out = {"enabled": True, "strength": 1.0}
    try:
        import json as _j
        from pathlib import Path as _P

        raw = _j.loads(
            _P(__import__("paths").PLUGIN_DATA_DIR / "affect_recall.json").read_text(
                encoding="utf-8-sig"
            )
        )
        if isinstance(raw, dict):
            for k in out:
                if k in raw:
                    out[k] = raw[k]
    except Exception:
        pass
    return out


def _mood(db_path: str, *, scope_key: str) -> dict:
    """读她此刻的七情（相对基线高出多少）。"""
    from contextlib import closing
    from pathlib import Path

    if not scope_key:
        return {}
    out = {}
    try:
        with closing(
            sqlite3.connect(
                Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.35
            )
        ) as con:
            con.row_factory = sqlite3.Row
            row = con.execute(
                "SELECT joy,anger,sadness,fear,affection,aversion,desire "
                "FROM affect_current WHERE scope_key=? LIMIT 1",
                (scope_key,),
            ).fetchone()
        if not row:
            return out
        for key in DIM_KEYS:
            try:
                gap = float(row[key] or 0) - BASE[key]
            except (TypeError, ValueError):
                gap = 0.0
            if gap > 0.06:
                out[key] = gap
    except sqlite3.Error:
        return {}
    return out


def bias(text: str, mood: dict | None = None) -> float:
    """这条记忆此刻被想起来的机会倍数。1.0 = 不变。"""
    body = str(text or "")
    if not body or not mood:
        return 1.0
    cfg = config()
    if not cfg.get("enabled", True):
        return 1.0
    score = 0.0
    for dim, words in TONE_WORDS.items():
        strength = float(mood.get(dim) or 0)
        if strength <= 0.06:
            continue
        hits = sum(1 for w in words if w in body)
        if hits:
            score += min(strength, 0.8) * min(hits, 3) * 0.22
    if score <= 0:
        return 1.0
    factor = float(cfg.get("strength", 1.0) or 1.0)
    return round(min(1.6, 1.0 + score * factor), 3)


def mood_now(db_path: str, *, scope_key: str = "") -> dict:
    return _mood(db_path, scope_key=scope_key)
