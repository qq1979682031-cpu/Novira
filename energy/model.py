"""精力：她的体力曲线。

不是装饰。它决定三件事：

1. 主动找人时够不够劲（低精力就不硬撑着刷屏）
2. 深夜会不会困（困了就不该精神饱满地说话）
3. 聊得太多会累（连续几十轮之后语气会沉）

模型很简单，但完整：
- 一天有一条自己的作息曲线（凌晨最低、上午爬升、下午持平、夜里下滑）
- 精力向曲线靠拢，靠拢速度可调
- 每说一句消耗一点，停一会儿才回得来
- 表里只存一行，任何地方读到的都是同一份
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys as _sys
import math
import time
from contextlib import closing
from pathlib import Path
from pathlib import Path as _Path

_plugin_dir = str(_Path(__file__).resolve().parent.parent)
if _plugin_dir not in _sys.path:
    _sys.path.insert(0, _plugin_dir)
import paths as _paths

DB_PATH = str(_paths.MEMORY_DB)
CONFIG_PATH = str(_paths.ENERGY_CONFIG)

DEFAULTS = {
    "enabled": True,
    "talk_cost": 0.2,
    "recover_rate": 0.18,
    "tired_below": 45,
    "sleepy_below": 22,
    "clear_above": 70,
    "curve_shift": 0,
    "curve": None,
    "sleep_zero": True,
}

# 新装的初始精力：没有记录时就是它，不从 0 起步。
ENERGY_START = 80.0

# 作息默认值：晚上 23 点睡、早上 8 点醒。
SCHEDULE_DEFAULT = {"sleep": 23, "wake": 8, "mode": "custom"}

# 刚醒那一刻的精力上限：睡到 0 之后不能一键满血。
WAKE_START = 30.0

# 聊到感兴趣的事能回多少：最多比曲线高 8 分，不许靠聊天回血到满。
BOOST_CAP = 8.0


def ensure_config() -> None:
    """配置文件不存在就写一份默认的；作息默认 23 睡 8 醒。"""
    path = Path(CONFIG_PATH)
    if path.exists():
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = dict(DEFAULTS)
        data["schedule"] = dict(SCHEDULE_DEFAULT)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def config() -> dict:
    try:
        data = json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = {}
    out = dict(DEFAULTS)
    out.update({k: v for k, v in data.items() if k in DEFAULTS})
    return out



# 每小时的目标精力（0–100）。深夜低，上午爬，下午平，入夜下滑。
HOURLY_TARGET = {
    0: 28.0, 1: 22.0, 2: 20.0, 3: 20.0, 4: 22.0, 5: 30.0,
    6: 45.0, 7: 62.0, 8: 75.0, 9: 85.0, 10: 88.0, 11: 88.0,
    12: 80.0, 13: 84.0, 14: 86.0, 15: 84.0, 16: 82.0, 17: 78.0,
    18: 72.0, 19: 66.0, 20: 60.0, 21: 52.0, 22: 44.0, 23: 36.0,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS energy_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    value REAL NOT NULL,
    mode TEXT NOT NULL DEFAULT 'awake',
    updated_at REAL NOT NULL,
    last_talk_at REAL NOT NULL DEFAULT 0,
    day TEXT NOT NULL DEFAULT ''
)
"""


def _conn() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def ensure() -> None:
    with closing(_conn()) as con, con:
        con.execute(SCHEMA)


def curve_of() -> list[float]:
    """24 小时曲线。直接读配置文件的 curve 字段。

    注意：不能走 config()，那个函数只保留 DEFAULTS 里有的键，
    curve 会被过滤掉，导致拖完永远回弹。
    """
    raw = None
    try:
        raw = json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8-sig")).get("curve")
    except (OSError, ValueError):
        raw = None
    if isinstance(raw, list) and len(raw) == 24:
        try:
            return [max(0.0, min(100.0, float(x))) for x in raw]
        except (TypeError, ValueError):
            pass
    return [HOURLY_TARGET.get(h, 70.0) for h in range(24)]


def set_curve(points: list[float]) -> list[float]:
    if not isinstance(points, list) or len(points) != 24:
        raise ValueError("曲线必须是 24 个点")
    values = [max(0.0, min(100.0, float(x))) for x in points]
    data = {}
    try:
        data = json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = {}
    data["curve"] = [round(v, 1) for v in values]
    Path(CONFIG_PATH).parent.mkdir(parents=True, exist_ok=True)
    Path(CONFIG_PATH).write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return values


