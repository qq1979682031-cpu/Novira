"""情绪相关的可调数值：统一从 plugin_data/affect_config.json 读。

面板「情绪与约定」里改的就是这个文件。原来是写死在代码里的常量，
改了面板不生效——那些数值现在都必须经过这里。
"""

from __future__ import annotations

import json
from pathlib import Path

DEFAULTS = {
    "rate_scale": 0.55,
    "tau_joy": 45.0,
    "tau_anger": 90.0,
    "tau_sadness": 180.0,
    "tau_fear": 60.0,
    "tau_affection": 360.0,
    "tau_aversion": 120.0,
    "tau_desire": 60.0,
    "speak_up_at": 0.30,
    "proactive_anger_gate": 0.45,
}


def _path() -> Path:
    """面板和这里必须是同一个文件：统一走 conf_path。"""
    try:
        try:
            from .conf_path import conf_file
        except ImportError:
            from conf_path import conf_file

        return conf_file("affect_config.json")
    except Exception:
        return Path(__file__).resolve().parent.parent.parent / "plugin_data" / __import__("paths").PLUGIN_NAME / "affect_config.json"


def config() -> dict:
    out = dict(DEFAULTS)
    try:
        raw = json.loads(_path().read_text(encoding="utf-8-sig"))
    except Exception:
        return out
    if isinstance(raw, dict):
        for key in DEFAULTS:
            if key in raw:
                try:
                    out[key] = float(raw[key])
                except (TypeError, ValueError):
                    pass
    return out


def get(key: str, default=None):
    return config().get(key, DEFAULTS.get(key, default))


def tau_minutes(dim: str) -> float:
    return max(1.0, float(get("tau_" + dim, 60.0)))


def speak_up_at() -> float:
    return max(0.0, min(1.0, float(get("speak_up_at", 0.30))))


def proactive_anger_gate() -> float:
    return max(0.0, min(1.0, float(get("proactive_anger_gate", 0.45))))
