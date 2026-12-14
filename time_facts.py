"""时间事实：区分"日期精度"和"具体时刻"，不把日期补成午夜钟点。

之前的问题：来源只给了 ``2026-11-10``，解析成 ``00:00`` 后渲染成
"事情发生在 昨天 00:00"，等于替来源补了一个它没说的钟点。

这里的规则：

- 只给日期 → 保留日期精度，渲染时明说钟点未记录；
- 给了带时区的具体时刻 → 按来源时刻渲染；
- 没有时区 / 只有钟点 / 解析不了 → 未知，不猜；
- 不支持"把所有输入压成 float 再指望渲染层恢复精度"——``ts`` 只是给排序和
  时间窗用的一个附产品，渲染一律读精度字段。

模块不导入 reply 里的任何东西，避免根模块反向依赖回复层。
"""

from __future__ import annotations

import datetime
import math
import re

TZ = datetime.timezone(datetime.timedelta(hours=8))
TZ_LABEL = "Asia/Shanghai"
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
VERSION = 1

PRECISION_DAY = "day"
PRECISION_MINUTE = "minute"
PRECISION_UNKNOWN = "unknown"

KIND_DATE = "date"
KIND_EXACT = "exact"
KIND_UNKNOWN = "unknown"

_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_DATE_CN_RE = re.compile(r"^(\d{1,2})月(\d{1,2})[日号]$")
_REL_DAY_RE = re.compile(r"^(大前天|前天|昨天|今天)(?:\s*(\d{1,2})[:：](\d{2}))?$")
_N_DAYS_RE = re.compile(r"^(\d{1,3})\s*天前$")
_CLOCK_RE = re.compile(r"^(\d{1,2})[:：](\d{2})$")
_REL_OFFSET = {"今天": 0, "昨天": 1, "前天": 2, "大前天": 3}

# ── 从原话里找时间表达（生产入口用）──
# 只认明确、无歧义写法；"回头再说""那天"这类不认，拿不准就是没有。
_TEXT_DATE_RE = re.compile(
    r"(?P<rel>大前天|前天|昨天|今天)"
    r"|(?P<abs>\d{4}-\d{1,2}-\d{1,2})"
    r"|(?P<md>\d{1,2}月\d{1,2}[日号])"
    r"|(?P<ndays>\d{1,3}\s*天前)"
)
_TEXT_PERIOD_RE = re.compile(
    r"(?P<period>凌晨|早上|早晨|上午|中午|下午|傍晚|晚上|夜里|半夜|深夜)"
)
_TEXT_CLOCK_RE = re.compile(
    r"(?P<clock>(?P<h>\d{1,2})[:：](?P<mi>\d{1,2})"
    r"|(?P<h2>\d{1,2})点(?P<half>半)?(?:(?P<mi2>\d{1,2})分?)?)"
)


def _local(ts):
    return datetime.datetime.fromtimestamp(float(ts), TZ)


def phase_of(hour: int) -> str:
    if hour < 5:
        return "凌晨"
    if hour < 9:
        return "早上"
    if hour < 12:
        return "上午"
    if hour < 14:
        return "中午"
    if hour < 18:
        return "下午"
    if hour < 23:
        return "晚上"
    return "深夜"


def date_word(now_ts, ts) -> str:
    """今天 / 昨天 / 前天 / M月D日。按本地日期比较，不按 24 小时差。"""
    a = _local(now_ts).date()
    b = _local(ts).date()
    delta = (a - b).days
    if delta == 0:
        return "今天"
    if delta == 1:
        return "昨天"
    if delta == 2:
        return "前天"
    b_dt = _local(ts)
    if b_dt.year == _local(now_ts).year:
        return "%d月%d日" % (b_dt.month, b_dt.day)
    return "%d年%d月%d日" % (b_dt.year, b_dt.month, b_dt.day)


def clock_text(ts) -> str:
    return _local(ts).strftime("%H:%M")


