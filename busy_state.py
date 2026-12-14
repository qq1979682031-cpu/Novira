"""我这边在忙：记录、查询、以及"别打扰"的开关。

为什么要有：主动消息和追问两套打分里都没有"他在忙"这一项，
只让她嘴上知道没用——后台照发。所以状态单独存，两套都读它。
"""

from __future__ import annotations

import json
import time

try:
    from . import paths as _paths
except ImportError:
    import paths as _paths

STATE_PATH = _paths.PLUGIN_DATA_DIR / "busy_state.json"
DEFAULT_MINUTES = 120


def _read() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(data: dict) -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8"
        )
    except OSError:
        pass


def set_busy(
    minutes: int = DEFAULT_MINUTES,
    reason: str = "",
    now: float | None = None,
    call_me: bool = False,
) -> dict:
    """开始忙：默认两小时，到点自动解除。

    call_me=True：他要求到点叫我，忙完那一刻要主动开口。
    """
    now = float(now or time.time())
    minutes = max(5, min(24 * 60, int(minutes or DEFAULT_MINUTES)))
    end = now + minutes * 60
    data = {
        "until": end,
        "reason": str(reason or "").strip()[:60],
        "set_at": now,
        "minutes": minutes,
        "call_at": end if call_me else 0,
        "called": False,
    }
    _write(data)
    return data


def due_call(now: float | None = None) -> dict | None:
    """该叫他了吗：到点了、还没叫过。"""
    now = float(now or time.time())
    data = _read()
    try:
        call_at = float(data.get("call_at") or 0)
    except (TypeError, ValueError):
        return None
    if not call_at or call_at > now or data.get("called"):
        return None
    return data


def mark_called() -> None:
    data = _read()
    if not data:
        return
    data["called"] = True
    data["call_at"] = 0
    _write(data)


def current(now: float | None = None) -> dict | None:
    """现在还在忙就返回 {'until','reason',...}，否则 None。"""
    now = float(now or time.time())
    data = _read()
    try:
        until = float(data.get("until") or 0)
    except (TypeError, ValueError):
        return None
    if until <= now:
        # 过期不等于可以抹掉：里面可能还有"到点叫我"那条记录，
        # 清掉它，铃就永远不会响。真正清空只走 clear()。
        return None
    return data


def is_busy(now: float | None = None) -> bool:
    return current(now) is not None


def clear() -> None:
    _write({})


def hint(now: float | None = None) -> str:
    """给她看的一句话：他此刻在忙，别拿琐事戳他。"""
    data = current(now)
    if not data:
        return ""
    until = time.strftime("%H:%M", time.localtime(float(data["until"])))
    reason = str(data.get("reason") or "").strip()
    tail = "（%s）" % reason if reason else ""
    return (
        "【他现在在忙%s，大概到 %s】"
        "这段时间他没空回你。你可以惦记，但别一会儿一句地追问；"
        "真有事说事，没事就让他忙完再说。" % (tail, until)
    )
