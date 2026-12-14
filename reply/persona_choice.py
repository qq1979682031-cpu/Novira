"""Resolve the selected AstrBot persona and read its versioned prompt."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import sys as _sys
from pathlib import Path as _Path

_plugin_dir = str(_Path(__file__).resolve().parent)
while (
    not (_Path(_plugin_dir) / "paths.py").exists()
    and _plugin_dir != _Path(_plugin_dir).parent.as_posix()
):
    _parent = str(_Path(_plugin_dir).parent)
    if _parent == _plugin_dir:
        break
    _plugin_dir = _parent
if _plugin_dir not in _sys.path:
    _sys.path.insert(0, _plugin_dir)
import paths as _paths

PERSONA_DB = str(_paths.PERSONA_DB)
CHOICE_PATH = _paths.PERSONA_CHOICE


def _ro():
    return sqlite3.connect("file:%s?mode=ro" % PERSONA_DB, uri=True)


def list_personas() -> list[dict]:
    """AstrBot 里所有可用人格。"""
    try:
        con = _ro()
        try:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT persona_id, system_prompt, updated_at FROM personas ORDER BY id"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    out = []
    for row in rows:
        prompt = str(row["system_prompt"] or "")
        out.append(
            {
                "persona_id": row["persona_id"],
                "chars": len(prompt),
                "updated_at": str(row["updated_at"] or ""),
                "preview": prompt[:160],
            }
        )
    return out


def default_persona_id() -> str:
    """AstrBot 自带的默认人格：新装的人先用它，不至于一开口没有说话方式。"""
    try:
        con = _ro()
        try:
            row = con.execute(
                "SELECT persona_id FROM personas WHERE persona_id='default' LIMIT 1"
            ).fetchone()
            if row and row[0]:
                return str(row[0])
            row = con.execute(
                "SELECT persona_id FROM personas ORDER BY id LIMIT 1"
            ).fetchone()
            return str(row[0]) if row and row[0] else ""
        finally:
            con.close()
    except sqlite3.Error:
        return ""


def current_choice() -> str:
    try:
        data = json.loads(CHOICE_PATH.read_text(encoding="utf-8"))
        return str(data.get("persona_id") or "")
    except (OSError, ValueError):
        return ""


def set_choice(persona_id: str) -> bool:
    valid = {item["persona_id"] for item in list_personas()}
    if persona_id not in valid:
        return False
    CHOICE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CHOICE_PATH.write_text(
        json.dumps({"persona_id": persona_id}, ensure_ascii=False), encoding="utf-8"
    )
    return True


def system_prompt(persona_id: str = "") -> str:
    """指定人格的完整设定；不指定就用当前选择。"""
    target = persona_id or current_choice() or default_persona_id()
    if not target:
        return ""
    try:
        con = _ro()
        try:
            row = con.execute(
                "SELECT system_prompt FROM personas WHERE persona_id=?", (target,)
            ).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return ""
    return str(row[0] or "") if row else ""


_PROFILE_CACHE = {"id": "", "text": "", "loaded_at": 0.0, "hits": 0}


def load_profile(force: bool = False) -> str:
    """Read the selected source version before reusing its cached material.

    Args:
        force: Refresh even when the source text is unchanged.

    Returns:
        Current full persona, shared consistently by all import paths.
    """
    import time

    target = current_choice() or default_persona_id()
    text = system_prompt(target)
    cached = _PROFILE_CACHE
    if force or cached["id"] != target or cached["text"] != text:
        cached.update({"id": target, "text": text, "loaded_at": time.time()})
    else:
        cached["hits"] = int(cached.get("hits") or 0) + 1
    return text


def profile() -> str:
    """当前人设卡正文（她是怎样的人）。"""
    return load_profile()


JUDGE_HEAD = "你正在以这个角色判断下面的事（这是你的判定卡）：\n"


def judge_profile() -> str:
    """判断用的判定卡：人设卡载入时生成，人设变了才重建。"""
    body = profile().strip()
    if not body:
        return ""
    try:
        from . import understanding_profile as _up

        card = _up.cached(body)
        if card:
            return card
    except Exception:
        pass
    # Preserve all identity constraints until the generated card is available.
    return body
    # Compatibility code below is unreachable and retained for old references.
    for mark in ("## 性子", "## 是谁"):
        idx = body.find(mark)
        if idx >= 0:
            return body[idx : idx + 300]
    return body[:300]


def header() -> str:
    """给判断用的抬头：先她是谁，再判断。"""
    card = judge_profile().strip()
    if not card:
        return ""
    return JUDGE_HEAD + card + "\n"
