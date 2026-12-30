"""Represent elapsed time and local timestamps in conversation context."""

from __future__ import annotations

import datetime
import math

# 日期词、钟点、间隔写法都从 time_facts 取同一份实现：两处各写一遍迟早会
# 出现"1 小时前"配着另一天的日期。这里只保留"这一轮相对什么时候"的逻辑。
#
# 两种加载方式都要能跑：AstrBot 把插件目录放进 sys.path，于是本模块可能是
# 顶层包 ``reply.timectx``；测试里又常是 ``novira.reply.timectx``。
# 只有 ``..`` 会在顶层包下报 "beyond top-level package"，所以退一层再试。
try:  # pragma: no cover - 由一个探针在两种加载方式下各跑一次
    from ..time_facts import TZ, WEEKDAYS  # noqa: F401
    from ..time_facts import clock_text, date_word, format_gap_text  # noqa: F401
    from ..time_facts import phase_of  # noqa: F401
    from ..time_facts import render_instant as _render_instant
except (ImportError, ValueError, SystemError):  # 顶层包加载
    from time_facts import TZ, WEEKDAYS  # noqa: F401
    from time_facts import clock_text, date_word, format_gap_text  # noqa: F401
    from time_facts import phase_of  # noqa: F401
    from time_facts import render_instant as _render_instant

# 较长交流间隔的默认阈值（秒）。可被配置覆盖。
DEFAULT_GAP_SECONDS = 7200


def _local(ts):
    import datetime as _dt

    return _dt.datetime.fromtimestamp(float(ts), TZ)


def now_text(now_ts) -> str:
    dt = _local(now_ts)
    return "%d年%d月%d日 %s %s" % (
        dt.year,
        dt.month,
        dt.day,
        WEEKDAYS[dt.weekday()],
        dt.strftime("%H:%M"),
    )


def gap_text(now_ts, ts, *, gap_seconds=DEFAULT_GAP_SECONDS, tz_label="Asia/Shanghai"):
    """上一轮交流的完整描述：哪一天、几点、隔了多久。"""
    return "%s %s（%s，%s前）" % (
        date_word(now_ts, ts),
        clock_text(ts),
        _local(ts).strftime("%Y-%m-%d"),
        format_gap_text(float(now_ts) - float(ts)),
    )


last_exchange_text = gap_text


def stamp(now_ts, ts, *, tz_label="Asia/Shanghai") -> str:
    """把一个时刻渲染成本地时间 + 距今多久。

    和 ``now_text`` 用同一个 ``now``，避免两把时钟出现"1 小时前"却写着别的日子。
    时刻不可信时明确说未知，不猜一个钟点。
    """
    value, reason = sane_ts(now_ts, ts)
    if value is None:
        return "时间未知（%s）" % reason
    return _render_instant(now_ts, value, tz_label=tz_label)


# 只给了"昨天"这种日期、没给钟点时，文案必须承认钟点未知。
CLOCK_UNKNOWN = "只知日期、钟点未记录"


def normalize_gap(raw):
    """阈值不合法时用明确默认值，并给出诊断码。"""
    try:
        value = int(float(raw))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_GAP_SECONDS, "default_bad_value"
    if value < 60 or value > 604800:
        return DEFAULT_GAP_SECONDS, "default_out_of_range"
    return value, "ok"


def sane_ts(now_ts, ts):
    """校验上一轮时刻：必须是有限数值、可解析、不在未来、在合理范围内。"""
    try:
        value = float(ts)
    except (TypeError, ValueError):
        return None, "unparsable"
    if not math.isfinite(value):
        return None, "not_finite"
    if value > float(now_ts) + 60:
        return None, "in_future"
    if value <= 0 or value > 4102444800:
        return None, "out_of_range"
    return value, ""


def build(
    now_ts,
    last_ts,
    *,
    gap_seconds=DEFAULT_GAP_SECONDS,
    tz_label="Asia/Shanghai",
    note="",
    last_role="",
    last_other_ts=None,
    last_self_ts=None,
):
    """生成注入提示词的时间块。

    Args:
        now_ts: 本次装配的当前时刻（服务端算一次）。
        last_ts: 当前会话上一轮可核验交流时刻；未知传 None。
        gap_seconds: 较长间隔提示阈值。
        tz_label: 时区标签。
        note: 阈值/渲染诊断码，附在结构里，不进正文。

    Returns:
        ``{text, gap, long_gap, known, reason, gap_note}``。时间异常或缺失时
        ``known=False``，但仍然产出有效的当前时间。
    """
    try:
        now_value = float(now_ts)
    except (TypeError, ValueError):
        now_value = datetime.datetime.now().astimezone().timestamp()
    if not math.isfinite(now_value):
        now_value = datetime.datetime.now().astimezone().timestamp()

    lines = ["【时间现状】", "现在：%s，%s。" % (now_text(now_value), tz_label)]
    base = {
        "text": "",
        "gap": None,
        "long_gap": False,
        "known": False,
        "reason": "",
        "gap_note": str(note or ""),
        "last_role": str(last_role or ""),
    }

    if last_ts is None:
        lines.append("这个会话上一轮交流的时间未知，不要假设是刚刚。")
        base.update(text="\n".join(lines), reason="missing")
        return base

    last_value, reason = sane_ts(now_value, last_ts)
    if last_value is None:
        lines.append(
            "这个会话上一轮交流的时间异常（%s），不要假设是刚刚。" % reason
        )
        base.update(text="\n".join(lines), reason=reason)
        return base

    gap = max(0.0, now_value - last_value)
    lines.append(
        "当前会话上一轮可核验交流：%s。" % gap_text(now_value, last_value)
    )
    # 光给"隔了 3 小时"，模型还是会说"我没有时间感"。换成一句人能感受到的话。
    # 两边都给：谁隔得久，她自己看得出来。
    # 只给一边时，她会把"他晚回"说成"我晚回"。
    for _ts, _label in (
        (last_other_ts, "你"),
        (last_self_ts, "你"),
    ):
        try:
            _val = float(_ts or 0)
        except (TypeError, ValueError):
            _val = 0.0
        if _val <= 0:
            continue
        _ok, _why = sane_ts(now_value, _val)
        if _ok is None:
            continue
        lines.append(
            "%s上一次说话：%s（%s）。"
            % (_label, clock_text(_ok), format_gap_text(max(0.0, now_value - _ok)))
        )

    # 她之前被问"多久没回"时答过"我没有时间流逝的感觉"——事实就在上面，
    # 必须明说可以直接用，否则模型会把它当旁注。
    lines.append(
        "他问「多久没回/隔了多久/现在几点」时，直接用上面的时间和间隔回答，"
        "不要说你没有时间感，也不要用「不知道」回避。"
    )
    # 只给时间事实；"要不要承接上一个话题"由本轮内容和关联事件决定。
    if gap >= float(gap_seconds):
        lines.append(
            "中间隔了较长时间。旧计划只说明当时说要做。未确认结果，别说已经做了或默认仍待办。"
            "按时态判断，不要当成刚刚发生的。"
        )
    base.update(
        text="\n".join(lines),
        gap=gap,
        long_gap=gap >= float(gap_seconds),
        known=True,
        reason="ok",
    )
    return base


