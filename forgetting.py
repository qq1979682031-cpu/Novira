"""遗忘模型：艾宾浩斯衰减 + 间隔重复。

以前是「到期日一刀切」：到点当天从回忆里撤掉，之前完全不动。
现在换成连续的：

    R(t) = 0.5 ** (t / H)

R 是「现在还能想起来的程度」，0~1。H 是半衰期（天）——多久掉一半。
一条记忆不会突然消失，是慢慢变淡，淡到某条线才归档。

H 不是固定的，三个东西决定它：
  1. 写入时给的期限（window_days），期限越长越结实；
  2. 重要度，0.9 的比 0.4 的结实；
  3. 类别，关系/底线/约定这种带情绪和承诺的，人本来就忘得慢。

然后是关键的第二半：**每想起来一次，H 就变大**，下次忘得更慢。
这才是艾宾浩斯曲线有用的地方，只抄衰减等于白抄。

两条回顾路径：
  - 强回顾：对方主动又说了一遍同一件事（有消息 id 佐证）→ H × 1.8
  - 弱回顾：这条记忆被翻出来放进了对话（说明当下相关）→ H × 1.05，一天最多算一次

core 档不衰减，protected 也不衰减。
"""

from __future__ import annotations

import json
import math
import os
from datetime import datetime, timedelta

# 低于这条线：不再主动提起，但她问起来还能捞到
SOFT_FLOOR = 0.15
# 低于这条线：归档
HARD_FLOOR = 0.05

# 半衰期上下限（天）。上限放到十年——同一件事被反复确认一辈子，
# 本来就不该有个三年的天花板。
MIN_HALF_LIFE = 0.5
MAX_HALF_LIFE = 3650.0

# 档位基线半衰期（天）。这是主依据，不是 window_days——
# 写入时给的期限经常偏小（30 天就标了 slow），直接当寿命用会把关系类也冲掉。
BASE_HALF_LIFE = {
    "short": 1.0,
    "fast": 7.0,
    "slow": 180.0,
    "core": None,
}
DEFAULT_HALF_LIFE = 60.0

# 类别上限（天）——按人的记忆定的，不是按"多重要"定的。
# 具体哪天发生了什么，人大概几周到几个月就记不清细节了；
# 规则、身份、关系根基能撑几十年；喜好和习惯介于中间。
# 各类记忆的基础半衰期（天）——按人是怎样记东西定的：
# 身份、底线、关系根基接近长期不丢（Bahrick 的几十年追踪），
# 某天发生的事几周就只剩个大概（闪光灯记忆里"细节掉、事件核留"）。
CATEGORY_BASE = {
    "身份": 1825,
    "底线": 1500,
    "约定": 600,
    "关系": 900,
    "自我": 450,
    "习惯": 450,
    "相处": 300,
    "疼爱": 300,
    "喜好": 250,
    "事件": 30,
    "其他": 60,
}

CATEGORY_CAP = {
    "事件": 45,      # 某天的事：一个月到三个月，细节就该糊了
    "其他": 90,
    "喜好": 365,     # 偏好：两三年
    "习惯": 547.5,    # 作息做法：三年
    "相处": 365,     # 怎么来往：两三年
    "疼爱": 365,     # 他对她好：情绪留得久，但具体那几句会淡
    "自我": 547.5,    # 关于"我"的：三年（自我参照效应）
    "关系": 912.5,    # 关系根基：五年
    "约定": 730,    # 说好的事：四年
    "底线": 1825,    # 不能越的线：十年
    "身份": 1825,    # 她是谁：十年
}



# 类别加成：这些是「人不容易忘」的东西
CATEGORY_FACTOR = {
    "关系": 1.6,
    "底线": 2.2,
    "约定": 1.5,
    "自我": 1.4,
    "身份": 2.2,
    "习惯": 1.3,
    "相处": 1.1,
    "疼爱": 1.3,
}

# 每次真实想起来，半衰期乘多少
STRONG_RECALL = 1.8
WEAK_RECALL = 1.05
# 弱回顾冷却：同一条一天最多算两三次，免得被反复注入刷成永久。
# 原来设 20 小时，结果新记忆写入后的二十小时里一次都不会被加强，
# 等于这条链路形同虚设——那是太保守了。
WEAK_COOLDOWN_HOURS = 6


