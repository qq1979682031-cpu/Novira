"""Estimate familiarity from conversation history and an optional baseline."""

from __future__ import annotations

import json
import time
from pathlib import Path

try:
    from .. import paths
except ImportError:
    import paths

HISTORY = Path(paths.PLUGIN_DATA_DIR) / "history.json"
WINDOW_DAYS = 30


def _days_talked(session_id: str, now: float, path: Path | None = None) -> int:
    target = Path(path) if path else HISTORY
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    items = raw.get(str(session_id)) if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return 0
    cutoff = now - WINDOW_DAYS * 86400
    days: set[str] = set()
    for item in items:
        try:
            at = float(item.get("at") or 0)
        except (TypeError, ValueError):
            continue
        if at >= cutoff:
            days.add(time.strftime("%Y-%m-%d", time.localtime(at)))
    return len(days)


def stage_from_history(session_id: str, now: float | None = None) -> int:
    """0-5 档，按最近 30 天聊过几天估。"""
    now = now if now is not None else time.time()
    days = _days_talked(session_id, now)
    if days >= 20:
        return 5
    if days >= 12:
        return 4
    if days >= 6:
        return 3
    if days >= 2:
        return 2
    if days >= 1:
        return 1
    return 0


def merged_stage(base: int, session_id: str, now: float | None = None) -> int:
    """Combine historical and current familiarity levels.

    Args:
        base: Baseline level.
        session_id: Conversation key.
        now: Optional timestamp.

    Returns:
        The higher of the baseline and current levels.
    """
    try:
        return max(int(base or 0), stage_from_history(session_id, now))
    except Exception:
        return int(base or 0)
