"""Track sleep transitions, greeting windows and sleep-time reply decisions."""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import random
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

DDL = """
CREATE TABLE IF NOT EXISTS sleep_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    kind TEXT NOT NULL,
    day TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS sleep_log_kind_at ON sleep_log(kind, at);
"""

SLEEP = "sleep"
WAKE = "wake"
SILENT = "silent"
REPLY = "reply"
POKE = "poke"
WAKE_MSG = "wake_msg"
SLEEP_MSG = "sleep_msg"

# 睡着时不回的概率：按"离刚睡下多久"分三档。
# 要求是"不要太高也不要太低"，所以基准落在 0.15~0.40，
# 不写死某一个数，也不写死 50%。
P_SOON = 0.40      # 刚睡下 2 小时内：最不容易被叫醒
P_MID = 0.30       # 中间那几小时
P_NEAR = 0.15      # 快起床了：浅睡，容易应
DECAY = 0.5        # 每被连续戳一次，概率乘这个
MAX_SILENT_STREAK = 2  # 连续不回两次之后，第三次必须回

# 睡前提前多久说（默认，可在面板改）
SLEEP_NOTICE_MINUTES = 30

# 这些都放面板里改：plugin_data/rhythm_config.json
DEFAULTS = {
    "wake_greeting_enabled": True,
    "sleep_greeting_enabled": True,
    "sleep_notice_minutes": 30,
    # 睡前/睡醒那两句不卡整点：每天在设定范围内随机挪几分钟
    "greeting_jitter_minutes": 10,
    "wake_greeting_jitter_minutes": 10,
    "sleep_silence_enabled": True,
    "poke_enabled": True,
    "poke_after_hours": 8,
    "poke_min_gap_minutes": 60,
    # 睡满这么多小时，他一说话就算她醒了（她不再硬等钟点）
    "wake_on_message_hours": 5.0,
    # 醒是醒了，但仍留着"还没醒透"的概率不回（0 = 一定回）
    "wake_residual_silence": 0.10,
    # 睡着时"装作没看见"的三个概率（面板「精力」里可调）
    "p_silent_soon": 0.40,
    "p_silent_mid": 0.30,
    "p_silent_near": 0.15,
    "p_silent_decay": 0.5,
    "silent_max_streak": 2,
    # 概率的上下限原来写死 0.05~0.6，等于面板填 0.9 也没用
    "p_silent_floor": 0.05,
    "p_silent_cap": 0.60,
}


def _cfg_path():
    """面板和这里必须是同一个文件：统一走 conf_path。"""
    try:
        try:
            from .conf_path import conf_file
        except ImportError:
            from conf_path import conf_file

        return conf_file("rhythm_config.json")
    except Exception:
        return Path(__file__).resolve().parent.parent.parent / "plugin_data" / __import__("paths").PLUGIN_NAME / "rhythm_config.json"