# ---- 以上是默认值；设置了就以 forgetting_config.json 为准 ----
# 面板上「遗忘」那一页改的就是这个文件，改完不用重启。

DEFAULTS = {
    "soft_floor": SOFT_FLOOR,
    "hard_floor": HARD_FLOOR,
    "min_half_life": MIN_HALF_LIFE,
    "max_half_life": MAX_HALF_LIFE,
    "base_half_life": dict(BASE_HALF_LIFE),
    "default_half_life": DEFAULT_HALF_LIFE,
    "category_factor": dict(CATEGORY_FACTOR),
    "category_cap": dict(CATEGORY_CAP),
    "category_base": dict(CATEGORY_BASE),
    "strong_recall": STRONG_RECALL,
    "weak_recall": WEAK_RECALL,
    "weak_cooldown_hours": WEAK_COOLDOWN_HOURS,
}

_CONFIG_PATH = os.environ.get("XIAOP_FORGETTING_CONFIG", "")
if not _CONFIG_PATH:
    try:
        from . import paths as _paths
    except ImportError:
        try:
            import paths as _paths  # type: ignore
        except ImportError:
            _paths = None
    _CONFIG_PATH = (
        str(_paths.DATA_DIR / "forgetting_config.json") if _paths else ""
    )

_cache = {"stamp": None, "data": None}


def config_path():
    return _CONFIG_PATH