def sleep_window(cfg=None) -> tuple[int, int]:
    """作息里的睡眠段：(睡, 醒)。只认小时。

    「精力」页的作息卡就是它：选模式或填起睡点，这里立刻跟着变。
    """
    raw = cfg
    if raw is None:
        try:
            raw = json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            raw = {}
    sched = raw.get("schedule") if isinstance(raw, dict) else None
    if not isinstance(sched, dict):
        return SCHEDULE_DEFAULT["sleep"], SCHEDULE_DEFAULT["wake"]
    try:
        sleep = int(sched.get("sleep", SCHEDULE_DEFAULT["sleep"]))
        wake = int(sched.get("wake", SCHEDULE_DEFAULT["wake"]))
    except (TypeError, ValueError):
        return SCHEDULE_DEFAULT["sleep"], SCHEDULE_DEFAULT["wake"]
    return sleep % 24, wake % 24


def sleep_zero() -> bool:
    """睡觉时是否把精力强制归零。关掉就只按曲线走。"""
    try:
        raw = json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8-sig"))
        return bool(raw.get("sleep_zero", True))
    except (OSError, ValueError):
        return True


def in_sleep(ts: float | None = None, cfg=None) -> bool:
    """这一刻是不是睡眠段。睡点等于醒点表示不睡。"""
    sleep, wake = sleep_window(cfg)
    if sleep == wake:
        return False
    hour = time.localtime(ts if ts is not None else time.time()).tm_hour
    if sleep < wake:
        return sleep <= hour < wake
    return hour >= sleep or hour < wake


def _last_wake_ts(now: float) -> float | None:
    """最近一次起床的时刻（今天没到就取昨天）。"""
    _, wake = sleep_window()
    t = time.localtime(now)
    try:
        base = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, wake, 0, 0, 0, 0, -1))
    except (OverflowError, ValueError):
        return None
    if base > now:
        base -= 86400.0
    return base


def target_at(ts: float | None = None) -> float:
    """这一刻曲线上的基准值。注意：它是目标，不是她的实际精力。

    睡眠段一律是 0：睡着就是 0，不管那条曲线画到多少。
    """
    ts = ts if ts is not None else time.time()
    if in_sleep(ts) and sleep_zero():
        return 0.0
    hour = time.localtime(ts).tm_hour
    return curve_of()[hour]


def mode_of(value: float) -> str:
    cfg = config()
    if value >= cfg["clear_above"]:
        return "clear"
    if value >= cfg["tired_below"]:
        return "normal"
    if value >= cfg["sleepy_below"]:
        return "tired"
    return "sleepy"


MODE_LABEL = {
    "clear": "精神",
    "normal": "还好",
    "tired": "有点累",
    "sleepy": "困了",
    "asleep": "睡着",
}


def state_mode(value: float, ts: float | None = None) -> str:
    """给外面看的档位：睡眠段一律"睡着"，不跟"困了"混。

    面板、主动消息的闸门都读这个 mode；睡着和困着是两码事。
    数值可以被手动改高（看数字用），但只要在睡眠段，身份就是睡着。
    """
    if in_sleep(ts) and sleep_zero():
        return "asleep"
    return mode_of(value)


def read(ts: float | None = None) -> dict:
    """读当前精力。``ts`` 给了就按那一刻判断睡眠段，不给就按现在。"""
    ensure()
    with closing(_conn()) as con:
        row = con.execute("SELECT * FROM energy_state WHERE id=1").fetchone()
    if not row:
        now = ts if ts is not None else time.time()
        # 第一次：给明确的初始值，不按曲线猜、也不从 0 开始
        value = ENERGY_START
        if in_sleep(now) and sleep_zero():
            value = 0.0
        write(value, now, 0.0)
        return {
            "value": value,
            "mode": state_mode(value, now),
            "updated_at": now,
            "last_talk_at": 0.0,
        }
    value = float(row["value"])
    # 睡眠段一律 0（可在设置里关）：这段曲线的目标就是 0，当前值也不许飘在上面。
    # 手设在睡眠段同样会被读成 0；要改只能在清醒段改。
    if in_sleep(ts) and sleep_zero():
        value = 0.0
    return {
        "value": value,
        "mode": state_mode(value, ts),
        "updated_at": float(row["updated_at"]),
        "last_talk_at": float(row["last_talk_at"]),
    }


def write(value: float, updated_at: float, last_talk_at: float) -> None:
    value = max(0.0, min(100.0, float(value)))
    day = time.strftime("%Y-%m-%d", time.localtime(updated_at))
    with closing(_conn()) as con, con:
        con.execute(
            "INSERT INTO energy_state(id,value,mode,updated_at,last_talk_at,day) "
            "VALUES(1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "value=excluded.value, mode=excluded.mode, updated_at=excluded.updated_at, "
            "last_talk_at=excluded.last_talk_at, day=excluded.day",
            (value, state_mode(value, updated_at), updated_at, last_talk_at, day),
        )


