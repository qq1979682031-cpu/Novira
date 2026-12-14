"""Persist the meaning of a pause independently of the character's own sleep."""

import hashlib
import json
import os
import time
import uuid

try:
    from . import paths
except ImportError:
    import paths


def _file(owner):
    key = hashlib.sha256(str(owner).encode()).hexdigest()[:24]
    return paths.PLUGIN_DATA_DIR / ("contact_" + key + ".json")


def read(owner):
    try:
        state = json.loads(_file(owner).read_text("utf8"))
        return state if isinstance(state, dict) else {}
    except (ValueError, OSError):
        return {}


def save(owner, state):
    dest = _file(owner)
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_suffix("." + uuid.uuid4().hex + ".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf8")
    os.replace(temp, dest)


def understand(owner, text, decision, now):
    """Only the current speaker's supported decision can change the pause."""
    state = read(owner)
    if now < state.get("seen", 0):
        return "unchanged"
    state["seen"] = now
    mode = decision.get("contact_state")
    evidence = decision.get("contact_quote")
    if (
        mode not in ("sleep", "away", "quiet", "back")
        or not isinstance(evidence, str)
        or not evidence.strip()
        or evidence not in text
    ):
        mode = "unchanged"
    if mode != "unchanged":
        state.update(mode=mode, since=now)
        try:
            minutes = max(0, min(1440, int(decision.get("pause_minutes") or 0)))
        except (TypeError, ValueError, OverflowError):
            minutes = 0
        state["until"] = (
            now + (minutes or (720 if mode == "sleep" else 120)) * 60
            if mode != "back"
            else 0
        )
        state["explicit_end"] = minutes > 0
    save(owner, state)
    return mode


def mode_of(owner, now):
    state = read(owner)
    return state.get("mode", "") if state.get("until", 0) > now else ""


def describe(owner, now):
    row = read(owner)
    mode = mode_of(owner, now)
    if mode == "sleep":
        return (
            "对方上次说要去睡觉，是否已经醒来未知。不要把休息讲成忙工作，也不必催回复。"
        )
    if mode == "quiet":
        return "对方明确需要安静，等对方回来。"
    if row.get("mode") == "back":
        return "对方已经回来，先前暂停已结束。"
    if row.get("mode") == "sleep":
        return "对方先前说要去睡觉，时间过去不代表已睡或已醒。"
    return "没有依据判断对方是否在睡觉。"


def marked(owner, reason, now):
    state = read(owner)
    state.update(last_out=now, last_kind=reason)
    save(owner, state)


def permits(owner, reason, now, last_user, asleep, min_gap, *, started=None):
    """Respect explicit reminders; suppress competing unattended openings."""
    if reason == "reminder":
        return True
    state = read(owner)
    last_user = max(last_user, state.get("seen", 0))
    if started is not None and last_user > started:
        return False
    mode = state.get("mode") if state.get("until", 0) > now else None
    if asleep or mode == "quiet":
        return False
    if mode == "sleep" and (reason != "wake" or state.get("explicit_end")):
        return False
    last = state.get("last_out", 0)
    if last and last >= last_user:
        if now - last < min_gap:
            return False
        if state.get("last_kind") in ("wake", "poke") and reason in (
            "wake",
            "poke",
            "follow",
            "miss",
            "ordinary",
        ):
            if now - last < 12 * 3600:
                return False
    return True
