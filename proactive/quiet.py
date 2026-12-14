# -*- coding: utf-8 -*-
"""静音时段：默认跟随精力作息，手填优先。

规则（你明确要求）：
- 没手填 → 用精力作息推导（sleep 点 ~ wake 点）
- 手填有效 → 以它为硬约束，自动低谷不再叠加
- 清空 → 回到自动
- 跨午夜正常支持
- 非法格式 → 明确拒绝，不保存成全天静音
"""

import json
import math
import time
from pathlib import Path

def _energy_conf_path() -> Path:
    """复用 energy 模块自己的配置路径，不在这里再写一份绝对路径。"""
    try:
        # CONFIG_PATH 在 energy.model 里，energy/__init__.py 并不导出
        from energy import model as _energy_model

        p = getattr(_energy_model, "CONFIG_PATH", None)
        if p:
            return Path(p)
    except Exception:
        pass
    return Path(__import__("paths").PLUGIN_DATA_DIR) / "energy_config.json"

# 精力默认作息（读不到配置时用）
DEFAULT_SCHEDULE = {"sleep": 5, "wake": 14}


def _energy_schedule() -> dict:
    try:
        data = json.loads(_energy_conf_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    sched = data.get("schedule")
    if not isinstance(sched, dict):
        sched = {}
    out = dict(DEFAULT_SCHEDULE)
    for key in ("sleep", "wake"):
        try:
            val = int(sched.get(key, out[key]))
            if 0 <= val <= 23:
                out[key] = val
        except (TypeError, ValueError):
            pass
    return out


def parse_spec(spec: str) -> tuple[int, int] | None:
    """解析 "HH:MM-HH:MM"，非法返回 None。"""
    text = str(spec or "").strip()
    if not text or "-" not in text:
        return None
    left, _, right = text.partition("-")
    try:
        sh, sm = [int(x) for x in left.strip().split(":")]
        eh, em = [int(x) for x in right.strip().split(":")]
    except (ValueError, AttributeError):
        return None
    if not (0 <= sh <= 23 and 0 <= eh <= 23 and 0 <= sm <= 59 and 0 <= em <= 59):
        return None
    return (sh * 60 + sm, eh * 60 + em)


def is_valid_spec(spec: str) -> bool:
    return parse_spec(spec) is not None


# 相对低谷的判定比例：低于 (min + (max-min)*ratio) 的小时算睡眠
LOW_RATIO = 0.3
# 曲线起伏小于这个值就认为「没有明显低谷」
FLAT_SPAN = 5.0


def _load_energy() -> dict:
    try:
        return json.loads(_energy_conf_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def curve_window(ratio: float = LOW_RATIO) -> tuple[str, str]:
    """按曲线低谷推导睡眠窗口。

    返回 (spec, why)；spec 为空表示推不出来，调用方回退 schedule。
    要求恰好 24 个有限数值点——缺数据不补成睡眠。
    """
    data = _load_energy()
    curve = data.get("curve")
    if not isinstance(curve, list):
        return "", "no_curve"
    # 与原模型契约一致：恰好 24 点
    if len(curve) != 24:
        return "", "curve_length_%d" % len(curve)

    vals = []
    for x in curve:
        try:
            v = float(x)
        except (TypeError, ValueError):
            return "", "invalid_curve"
        if not math.isfinite(v):
            return "", "non_finite_curve"
        if v < 0.0 or v > 100.0:
            return "", "curve_out_of_range"
        vals.append(v)

    lo, hi = min(vals), max(vals)
    if hi - lo < FLAT_SPAN:
        return "", "flat_curve"

    threshold = lo + (hi - lo) * float(ratio)

    n = 24
    low = [v < threshold for v in vals]
    if all(low):
        return "", "all_low"
    if not any(low):
        return "", "no_low"

    start = 0
    for i in range(n):
        if not low[i]:
            start = (i + 1) % n
            break

    # 相同长度时取起点更早的那段，保证结果确定
    best = None  # (length, begin)
    i = 0
    while i < n:
        idx = (start + i) % n
        if low[idx]:
            j = i
            while j < n and low[(start + j) % n]:
                j += 1
            length = j - i
            if best is None or length > best[0] or (
                length == best[0] and idx < best[1]
            ):
                best = (length, idx)
            i = j
        else:
            i += 1

    if best is None or best[0] <= 0:
        return "", "no_segment"

    begin = best[1]
    end = (begin + best[0]) % n
    return "%02d:00-%02d:00" % (begin, end), "curve_below_%d" % int(threshold)


def auto_window() -> str:
    """推导静音窗口：优先按曲线低谷，推不出来回退作息配置。"""
    spec, why = curve_window()
    if spec:
        return spec
    sched = _energy_schedule()
    return f"{sched['sleep']:02d}:00-{sched['wake']:02d}:00"


def effective_quiet(manual: str) -> tuple[str, str]:
    """返回 (实际生效的 spec, 来源)。

    来源取值：
    - manual    用户手填且有效
    - auto      未手填，跟随精力作息
    - invalid   手填格式非法（上层应拒绝保存，这里退回自动并报原因）
    """
    text = str(manual or "").strip()
    if not text:
        return auto_window(), "auto"
    if parse_spec(text) is None:
        return auto_window(), "invalid"
    return text, "manual"


def in_window(spec: str, now: float | None = None) -> bool:
    """现在是否落在窗口内。跨午夜正常处理。"""
    parsed = parse_spec(spec)
    if parsed is None:
        return False
    moment = time.localtime(now or time.time())
    current = moment.tm_hour * 60 + moment.tm_min
    start, end = parsed
    if start == end:
        return False              # 空窗口 = 不静音
    if start < end:
        return start <= current < end
    # 跨午夜：例如 23:00-07:00
    return current >= start or current < end


def _reason_text(sched: dict, source: str) -> str:
    if source == "manual":
        return "你手动设置的时间段"
    if source == "invalid":
        return "手填格式不对，已退回自动"
    spec, why = curve_window()
    if spec:
        return "跟随精力曲线低谷（低于阈值 " + why.replace("curve_below_", "") + " 的小时）"
    fallback = {
        "no_curve": "没有曲线数据",
        "invalid_curve": "曲线格式不对",
        "flat_curve": "曲线太平坦，看不出低谷",
        "all_low": "整条曲线都偏低",
        "no_low": "曲线里没有低谷",
        "no_segment": "找不到连续低谷",
        "non_finite_curve": "曲线里有非有限数值",
        "curve_out_of_range": "曲线数值超出 0-100",
    }.get(why, why)
    if why.startswith("curve_length_"):
        fallback = "曲线不是恰好 24 点（实际 %s 点）" % why.rsplit("_", 1)[-1]
    return (
        "跟随精力作息（%d 点睡、%d 点醒，因为%s）"
        % (sched["sleep"], sched["wake"], fallback)
    )


def describe(manual: str, now: float | None = None) -> dict:
    """给界面用：显示实际生效时段和原因。"""
    spec, source = effective_quiet(manual)
    sched = _energy_schedule()
    return {
        "spec": spec,
        "source": source,
        "active_now": in_window(spec, now),
        "sleep_hour": sched["sleep"],
        "wake_hour": sched["wake"],
        "reason": _reason_text(sched, source),
    }