def _stored_value() -> float:
    """库里存的原始值。read() 在睡眠段会把它显示成 0，这里要看真的。"""
    ensure()
    with closing(_conn()) as con:
        row = con.execute("SELECT value FROM energy_state WHERE id=1").fetchone()
    if row:
        return float(row["value"])
    # 新装还没有记录：用明确的初始值，不从 0 起步
    now = time.time()
    value = ENERGY_START
    try:
        write(value, now, 0.0)
    except Exception:
        pass
    return value


def step(now: float | None = None, rate: float | None = None) -> dict:
    """让精力朝此刻的曲线值靠拢。

    曲线就是目标：几点该有多少精力，画在曲线上就是几点该有多少。
    清醒的时候精力往曲线靠，不会无脑涨到满；睡眠段直接压到 0。
    靠拢的快慢由「恢复速度」决定，越大越紧跟曲线。
    """
    now = now if now is not None else time.time()
    cfg = config()
    state = read(now)
    last = state["updated_at"] or now
    elapsed = max(0.0, now - last) / 3600.0

    if not cfg["enabled"]:
        return state
    # 睡眠段：目标值是 0，而且当前值也不许留误差——本该睡着的点，
    # 不能因为聊天或跟随滞后还挂在 40 上面。这里直接压到 0。
    if in_sleep(now) and sleep_zero():
        if _stored_value() > 0.001:
            write(0.0, now, state["last_talk_at"])
        return read(now)
    if elapsed <= 0:
        return state
    base_rate = cfg["recover_rate"] if rate is None else float(rate)
    target = target_at(now)
    start = float(state["value"])
    # 刚醒：从睡着的 0 爬到清醒，不能一键满血。
    if start <= 0.5:
        start = min(target, WAKE_START)
        # 睡眠段里库里最后一条是"睡着那一刻"，直接拿它算间隔会一跳满血；
        # 醒来该从起床那个时刻重新计时。
        woke = _last_wake_ts(now)
        if woke is not None:
            elapsed = max(0.0, min(1.0, (now - woke) / 3600.0))

    # 时间常数：恢复速度 0.18 对应 30 分钟——曲线怎么走她基本就怎么走，
    # 只留一点余温，不至于像闹钟一样整点跳。调大 recover_rate 更贴曲线，
    # 调小就更钝（原来 0.18 对应 4.7 小时，一天下来整条曲线被磨平）。
    tau = 0.5 * (0.18 / max(0.01, base_rate))
    follow = 1.0 - math.exp(-elapsed / tau)

    value = start + (target - start) * follow
    value = max(0.0, min(100.0, value))

    write(value, now, state["last_talk_at"])
    return read(now)


def boost(amount: float, now: float | None = None) -> dict:
    """聊到感兴趣的事，回一点精神。

    上限贴着曲线：最多比此刻的曲线高 ``BOOST_CAP`` 分，不许靠聊天回血到满。
    睡眠段不参与加减：睡着就是 0，被聊醒也不会靠聊天回血。
    """
    now = now if now is not None else time.time()
    if not config()["enabled"]:
        return read(now)
    state = step(now)
    # 睡着就是 0：被聊醒也不会靠聊天回血，睡眠段的精力不参与加减。
    if in_sleep(now):
        return read(now)
    cap = min(100.0, target_at(now) + BOOST_CAP)
    value = min(cap, float(state["value"]) + max(0.0, float(amount)))
    if value <= float(state["value"]) + 0.01:
        return state
    write(value, now, now)
    return read(now)


def consume(amount: float | None = None, now: float | None = None) -> dict:
    """说了一句话，掉一点精力。"""
    now = now if now is not None else time.time()
    state = step(now)
    if not config()["enabled"]:
        return state
    cost = config()["talk_cost"] if amount is None else float(amount)
    value = max(0.0, state["value"] - cost)
    write(value, now, now)
    return read(now)


def describe(value: float | None = None) -> str:
    value = value if value is not None else read()["value"]
    label = MODE_LABEL.get(mode_of(value), "还好")
    return f"{value:.0f}/100（{label}）"


