"""Prepare stable personal preferences and relationships for the current conversation."""

from __future__ import annotations

from typing import Any

CATEGORIES = ("身份", "自我", "习惯", "关系", "喜好", "底线", "约定")
MAX_CHARS = 600


def build(store, limit: int = 8) -> str:
    """返回一段画像文本；拿不到就返回空串。"""
    try:
        con = store._conn()
    except Exception:
        return ""
    rows = []
    try:
        rows = con.execute(
            "SELECT id, text, category FROM memories "
            "WHERE status='active' AND category IN (%s) "
            "ORDER BY importance DESC, id DESC LIMIT ?"
            % ",".join("?" * len(CATEGORIES)),
            (*CATEGORIES, limit),
        ).fetchall()
    except Exception:
        rows = []
    finally:
        try:
            con.close()
        except Exception:
            pass
    if not rows:
        return ""

    lines: list[str] = []
    total = 0
    for row in rows:
        try:
            mid = int(row["id"])
            text = str(row["text"] or "").strip()
            category = str(row["category"] or "")
        except Exception:
            continue
        if not text:
            continue
        # 统一准入：画像里的每一条也要能过 injectable
        try:
            if not store.injectable(mid):
                continue
        except Exception:
            continue
        line = f"- [{category}] {text}"
        if total + len(line) > MAX_CHARS:
            break
        lines.append(line)
        total += len(line)
    return "\n".join(lines)

def build_items(store, limit: int = 8) -> list[dict[str, Any]]:
    """画像的结构化版本：每条带 id 和 category，交给上层统一准入/去重/打包。

    原来 build() 直接吐一段拼接好的文字，没有 ID，
    既进不了共同预算，也没法和相关记忆去重（同一条会出现两次）。
    """
    out: list[dict[str, Any]] = []
    try:
        con = store._conn()
    except Exception:
        return out
    try:
        rows = con.execute(
            "SELECT id, text, category FROM memories "
            "WHERE status='active' AND category IN (%s) "
            "ORDER BY importance DESC, id DESC LIMIT ?"
            % ",".join("?" * len(CATEGORIES)),
            (*CATEGORIES, limit),
        ).fetchall()
    except Exception:
        rows = []
    finally:
        try:
            con.close()
        except Exception:
            pass
    for row in rows:
        try:
            mid = int(row["id"])
            text = str(row["text"] or "").strip()
            category = str(row["category"] or "")
        except Exception:
            continue
        if not text:
            continue
        try:
            if not store.injectable(mid):
                continue
        except Exception:
            continue
        out.append({"id": mid, "text": text, "category": category})
    return out