def _load():
    """读配置文件，按修改时间缓存，改完立刻生效。"""
    if not _CONFIG_PATH:
        return dict(DEFAULTS)
    try:
        stamp = os.stat(_CONFIG_PATH).st_mtime
    except OSError:
        return dict(DEFAULTS)
    if _cache["stamp"] == stamp and _cache["data"] is not None:
        return _cache["data"]
    data = dict(DEFAULTS)
    try:
        with open(_CONFIG_PATH, encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            for key, value in raw.items():
                if key not in DEFAULTS:
                    continue
                if isinstance(DEFAULTS[key], dict) and isinstance(value, dict):
                    merged = dict(DEFAULTS[key])
                    merged.update(
                        {k: v for k, v in value.items() if k in DEFAULTS[key]}
                    )
                    data[key] = merged
                else:
                    data[key] = value
    except (OSError, ValueError):
        pass
    _cache["stamp"] = stamp
    _cache["data"] = data
    return data


def config():
    """给面板用：补齐默认值之后的完整配置。"""
    return dict(_load())


def soft_floor():
    return float(_load().get("soft_floor", SOFT_FLOOR))


def hard_floor():
    return float(_load().get("hard_floor", HARD_FLOOR))


def max_half_life():
    return float(_load().get("max_half_life", MAX_HALF_LIFE))


def min_half_life():
    return float(_load().get("min_half_life", MIN_HALF_LIFE))


def strong_recall():
    return float(_load().get("strong_recall", STRONG_RECALL))


def weak_recall():
    return float(_load().get("weak_recall", WEAK_RECALL))


def weak_cooldown_hours():
    return float(_load().get("weak_cooldown_hours", WEAK_COOLDOWN_HOURS))


def base_half_life(tier):
    return _load().get("base_half_life", {}).get(tier)


def category_factor(category):
    return float(
        _load().get("category_factor", {}).get(str(category or "").strip(), 1.0)
    )


def save_config(updates):
    """把改动用合并的方式写回配置文件，返回实际写入的内容。"""
    if not _CONFIG_PATH:
        return dict(DEFAULTS)
    data = dict(_load())
    for key, value in (updates or {}).items():
        if key not in DEFAULTS:
            continue
        if isinstance(DEFAULTS[key], dict) and isinstance(value, dict):
            merged = dict(data.get(key) or {})
            merged.update({k: v for k, v in value.items() if k in DEFAULTS[key]})
            data[key] = merged
        else:
            data[key] = value
    os.makedirs(os.path.dirname(_CONFIG_PATH), exist_ok=True)
    with open(_CONFIG_PATH, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    _cache["stamp"] = None
    _cache["data"] = None
    return data


def parse_time(value):
    """宽容地解析库里出现的几种时间写法。"""
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text).replace(tzinfo=None)
    except ValueError:
        return None


import re as _re

_RULE_HINT = _re.compile(
    r"(以后|今后|不许|不准|不要|别用|别再|必须|只能|禁止|要求|说好|答应|约定|规矩|"
    r"睡觉时|平时|没事就|没事的时候|会先|每次|只要|随时)"
)
_ONE_OFF = _re.compile(r"(那天|当天|当时|2026-|凌晨|傍晚|说过|问过|告诉了|表示过|发过|夸过)")
_IDENTITY = _re.compile(r"(是你|是女儿|是父亲|叫小|也叫|名字|年龄|岁|十六岁|未成年|父女)")


def traits(text: str) -> dict:
    body = str(text or "")
    return {
        "rule": bool(_RULE_HINT.search(body)),
        "one_off": bool(_ONE_OFF.search(body)),
        "identity": bool(_IDENTITY.search(body)),
    }


def half_life(window_days, retention, importance, category, protected=False, text=""):
    """算一条记忆的半衰期（天）。返回 None 表示不衰减。

    以类别为基础：人记得住"他是谁""不能越的线"，
    记不住"上周三下午说了句什么"。档位和重要度只在类别值上做微调。
    """
    if protected or (retention or "") == "core":
        return None

    cat = str(category or "").strip()
    cfg = _load()
    base = None
    try:
        base = cfg.get("category_base", {}).get(cat)
    except AttributeError:
        base = None
    if not base:
        base = base_half_life((retention or "").strip()) or DEFAULT_HALF_LIFE

    # 档位只做轻微调整：短期材料比同类别的长期材料掉得快一些
    tier = (retention or "").strip()
    base *= {"short": 0.5, "fast": 0.8, "slow": 1.15, "core": 1.0}.get(tier, 1.0)

    # 重要度：±30%
    try:
        weight = max(0.0, min(1.0, float(importance)))
    except (TypeError, ValueError):
        weight = 0.5
    base *= 0.85 + 0.3 * weight

    # 当时估的期限：±20%
    try:
        days = float(window_days)
        if days > 0:
            base *= min(1.2, max(0.8, (days / 90.0) ** 0.15))
    except (TypeError, ValueError):
        pass

    # 按句子内容再校一次：标签可能判错，内容不会骗人
    tr = traits(text)
    if tr["identity"]:
        base = max(base, 1500.0)
    if tr["rule"]:
        base = max(base, 500.0)
    if tr["one_off"] and not tr["rule"]:
        base = min(base, 90.0)

    base *= category_factor(cat)

    cap = max_half_life()
    try:
        cat_cap = cfg.get("category_cap", {}).get(cat)
        if cat_cap:
            cap = min(cap, float(cat_cap))
    except (TypeError, ValueError):
        pass
    # 内容说了算：是长期安排就别被"事件"的上限压死，
    # 是一次性的事也别靠分类标签混成长记忆。
    if tr["identity"]:
        cap = max(cap, 1825.0)
    if tr["rule"]:
        cap = max(cap, 730.0)
    if tr["one_off"] and not tr["rule"]:
        cap = min(cap, 90.0)
    return max(min_half_life(), min(cap, base))

def retention_now(stab, last_at, now=None, *, minimum=None):
    """R(t)，0~1。stab 为 None 表示不衰减，永远 1。"""
    if stab is None:
        return 1.0
    current = now or datetime.now()
    since = (current - last_at).total_seconds() / 86400.0
    if since <= 0:
        return 1.0
    try:
        return round(0.5 ** (since / max(min_half_life() if minimum is None else minimum, float(stab))), 6)
    except (TypeError, ValueError, ZeroDivisionError):
        return 1.0


def days_until(stab, target, now_from=0.0):
    """从现在起还要多少天掉到 target。不衰减返回 None。"""
    if stab is None:
        return None
    try:
        rate = math.log(target) / math.log(0.5)
        return max(0.0, float(stab) * rate - float(now_from))
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def grown(stab, strong=True):
    """想起来一次之后的新半衰期。"""
    if stab is None:
        return None
    factor = strong_recall() if strong else weak_recall()
    return min(max_half_life(), float(stab) * factor)


SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_strength (
    memory_id INTEGER PRIMARY KEY,
    half_life REAL NOT NULL,
    last_recall_at TEXT NOT NULL,
    strong_recalls INTEGER NOT NULL DEFAULT 0,
    weak_recalls INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
)
"""


def ensure_schema(con):
    con.execute(SCHEMA)
    con.commit()


def load(con, memory_id):
    row = con.execute(
        "SELECT * FROM memory_strength WHERE memory_id=?", (memory_id,)
    ).fetchone()
    return dict(row) if row else None


def seed(con, memory_id, force=False):
    """给一条记忆建强度记录。已有就不动，除非 force。"""
    if not force and load(con, memory_id):
        return load(con, memory_id)
    row = con.execute(
        "SELECT m.id, m.importance, m.category, m.protected, m.created_at, m.text, "
        "m.last_hit_at, e.retention, e.window_days "
        "FROM memories m LEFT JOIN memory_eval e ON e.memory_id=m.id WHERE m.id=?",
        (memory_id,),
    ).fetchone()
    if not row:
        return None
    stab = half_life(
        row["window_days"],
        row["retention"],
        row["importance"],
        row["category"],
        bool(row["protected"]),
    )
    # 起点：最后一次被提到的时间；没有就用写入时间
    last = parse_time(row["last_hit_at"]) or parse_time(row["created_at"])
    if last is None:
        last = datetime.now()
    if last > datetime.now():
        last = datetime.now()
    now = datetime.now().isoformat(timespec="seconds")
    value = stab if stab is not None else 0.0
    con.execute(
        "INSERT INTO memory_strength(memory_id,half_life,last_recall_at,strong_recalls,weak_recalls,updated_at) "
        "VALUES(?,?,?,0,0,?) ON CONFLICT(memory_id) DO UPDATE SET "
        "half_life=excluded.half_life,last_recall_at=excluded.last_recall_at,updated_at=excluded.updated_at",
        (memory_id, value, last.isoformat(timespec="seconds"), now),
    )
    return load(con, memory_id)


def recall(con, memory_id, strong=True, at=None):
    """记一次「想起来」。返回新的半衰期。"""
    item = load(con, memory_id) or seed(con, memory_id)
    if not item:
        return None
    if item["half_life"] <= 0:
        return None
    moment = at or datetime.now()
    last = parse_time(item["last_recall_at"]) or moment
    if not strong:
        # 弱回顾冷却，防止被反复注入刷成永久
        if (moment - last).total_seconds() < weak_cooldown_hours() * 3600:
            return item["half_life"]
    if moment < last:
        moment = last
    new_stab = grown(item["half_life"], strong)
    column = "strong_recalls" if strong else "weak_recalls"
    con.execute(
        f"UPDATE memory_strength SET half_life=?,last_recall_at=?,{column}={column}+1,updated_at=? "
        "WHERE memory_id=?",
        (
            new_stab,
            moment.isoformat(timespec="seconds"),
            moment.isoformat(timespec="seconds"),
            memory_id,
        ),
    )
    con.commit()
    return new_stab


def detail(con, memory_id, now=None):
    """给面板用：这条还剩多少、什么时候归零。"""
    item = load(con, memory_id)
    if not item:
        return None
    last = parse_time(item["last_recall_at"])
    stab = item["half_life"] or None
    value = retention_now(stab, last, now) if last else 1.0
    if stab is None:
        return {"retention": 1.0, "half_life_days": None, "permanent": True}
    elapsed = (now or datetime.now()) - last
    passed = elapsed.total_seconds() / 86400.0 if last else 0.0
    return {
        "retention": value,
        "half_life_days": round(float(stab), 1),
        "elapsed_days": round(passed, 1),
        "days_to_soft": None
        if value <= soft_floor()
        else round(days_until(stab, soft_floor(), passed) or 0, 1),
        "days_to_hard": None
        if value <= hard_floor()
        else round(days_until(stab, hard_floor(), passed) or 0, 1),
        "permanent": False,
        "strong_recalls": item["strong_recalls"],
        "weak_recalls": item["weak_recalls"],
    }