def settings() -> dict:
    """面板上那几个旋钮。文件不存在就用默认值。"""
    out = dict(DEFAULTS)
    try:
        raw = json.loads(_cfg_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return out
    if isinstance(raw, dict):
        for key in DEFAULTS:
            if key in raw:
                out[key] = raw[key]
    return out


def save_settings(patch: dict) -> dict:
    """面板保存用：只认已知的键。"""
    data = settings()
    for key, value in (patch or {}).items():
        if key in DEFAULTS:
            data[key] = value
    try:
        path = _cfg_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
    except OSError:
        pass
    return data


def _con(db) -> sqlite3.Connection:
    con = sqlite3.connect(db, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def _day(ts: float) -> str:
    return datetime.datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d")


def ensure(db: str) -> None:
    if not db:
        return
    try:
        with closing(_con(db)) as con, con:
            con.executescript(DDL)
    except sqlite3.Error:
        pass


def _last(db: str, kind: str) -> dict | None:
    try:
        with closing(_con(db)) as con:
            row = con.execute(
                "SELECT * FROM sleep_log WHERE kind=? ORDER BY at DESC LIMIT 1", (kind,)
            ).fetchone()
            return dict(row) if row else None
    except sqlite3.Error:
        return None


def _add(db: str, now: float, kind: str, note: str = "") -> None:
    try:
        with closing(_con(db)) as con, con:
            con.executescript(DDL)
            con.execute(
                "INSERT INTO sleep_log(at,kind,day,note) VALUES(?,?,?,?)",
                (float(now), kind, _day(now), note[:200]),
            )
    except sqlite3.Error:
        pass


def _now_mode(now: float) -> str:
    """现在她是什么状态：asleep / sleepy / awake……"""
    try:
        from energy import model as _energy

        value = float(_energy.read(now).get("value") or 0.0)
        return str(_energy.state_mode(value, now))
    except Exception:  # noqa: BLE001
        return ""


def _last_state(db: str) -> dict | None:
    """最近一次"睡着/清醒"的记录（两种取最近的那条）。

    以前这里写成 `_last(db, SLEEP) or _last(db, WAKE)`，于是只要曾经记过一条
    sleep（比如启动基线正好在睡），它永远被选中，后面每次比对都判成"刚醒"，
    一天能塞进去几百条 wake。表里那些一分钟一条的记录就是这么来的。
    """
    try:
        with closing(_con(db)) as con:
            con.executescript(DDL)
            row = con.execute(
                "SELECT * FROM sleep_log WHERE kind IN (?,?) ORDER BY at DESC, id DESC LIMIT 1",
                (SLEEP, WAKE),
            ).fetchone()
            return dict(row) if row else None
    except sqlite3.Error:
        return None


def observe(db: str, now: float | None = None) -> dict | None:
    """比对"上次记的状态"和"现在"，翻了就落一行。返回这次翻出来的事件。

    第一次运行只记基线，不当作"刚醒"，免得启动就冒一句"我醒啦"。
    """
    if not db:
        return None
    now = float(now or time.time())
    mode = _now_mode(now)
    if not mode:
        return None
    asleep = mode == "asleep"
    last = _last_state(db)
    if last is None:
        # 基线：只记当前状态，不发消息
        _add(db, now, SLEEP if asleep else WAKE, "baseline")
        return None
    was_asleep = str(last.get("kind")) == SLEEP
    if was_asleep == asleep:
        return None
    kind = SLEEP if asleep else WAKE
    if not asleep and _late_observation(now):
        # The process missed the transition. Do not invent a wake time or sleep duration.
        _add(db, now, WAKE, "baseline")
        return None
    _add(db, now, kind, "observed")
    return {"kind": kind, "at": now}


def text_for_prompt(db: str, now: float | None = None) -> str:
    """给她自己看的一行作息。没有记录就返回空，不编。"""
    if not db:
        return ""
    now = float(now or time.time())
    wake = _last(db, WAKE)
    sleep = _last(db, SLEEP)
    parts = []
    for row, label in ((wake, "醒"), (sleep, "睡下")):
        if not row:
            continue
        if str(row.get("note")) == "baseline":
            # 基线只是"启动时她是什么状态"，不是真的睡下时刻，不能拿来当作息说
            continue
        at = float(row.get("at") or 0)
        if not at:
            continue
        stamp = datetime.datetime.fromtimestamp(at)
        gap = now - at
        if stamp.strftime("%Y-%m-%d") == _day(now):
            when = "今天 " + stamp.strftime("%H:%M")
        elif gap < 86400 * 2:
            when = "昨天 " + stamp.strftime("%H:%M")
        else:
            continue
        parts.append("%s %s" % (when, label))
    if not parts:
        return ""
    return "（我自己的作息：%s）" % "；".join(parts)


# ------------------------------------------------------------------ 醒 / 睡 提示
def _daily_offset(kind: str, now: float, span) -> int:
    """今天这一句往前/往后挪几分钟。同一天同一个值，不会每分钟重掷。"""
    try:
        span = int(float(span))
    except (TypeError, ValueError):
        span = 0
    if span <= 0:
        return 0
    day = datetime.datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    digest = hashlib.sha256(("%s:%s" % (day, kind)).encode("utf-8")).hexdigest()
    return (int(digest[:8], 16) % (span * 2 + 1)) - span


# One opening per observed wake. A restart or a new user message cannot reopen it.
WAKE_WINDOW = 30 * 60


def _late_observation(now):
    try:
        from energy import model
        scheduled = model._last_wake_ts(now)
    except (ImportError, ValueError, AttributeError):
        return False
    return scheduled is not None and now - scheduled >= WAKE_WINDOW


def wake_status(db, now, owner="", *, last_input=0, last_out=0):
    from pathlib import Path
    if not db or not Path(db).is_file():
        return "unknown"
    try:
        with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro",
                                     uri=True, timeout=0.1)) as con:
            event = con.execute(
                "SELECT at,kind,note FROM sleep_log WHERE kind IN (?,?) AND at<=? "
                "ORDER BY at DESC,id DESC LIMIT 1", (SLEEP, WAKE, now)).fetchone()
            if not event or event[1] != WAKE or event[2] == "baseline":
                return "no_wake"
            at = event[0]
            row = con.execute(
                "SELECT kind FROM sleep_log WHERE at BETWEEN ? AND ? "
                "AND kind IN (?,?,?) ORDER BY at LIMIT 1",
                (at, now, WAKE_MSG, POKE, "wake_declined")).fetchone()
            if row:
                return {WAKE_MSG: "greeted", POKE: "opened", "wake_declined": "declined"}[row[0]]
            if max(last_input, last_out) >= at:
                return "talked"
            if owner and con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_archive'").fetchone():
                if con.execute(
                    "SELECT 1 FROM chat_archive WHERE session_id=? AND session_kind IN ('private','') "
                    "AND role IN ('user','assistant') AND at BETWEEN ? AND ? LIMIT 1",
                    (str(owner), at, now)).fetchone():
                    return "talked"
            if con.execute("SELECT 1 FROM sleep_log WHERE kind=? AND day=? AND at<=? LIMIT 1",
                           (WAKE_MSG, _day(now), now)).fetchone():
                return "greeted"
    except sqlite3.Error:
        return "unknown"
    delay = abs(_daily_offset("wake", at, settings().get("wake_greeting_jitter_minutes", 10))) * 60
    if _day(at) != _day(now) or now - at >= delay + WAKE_WINDOW or _late_observation(at):
        return "expired"
    return "waiting" if now - at < delay else "ready"