def format_gap_text(delta: float) -> str:
    """把秒差写成中文间隔，不在这里判断"算不算长"。"""
    delta = max(0.0, float(delta))
    if delta < 60:
        return "不到一分钟"
    if delta < 7200:
        return "约 %d 分钟" % int(delta // 60)
    if delta < 86400:
        hours = delta / 3600.0
        if abs(hours - round(hours)) < 0.05:
            return "约 %d 小时" % int(round(hours))
        return "约 %.1f 小时" % hours
    return "约 %d 天" % int(delta // 86400)


def _fact(kind, *, date=None, clock=None, tz=TZ_LABEL, precision=PRECISION_UNKNOWN,
          ts=None, raw="", reason="", origin="source"):
    return {
        "v": VERSION,
        "kind": kind,
        "date": date,
        "clock": clock,
        "tz": tz,
        "precision": precision,
        "ts": ts,
        "raw": raw if isinstance(raw, str) else "",
        "reason": reason,
        "origin": origin,
    }


def unknown(raw="", reason="missing", origin="source") -> dict:
    return _fact(KIND_UNKNOWN, raw=raw, reason=reason, origin=origin)


def _ts_of(date_str, clock, tz_label):
    """把日期(+钟点)在**来源时区**换算成时间戳，只给排序/时间窗用。"""
    try:
        day = datetime.date.fromisoformat(str(date_str))
    except (TypeError, ValueError):
        return None
    if clock:
        try:
            hour, minute = [int(x) for x in str(clock).split(":")[:2]]
        except (TypeError, ValueError):
            return None
    else:
        hour, minute = 0, 0
    try:
        zone = TZ if str(tz_label) in ("", TZ_LABEL, "+08:00") else TZ
        return datetime.datetime(
            day.year, day.month, day.day, hour, minute, tzinfo=zone
        ).timestamp()
    except (ValueError, OverflowError):
        return None


def _from_date_str(date_str, *, clock=None, tz_label=TZ_LABEL, raw="", origin="source"):
    ts = _ts_of(date_str, clock, tz_label)
    if ts is None:
        return unknown(raw, "unparsable_date", origin)
    if clock:
        return _fact(
            KIND_EXACT, date=date_str, clock=clock, tz=tz_label,
            precision=PRECISION_MINUTE, ts=ts, raw=raw, reason="ok", origin=origin,
        )
    return _fact(
        KIND_DATE, date=date_str, clock=None, tz=tz_label,
        precision=PRECISION_DAY, ts=ts, raw=raw, reason="date_only", origin=origin,
    )


def _normalize_fact(raw_dict, origin):
    """已经是结构化时间事实：信任其中的精度，但重算时间戳与合法性。"""
    kind = raw_dict.get("kind")
    precision = raw_dict.get("precision")
    date_str = raw_dict.get("date")
    clock = raw_dict.get("clock") or None
    tz_label = str(raw_dict.get("tz") or TZ_LABEL)
    if precision not in (PRECISION_DAY, PRECISION_MINUTE) or not date_str:
        return unknown(str(raw_dict.get("raw") or ""), "invalid_fact", origin)
    clock = None if precision == PRECISION_DAY else clock
    if precision == PRECISION_MINUTE and not clock:
        return unknown(str(raw_dict.get("raw") or ""), "invalid_fact", origin)
    built = _from_date_str(
        str(date_str), clock=clock, tz_label=tz_label,
        raw=str(raw_dict.get("raw") or ""), origin=origin,
    )
    if built["kind"] == KIND_UNKNOWN:
        return built
    built["origin"] = origin
    return built


def parse(raw, *, anchor_ts=None, origin="source") -> dict:
    """把一个来源里的时间表达解析成时间事实。

    Args:
        raw: ``None`` / ISO 日期 / 带时区的 ISO 时刻 / ``今天`` ``昨天`` N天前 /
            已结构化的时间事实 / 旧的 epoch 数值。
        anchor_ts: 相对日期（昨天等）用来锚定的消息时刻；没有就只能判未知。
        origin: ``source``（服务端给的）或 ``model``（模型建议，需服务端校验）。

    Returns:
        时间事实字典，永远带 ``kind`` 与 ``precision``，没有可信时间就是 unknown。
    """
    if isinstance(raw, dict):
        return _normalize_fact(raw, origin)
    if raw is None:
        return unknown("", "missing", origin)
    if isinstance(raw, bool):
        return unknown(str(raw), "unparsable", origin)
    if isinstance(raw, (int, float)):
        try:
            value = float(raw)
        except (OverflowError, ValueError, TypeError):
            return unknown(str(raw), "unparsable", origin)
        if not math.isfinite(value) or value <= 0 or value > 4102444800:
            return unknown(str(raw), "out_of_range", origin)
        dt = _local(value)
        # 兼容旧记录：整点是本地零点的 epoch 只可能是"日期被压成了时间"，
        # 真实消息时刻几乎不会恰好落在 00:00:00.000。
        if (dt.hour, dt.minute, dt.second) == (0, 0, 0):
            return _from_date_str(
                dt.date().isoformat(), clock=None, raw=str(raw), origin=origin
            )
        return _fact(
            KIND_EXACT, date=dt.date().isoformat(), clock=dt.strftime("%H:%M"),
            tz=TZ_LABEL, precision=PRECISION_MINUTE, ts=value, raw=str(raw),
            reason="epoch", origin=origin,
        )
    if not isinstance(raw, str):
        return unknown(str(raw), "unparsable", origin)

    text = raw.strip()
    if not text:
        return unknown(raw, "missing", origin)

    match = _DATE_RE.match(text)
    if match:
        return _from_date_str(text, raw=text, origin=origin)

    match = _DATE_CN_RE.match(text)
    if match:
        if anchor_ts is None:
            return unknown(raw, "no_anchor", origin)
        try:
            year = _local(anchor_ts).year
            day = datetime.date(int(year), int(match.group(1)), int(match.group(2)))
        except (TypeError, ValueError, OverflowError):
            return unknown(raw, "unparsable", origin)
        return _from_date_str(day.isoformat(), raw=text, origin=origin)

    match = _CLOCK_RE.match(text)
    if match:
        # 只有钟点、没有日期：猜是哪一天就等于编时间。
        return unknown(raw, "clock_without_date", origin)

    match = _REL_DAY_RE.match(text)
    if match:
        word, hour, minute = match.group(1), match.group(2), match.group(3)
        if anchor_ts is None:
            return unknown(raw, "no_anchor", origin)
        try:
            anchor = _local(anchor_ts).date() - datetime.timedelta(
                days=_REL_OFFSET[word]
            )
        except (TypeError, ValueError, OverflowError):
            return unknown(raw, "no_anchor", origin)
        clock = None
        if hour is not None:
            try:
                h, m = int(hour), int(minute)
            except (TypeError, ValueError):
                return unknown(raw, "unparsable", origin)
            if not (0 <= h <= 23 and 0 <= m <= 59):
                return unknown(raw, "unparsable", origin)
            clock = "%02d:%02d" % (h, m)
        return _from_date_str(
            anchor.isoformat(), clock=clock, raw=text, origin=origin
        )

    match = _N_DAYS_RE.match(text)
    if match:
        if anchor_ts is None:
            return unknown(raw, "no_anchor", origin)
        try:
            anchor = _local(anchor_ts).date() - datetime.timedelta(
                days=int(match.group(1))
            )
        except (TypeError, ValueError, OverflowError):
            return unknown(raw, "no_anchor", origin)
        return _from_date_str(anchor.isoformat(), raw=text, origin=origin)

    try:
        parsed = datetime.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return unknown(raw, "unparsable", origin)
    if parsed.tzinfo is None:
        # 没时区的 datetime 会被机器本地时区解释，来源没说过那是哪个时区。
        return unknown(raw, "naive_datetime", origin)
    offset = parsed.utcoffset() or datetime.timedelta(0)
    if offset != datetime.timedelta(hours=8):
        # 非本地时区：保留日期钟点，但不用它的时区去换成本地钟点，免得又补时间。
        return unknown(raw, "foreign_timezone", origin)
    return _from_date_str(
        parsed.date().isoformat(),
        clock=parsed.strftime("%H:%M"),
        raw=text,
        origin=origin,
    )


def usable(fact) -> bool:
    return isinstance(fact, dict) and fact.get("kind") in (KIND_DATE, KIND_EXACT)


def render_fact(now_ts, fact, *, tz_label=None) -> str:
    """把时间事实渲染成人能读的一句，精度不同说法不同。"""
    if not usable(fact):
        reason = str((fact or {}).get("reason") or "missing")
        return "时间未知（%s）" % reason
    zone = str(tz_label or fact.get("tz") or TZ_LABEL)
    ts = fact.get("ts")
    if ts is None:
        ts = _ts_of(fact.get("date"), fact.get("clock"), fact.get("tz"))
    if ts is None:
        return "时间未知（unparsable_date）"
    word = date_word(now_ts, ts)
    if fact.get("precision") == PRECISION_MINUTE:
        return "%s %s（%s前，本地 %s）" % (
            word, fact.get("clock") or clock_text(ts),
            format_gap_text(float(now_ts) - float(ts)), zone,
        )
    # 日期精度：只报日期，钟点明说没记录，不补 00:00。
    return "%s（%s，钟点未记录，本地 %s）" % (
        word, fact.get("date"), zone,
    )


def render_instant(now_ts, ts, *, tz_label=TZ_LABEL) -> str:
    """一个确定时刻的渲染：本地日期 + 钟点 + 距今多久。"""
    value = float(ts)
    return "%s %s（%s前，本地 %s）" % (
        date_word(now_ts, value),
        clock_text(value),
        format_gap_text(float(now_ts) - value),
        tz_label,
    )


def to_json(fact) -> dict:
    """落库形态：只留可复算字段，不带时间戳缓存。"""
    if not isinstance(fact, dict) or fact.get("kind") == KIND_UNKNOWN:
        return {}
    return {
        "v": VERSION,
        "kind": fact.get("kind"),
        "date": fact.get("date"),
        "clock": fact.get("clock"),
        "tz": fact.get("tz") or TZ_LABEL,
        "precision": fact.get("precision"),
        "raw": fact.get("raw") or "",
        "origin": fact.get("origin") or "source",
    }


def extract_from_text(text, *, anchor_ts=None, origin="source"):
    """从原话里找出明确的时间表达，并给出它在原文里的位置。

    这是事件时间的**生产入口**：普通聊天里"昨天吃火锅"这种说法，
    不需要外部注入字段，也不需要额外一次模型请求。

    Args:
        text: 用户原话。
        anchor_ts: 这条消息的发出时刻（相对日期靠它锚定）。
        origin: 时间事实的来源标记，默认 ``source``。

    Returns:
        ``{fact, span, start, end, has_clock, period, text}``；原话里没有
        明确时间表达时返回 ``None``——不猜。只有钟点没有日期时 ``fact``
        是未知事实，但 ``span`` 仍然给出，供上层判断"原话支持到什么程度"。
    """
    if not isinstance(text, str) or not text.strip():
        return None
    dates = list(_TEXT_DATE_RE.finditer(text))
    clocks = list(_TEXT_CLOCK_RE.finditer(text))
    periods = list(_TEXT_PERIOD_RE.finditer(text))
    # 多个时间表达需要先绑定具体事件，当前读取入口对此保持弃权。
    if len(dates) > 1 or len(clocks) > 1 or len(periods) > 1:
        return None
    date_m = dates[0] if dates else None
    clock_m = clocks[0] if clocks else None
    period_m = periods[0] if periods else None
    if date_m is None and clock_m is None:
        return None
    marks = sorted(
        (m for m in (date_m, period_m, clock_m) if m is not None),
        key=lambda match: match.start(),
    )
    # 日期、时段、钟点须来自连续表达，禁止跨事件或分句拼接。
    if any(text[left.end():right.start()].strip() for left, right in zip(marks, marks[1:])):
        return None
    start = min(m.start() for m in marks)
    end = max(m.end() for m in marks)
    span = text[start:end]
    period = period_m.group("period") if period_m is not None else ""

    if date_m is not None:
        base = parse(date_m.group(0), anchor_ts=anchor_ts, origin=origin)
    else:
        base = unknown(clock_m.group(0), "clock_without_date", origin)

    fact = base
    if usable(base) and clock_m is not None:
        hour, minute = _clock_from_match(clock_m)
        hour = _apply_period(hour, clock_m, period)
        if hour is not None:
            exact = _from_date_str(
                base["date"],
                clock="%02d:%02d" % (hour, minute),
                tz_label=base.get("tz") or TZ_LABEL,
                raw=span,
                origin=origin,
            )
            if usable(exact):
                fact = exact
    return {
        "fact": fact,
        "span": span,
        "start": start,
        "end": end,
        # 原话里到底有没有钟点：上层据此决定模型能不能升到分钟精度。
        "has_clock": bool(
            clock_m is not None and usable(base) and fact.get("precision") == PRECISION_MINUTE
        ),
        "period": period,
        "text": text,
    }


def _clock_from_match(match):
    """从"20:15 / 8点 / 8点半 / 8点20"里取时和分。"""
    hour = match.group("h") or match.group("h2")
    if not hour:
        return None, 0
    try:
        h = int(hour)
    except (TypeError, ValueError):
        return None, 0
    if match.group("half"):
        m = 30
    else:
        raw_m = match.group("mi") or match.group("mi2")
        try:
            m = int(raw_m) if raw_m else 0
        except (TypeError, ValueError):
            m = 0
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None, 0
    return h, m


def _apply_period(hour, match, period):
    """「晚上8点半」是 20:30，不是 08:30：按原话里的时段校正 12 小时制。"""
    if hour is None or not period:
        return hour
    if not match.group("h2"):
        # 写的是 20:15 这种 24 小时制，不再按时段加 12。
        return hour
    if hour < 12 and period in ("下午", "傍晚", "晚上", "夜里", "半夜", "深夜"):
        return hour + 12
    if hour == 12 and period in ("凌晨", "早上", "早晨", "上午"):
        return 0
    return hour


def same_instant(a, b) -> bool:
    """两份时间事实在"各自精度上"是否指同一时刻。"""
    if not usable(a) or not usable(b):
        return False
    if a.get("date") != b.get("date"):
        return False
    if a.get("precision") == PRECISION_MINUTE and b.get("precision") == PRECISION_MINUTE:
        return a.get("clock") == b.get("clock")
    return True


def one_distinct(facts) -> bool:
    """一组成员是否只指向一个时刻（用来判"一致"还是"冲突"）。"""
    rows = [f for f in facts if usable(f)]
    if not rows:
        return True
    dates = {fact.get("date") for fact in rows}
    clocks = {
        fact.get("clock") for fact in rows
        if fact.get("precision") == PRECISION_MINUTE
    }
    return len(dates) == 1 and len(clocks) <= 1