def hint_text(value: float | None = None) -> str:
    """给 prompt 用的一句状态。低精力时才说话。

    精力管的是身体：困、累、反应慢、想躺。它不代表耐心，也不代表想不想说话。
    她困了照样想跟他说话，只是体力跟不上。
    """
    if not config()["enabled"]:
        return ""
    value = value if value is not None else read()["value"]
    if in_sleep():
        return (
            "这个点你本来在睡觉，是被他叫醒的，人还没醒透：反应慢半拍，句子短，"
            "可以犯迷糊、可以小声抱怨被吵醒，但不冷淡；想跟他说话的心思还在，只是身体还在睡。"
        )
    mode = mode_of(value)
    if mode == "clear":
        return ""
    if mode == "normal":
        return "你身体还行，不困也不累。"
    if mode == "tired":
        return (
            "你有点累了，身子发沉，句子会短一些，语气也松。"
            "累的是身体，不是对他的耐心——想跟他说话的心一点没少。"
        )
    return (
        "你现在很困，反应慢半拍，会打哈欠、想躺下、说着说着没力气。"
        "但这是身体困，不是不想理他：想跟他说话的心一点没减，只是体力跟不上，"
        "可以困、可以打哈欠，别变成冷淡或应付。"
    )


# ---- 作息生成曲线 ----

SCHEDULE_PRESETS = {
    "normal": {"label": "正常作息", "wake": 8, "sleep": 23, "nap_start": 13, "nap_len": 1},
    "nightowl": {"label": "夜猫子", "wake": 12, "sleep": 3, "nap_start": 18, "nap_len": 1},
    "us": {"label": "美国作息", "wake": 16, "sleep": 8, "nap_start": 5, "nap_len": 1},
    "early": {"label": "早睡早起", "wake": 6, "sleep": 21, "nap_start": 13, "nap_len": 1},
}


def schedule_of() -> dict:
    """当前作息。没设过就按正常作息。"""
    try:
        data = json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = {}
    raw = data.get("schedule")
    if isinstance(raw, dict):
        out = dict(SCHEDULE_PRESETS["normal"])
        out.pop("label", None)
        for key in ("wake", "sleep", "nap_start", "nap_len"):
            if key in raw:
                try:
                    out[key] = int(raw[key])
                except (TypeError, ValueError):
                    pass
        out["mode"] = str(raw.get("mode") or "custom")
        return out
    out = dict(SCHEDULE_PRESETS["normal"])
    out.pop("label", None)
    out["mode"] = "normal"
    return out


def set_schedule(schedule: dict | None = None, mode: str = "custom") -> dict:
    data = {}
    try:
        data = json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = {}
    sched = dict(schedule or {})
    sched["mode"] = mode
    data["schedule"] = sched
    Path(CONFIG_PATH).parent.mkdir(parents=True, exist_ok=True)
    Path(CONFIG_PATH).write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return sched


def build_curve(wake: int, sleep: int, nap_start: int = 0, nap_len: int = 0) -> list[float]:
    """按作息算一条 24 点曲线。

    清醒段：起床后三小时爬到 88，之后缓慢下滑，睡前掉到 20 左右；
    睡眠段一律 0——睡着了就没有精力，不是"20 分的困"。
    午休那小时额外掉 12。
    """
    wake = int(wake) % 24
    sleep = int(sleep) % 24

    # 每天清醒多少小时
    awake_hours = (sleep - wake) % 24
    if awake_hours == 0:
        awake_hours = 16

    curve = []
    for hour in range(24):
        since_wake = (hour - wake) % 24
        if since_wake < awake_hours:
            # 清醒：0 小时 45 起，3 小时到 88，之后线性滑到睡前的 20
            if since_wake <= 3:
                value = 45.0 + (88.0 - 45.0) * (since_wake / 3.0)
            else:
                progress = (since_wake - 3) / max(1, awake_hours - 3)
                value = 88.0 - (88.0 - 20.0) * progress
        else:
            # 睡眠：0。醒来的那一下由跟随速度拉起来，不会瞬间回满。
            value = 0.0
        # 午休
        if nap_len > 0:
            span = range(nap_start, nap_start + nap_len)
            if any(h % 24 == hour for h in span):
                value -= 12.0
        curve.append(max(0.0, min(100.0, round(value, 1))))
    return curve


def apply_schedule(schedule: dict | None = None, mode: str = "custom") -> dict:
    """写入作息并按它生成曲线。"""
    sched = set_schedule(schedule, mode)
    curve = build_curve(
        sched.get("wake", 8),
        sched.get("sleep", 23),
        sched.get("nap_start", 13),
        sched.get("nap_len", 1),
    )
    set_curve(curve)
    return {"schedule": sched, "curve": curve}


def curve_points(count: int = 24) -> list[dict]:
    return [{"hour": h, "target": HOURLY_TARGET.get(h, 70.0)} for h in range(count)]