def already_talking_since_wake(db, now, owner=""):
    return wake_status(db, now, owner) in ("talked", "opened", "greeted")


def want_wake_greeting(db, now, owner=""):
    return wake_status(db, now, owner) == "ready"


def upcoming_rest(now, hours):
    """Describe the planned interval with both dates, including overnight sleep."""
    start_hour, end_hour = hours
    if not (0 <= start_hour < 24 and 0 <= end_hour < 24) or start_hour == end_hour:
        return ""
    current = datetime.datetime.fromtimestamp(now)
    start = current.replace(hour=start_hour, minute=0, second=0, microsecond=0)
    if start < current:
        start += datetime.timedelta(days=1)
    end = start.replace(hour=end_hour)
    if end <= start:
        end += datetime.timedelta(days=1)
    return f"你计划在 {start:%m-%d %H:%M} 入睡，预计 {end:%m-%d %H:%M} 起床。"


_CLOCK = r"(?:(?:\d{1,2}|[零〇一二两三四五六七八九十]{1,3})[点时點]|[0-2]?\d[:：]\d{2})"
_MEET = r"(?:再?见[面啦了哦呀～~。！!，, ]*(?:$|[，。！？])|再聊|再说|找你|等你|叫你|喊你|联系你|给你发|来陪你|醒来|起床)"


def ungrounded_time_promise(text):
    """This autonomous goodbye has no confirmed appointment or wake guarantee."""
    return bool(re.search(_CLOCK + r"[^，。！？,!\n]{0,7}" + _MEET, text)
                or re.search(r"(?:约好|约在|等我到|我们约|叫我起床)[^，。！？,!\n]{0,6}" + _CLOCK, text))


def want_sleep_greeting(db: str, now: float) -> bool:
    """快到睡点了（提前 30 分钟内），今天还没说过"我要睡了"。"""
    try:
        from energy import model as _energy

        sleep_hour, _wake = _energy.sleep_window()
    except Exception:  # noqa: BLE001
        return False
    stamp = datetime.datetime.fromtimestamp(now)
    # 距离睡点还有几分钟
    target = stamp.replace(hour=sleep_hour, minute=0, second=0, microsecond=0)
    if target <= stamp:
        target = target + datetime.timedelta(days=1)
    left = (target - stamp).total_seconds() / 60.0
    if left <= 0:
        return False
    notice = float(settings().get("sleep_notice_minutes") or SLEEP_NOTICE_MINUTES)
    offset = _daily_offset(
        "sleep", now, settings().get("greeting_jitter_minutes", 10)
    )
    # 该提前多少分钟说：notice 分钟，再按当天偏移前后挪
    window = max(3.0, notice + offset)
    if left > window:
        return False
    sent = _last(db, SLEEP_MSG)
    return not (sent and _day(sent["at"]) == _day(now))


