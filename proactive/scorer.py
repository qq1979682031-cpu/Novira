"""Evaluate whether a session is eligible for proactive contact.

Check availability, quotas and timing before computing the score and its explanation.
"""

from __future__ import annotations

import time
from typing import Any, Callable

# Fallback weights and limits for incomplete configurations.
DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "quiet_hours": "",
    "active_hours": "",
    "persona_active_hours": "09:00-03:30",
    "idle_min_minutes": 90,
    "idle_max_hours": 48,
    "daily_cap": 6,
    "per_session_cap": 2,
    "unanswered_limit": 2,
    "group_silence_minutes": 30,
    "min_affinity_stage": 1,
    "energy_min": 40,
    "night_factor": 0.85,
    "long_idle_minutes": 120,
    "long_idle_bonus": 20,
    "respect_night": True,
    "allow_group": False,
    "promise_nudge": True,
}

SCORE_THRESHOLD = 60.0

# Defaults for a newly encountered session.
SESSION_FIELDS: dict[str, Any] = {
    "last_at": 0,
    "unanswered": 0,
    "next_ok_at": 0,
    "muted_until": 0,
    "sent_today": 0,
    "day": "",
}


def in_spec(spec: str, now: float | None = None) -> bool:
    """Check a local time window, including overnight intervals.

    Args:
        spec: Time interval in HH:MM-HH:MM format.
        now: Optional timestamp.

    Returns:
        True inside the interval or when the specification is absent or invalid.
    """
    text = str(spec or "").strip()
    if not text or "-" not in text:
        return True
    try:
        left, right = text.split("-", 1)
        sh, sm = [int(x) for x in left.strip().split(":")]
        eh, em = [int(x) for x in right.strip().split(":")]
    except (ValueError, AttributeError):
        return True
    moment = time.localtime(now or time.time())
    current = moment.tm_hour * 60 + moment.tm_min
    start = sh * 60 + sm
    end = eh * 60 + em
    if start <= end:
        return start <= current < end
    return current >= start or current < end


def _cfg(cfg: dict[str, Any], key: str, default: Any = None) -> Any:
    value = cfg.get(key, None)
    if value is None:
        value = DEFAULTS.get(key, default)
    return value


def _cfg_int(cfg: dict[str, Any], key: str, default: int) -> int:
    try:
        return int(_cfg(cfg, key, default))
    except (TypeError, ValueError):
        return default


def _cfg_str(cfg: dict[str, Any], key: str, default: str = "") -> str:
    value = _cfg(cfg, key, default)
    return str(value) if value else default


def ensure_session(state: dict[str, Any]) -> dict[str, Any]:
    """Initialize missing fields without resetting counters.

    Args:
        state: Mutable session state.

    Returns:
        The supplied state with defaults filled in.
    """
    for key, value in SESSION_FIELDS.items():
        state.setdefault(key, value)
    return state


def roll_day(global_state: dict[str, Any], day_key: str) -> None:
    """跨天就清全局已发数。"""
    if global_state.get("day") != day_key:
        global_state["day"] = day_key
        global_state["sent_today"] = 0