def mark_greeting(db: str, now: float, kind: str) -> None:
    _add(db, now, kind, "sent")


# ------------------------------------------------------------------ 睡着不回
def silence_plan(db: str, now: float) -> dict:
    """算出这一下要不要装着没看见。

    Returns:
        {"silent": bool, "p": float, "why": str}
    """
    if not db:
        return {"silent": False, "p": 0.0, "why": "no_db"}
    if not settings().get("sleep_silence_enabled", True):
        return {"silent": False, "p": 0.0, "why": "开关关着"}
    mode = _now_mode(now)
    if mode != "asleep":
        return {"silent": False, "p": 0.0, "why": "awake"}

    try:
        from energy import model as _energy

        sleep_hour, wake_hour = _energy.sleep_window()
    except Exception:  # noqa: BLE001
        sleep_hour, wake_hour = 6, 14

    # 离起床还有多久
    stamp = datetime.datetime.fromtimestamp(now)
    target = stamp.replace(hour=wake_hour, minute=0, second=0, microsecond=0)
    if target <= stamp:
        target = target + datetime.timedelta(days=1)
    hours_to_wake = (target - stamp).total_seconds() / 3600.0

    # 已经睡够多久：他熬夜到六点，她跟着睡；他十点醒，她不能硬等到十四点。
    # 睡满 min_asleep_hours 之后他一来就醒——人是被他叫醒的，不是被钟叫醒的。
    _window = (wake_hour - sleep_hour) % 24 or 24
    slept = max(0.0, _window - hours_to_wake)
    min_asleep = 5.0
    try:
        min_asleep = float(settings().get("wake_on_message_hours", 5.0))
    except (TypeError, ValueError):
        min_asleep = 5.0
    if slept >= min_asleep:
        # 睡够了也不是每次都秒醒：留一点"还没醒透"的余地（默认 10%）。
        # 全醒（不掷骰子）会像随时待命；一点都不留，又回到硬等钟点。
        try:
            residual = float(settings().get("wake_residual_silence", 0.10))
        except (TypeError, ValueError):
            residual = 0.10
        residual = max(0.0, min(0.5, residual))
        if residual <= 0:
            return {"silent": False, "p": 0.0, "why": "睡够了，他来了就醒"}
        base, why = residual, "睡够了但还没醒透"
    else:
        _st = settings()
        if hours_to_wake <= 2:
            base, why = float(_st.get("p_silent_near", P_NEAR)), "快起床了"
        elif hours_to_wake >= 6:
            base, why = float(_st.get("p_silent_soon", P_SOON)), "刚睡下"
        else:
            base, why = float(_st.get("p_silent_mid", P_MID)), "睡中间"

    # 今天从"最后一次正常回复"之后，连着装作没看见几次
    streak = 0
    try:
        with closing(_con(db)) as con:
            last_reply = con.execute(
                "SELECT MAX(at) FROM sleep_log WHERE kind=? AND day=?", (REPLY, _day(now))
            ).fetchone()
            floor = float((last_reply[0] if last_reply else 0) or 0)
            row = con.execute(
                "SELECT COUNT(*) FROM sleep_log WHERE kind=? AND day=? AND at>?",
                (SILENT, _day(now), floor),
            ).fetchone()
            streak = int(row[0] or 0)
    except sqlite3.Error:
        streak = 0

    if streak >= int(settings().get("silent_max_streak", MAX_SILENT_STREAK)):
        return {"silent": False, "p": 0.0, "why": "连着没回 %d 次，这次必回" % streak}

    p = base * (float(settings().get("p_silent_decay", DECAY)) ** streak)
    _st2 = settings()
    p = max(
        float(_st2.get("p_silent_floor", 0.05)),
        min(float(_st2.get("p_silent_cap", 0.6)), p),
    )
    hit = random.random() < p
    return {
        "silent": hit,
        "p": round(p, 3),
        "why": "%s｜连续%d次｜p=%.2f" % (why, streak, p),
    }


def note_silent(db: str, now: float, p: float, why: str) -> None:
    _add(db, now, SILENT, "p=%.2f %s" % (p, why))


def note_reply(db: str, now: float) -> None:
    """她真的回了一句。用来把"连续没回"的计数归零。"""
    _add(db, now, REPLY, "")