def score(
    row: dict[str, Any],
    state: dict[str, Any],
    global_state: dict[str, Any],
    cfg: dict[str, Any],
    affinity_stage: int,
    night: dict[str, Any] | None,
    promise_warm: bool,
    now: float | None = None,
    rng: Callable[[float, float], float] | None = None,
) -> dict[str, Any]:
    """Evaluate a candidate and return the factors behind the decision.

    Args:
        row: Session identity, type and idle duration.
        state: Mutable session counters.
        global_state: Daily counters shared across sessions.
        cfg: Timing, quota and scoring settings.
        affinity_stage: Current familiarity level.
        night: Optional sleep and energy snapshot.
        promise_warm: Whether a conversation thread remains open.
        now: Optional evaluation timestamp.
        rng: Optional random source for reproducible tests.

    Returns:
        Eligibility, score, reason and contributing signals.
    """
    if rng is None:
        import random

        rng = random.uniform

    now = now if now is not None else time.time()
    session_id = str(row.get("session_id") or "")
    kind = str(row.get("session_kind") or "group")
    idle_seconds = int(row.get("idle_seconds") or 0)

    breakdown: dict[str, Any] = {"idle_seconds": idle_seconds, "kind": kind}
    signals: list[str] = []

    # ---- 硬否决
    if not session_id:
        return _result(False, "没有会话号", 0.0, signals, breakdown)
    if kind == "group" and not _cfg(cfg, "allow_group", False):
        return _result(False, "群聊默认不主动", 0.0, signals, breakdown)

    # 静音：手填优先；空则跟随精力作息（不再固定 01:00-08:00）
    try:
        from .quiet import effective_quiet, in_window as _in_quiet

        quiet_spec, quiet_source = effective_quiet(_cfg_str(cfg, "quiet_hours", ""))
        breakdown["quiet"] = {"spec": quiet_spec, "source": quiet_source}
        if _in_quiet(quiet_spec, now):
            return _result(False, "免打扰时段", 0.0, signals, breakdown)
    except Exception:
        # 静音模块出错时不静音，但记下来
        breakdown["quiet"] = {"error": True}

        # 活跃时段：
    # - 用户明确填了 → 按他的区间
    # - 留空 → 不再叠一份自动固定时钟。清醒与否交给静音窗口和精力判断，
    #   这样跨午夜的清醒时段（14:00 到次日 05:00）不会被切掉。
    explicit_active = _cfg_str(cfg, "active_hours", "")
    if explicit_active:
        if not in_spec(explicit_active, now):
            breakdown["active"] = {"spec": explicit_active, "source": "manual"}
            return _result(False, "不在活跃时段", 0.0, signals, breakdown)
        breakdown["active"] = {"spec": explicit_active, "source": "manual"}
    else:
        breakdown["active"] = {"spec": "", "source": "unrestricted"}

    if _cfg(cfg, "respect_night", True) and night is not None:
        mode = str(night.get("mode") or "")
        if mode in ("asleep", "waking"):
            return _result(False, "她在睡/刚醒", 0.0, signals, breakdown)
        try:
            energy = float(night.get("energy", 100.0))
        except (TypeError, ValueError):
            energy = 100.0
        breakdown["energy"] = energy
        if energy < _cfg_int(cfg, "energy_min", 40):
            return _result(False, "精力不够", 0.0, signals, breakdown)

    ensure_session(state)
    if int(state.get("muted_until", 0) or 0) > now:
        return _result(False, "这个会话被静音了", 0.0, signals, breakdown)
    if int(state.get("next_ok_at", 0) or 0) > now:
        return _result(False, "还在冷却", 0.0, signals, breakdown)

    # ---- 额度
    day_key = time.strftime("%Y-%m-%d", time.localtime(now))
    if state.get("day") != day_key:
        state["day"] = day_key
        state["sent_today"] = 0
    roll_day(global_state, day_key)
    # cap <= 0 表示不限量：该不该发交给分数、冷却、未回复和夜间来判断
    daily_cap = _cfg_int(cfg, "daily_cap", 6)
    if daily_cap > 0 and int(global_state.get("sent_today") or 0) >= daily_cap:
        return _result(False, "今天说够了", 0.0, signals, breakdown)
    session_cap = _cfg_int(cfg, "per_session_cap", 2)
    if session_cap > 0 and int(state.get("sent_today") or 0) >= session_cap:
        return _result(False, "这个会话今天说够了", 0.0, signals, breakdown)

    unanswered = int(state.get("unanswered") or 0)
    if unanswered >= _cfg_int(cfg, "unanswered_limit", 2):
        return _result(False, f"连续{unanswered}条没被回，先退避", 0.0, signals, breakdown)
    # Quiet conversations need progressively more room, even at high affinity.
    # Keep explicit reminders and configured hard limits independent.
    if kind == "private" and unanswered and not promise_warm and state.get("last_at"):
        gap = min(48, 6 * (2 ** min(unanswered - 1, 3)))
        elapsed = now - float(state["last_at"])
        if 0 <= elapsed < gap * 3600:
            return _result(False, f"没回{-20 * unanswered:+d}，距上次主动不足{gap}小时", 0.0, signals, breakdown)

    # ---- 打分
    total = 0.0
    idle_minutes = float(idle_seconds) / 60.0
    # 硬门槛：刚聊完没多久就不该再开口（不然门槛降了以后会刚说完又冒一句）。
    idle_need = _cfg_int(cfg, "idle_min_minutes", 90)
    if idle_minutes < idle_need:
        return _result(False, f"还没到空闲门槛（{idle_minutes:.0f}/{idle_need}分）", 0.0, signals, breakdown)
    idle_score = min(45.0, max(0.0, (idle_minutes - _cfg_int(cfg, "idle_min_minutes", 90)) * 0.25))
    if idle_score:
        total += idle_score
        signals.append(f"空闲{idle_minutes:.0f}分{idle_score:+.0f}")
    breakdown["idle_score"] = round(idle_score, 2)

    if kind == "private":
        stage = int(affinity_stage or 0)
        if stage < _cfg_int(cfg, "min_affinity_stage", 1):
            return _result(False, "还不够熟（好感度档位）", 0.0, signals, breakdown)
        if stage >= 4:
            total += 25.0
            signals.append("很熟了+25")
        elif stage >= 2:
            total += 15.0
            signals.append("认识+15")
        breakdown["affinity_stage"] = stage

    if unanswered:
        total -= 20.0 * unanswered
        signals.append(f"没回{-20 * unanswered:+.0f}")

    if kind == "group":
        group_silence = _cfg_int(cfg, "group_silence_minutes", 30) * 60
        if idle_seconds < group_silence:
            return _result(False, "群里刚热闹过", 0.0, signals, breakdown)
        total -= 10.0
        signals.append("群聊-10")

    # 等太久了本身就该推她一下：光靠"空闲"那一项，等到两小时也只有十分。
    long_idle = _cfg_int(cfg, "long_idle_minutes", 120)
    if idle_minutes >= long_idle:
        bonus = float(_cfg(cfg, "long_idle_bonus", 20) or 20)
        total += bonus
        signals.append(f"等超过{long_idle}分{bonus:+.0f}")
    hour = time.localtime(now).tm_hour
    night_factor = float(_cfg(cfg, "night_factor", 0.85) or 0.85)
    if 1 <= hour < 8 and night_factor < 1.0:
        total *= night_factor
        signals.append(f"深夜×{night_factor:g}")

    if promise_warm:
        total += 20.0
        signals.append("有没兑现的事+20")

    jitter = rng(-15.0, 15.0)
    total += jitter
    breakdown["jitter"] = round(jitter, 2)
    total = round(total, 1)
    breakdown["score"] = total
    # Use the configured threshold for the active mode.
    threshold = float(_cfg(cfg, "score_threshold", SCORE_THRESHOLD) or SCORE_THRESHOLD)
    breakdown["threshold"] = threshold

    return _result(total >= threshold, "、".join(signals) or "没信号", total, signals, breakdown)


def _result(
    eligible: bool, reason: str, value: float, signals: list[str], breakdown: dict[str, Any]
) -> dict[str, Any]:
    return {
        "eligible": bool(eligible),
        "reason": reason,
        "score": float(value),
        "signals": list(signals),
        "breakdown": dict(breakdown),
    }
