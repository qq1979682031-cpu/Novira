"""Load independent settings for contact simulation and message delivery.

Delivery requires explicit activation and a permitted destination.
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_plugin_dir = str(_Path(__file__).resolve().parent)
for _up in (0, 1):
    _cand = str(_Path(_plugin_dir).parents[_up - 1]) if _up else _plugin_dir
    if (_Path(_cand) / "paths.py").exists():
        _plugin_dir = _cand
        break
if _plugin_dir not in _sys.path:
    _sys.path.insert(0, _plugin_dir)
import paths as _paths

import json
import shutil
from pathlib import Path
from typing import Any

from .scorer import DEFAULTS

HERE = Path(__file__).resolve().parent
CONFIG_PATH = Path(_paths.PLUGIN_DATA_DIR) / "shadow_config.json"
LIVE_CONFIG_PATH = Path(_paths.PLUGIN_DATA_DIR) / "live_config.json"
for _legacy, _target in (
    (HERE / "shadow_config.json", CONFIG_PATH),
    (HERE / "live_config.json", LIVE_CONFIG_PATH),
):
    if not _target.exists() and _legacy.exists():
        try:
            _target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(_legacy, _target)
        except OSError:
            pass

# Simulation never delivers messages.
SHADOW_DEFAULTS: dict[str, Any] = dict(DEFAULTS)
SHADOW_DEFAULTS.update(
    {
        "enabled": False,  # 影子总开关，只影响是否记录
        "send_enabled": False,  # Disabled for simulation.
        # Session and unanswered-message limits.
        "per_session_cap": 3,
        "unanswered_limit": 5,
        "tick_seconds": 60,
        "log_path": "shadow_log.jsonl",
        "state_path": "shadow_state.json",
        # Read-only archive used by the optional compatibility adapter.
        "legacy_db": str(_paths.LEGACY_DB),
        # Historical session key, independent of the selected persona.
        "legacy_persona_id": "ling",
    }
)


def load_config(path: Path | None = None) -> dict[str, Any]:
    """读配置；文件不存在就用默认值。坏文件不抛，回退默认。"""
    config = dict(SHADOW_DEFAULTS)
    target = Path(path) if path else CONFIG_PATH
    if target.exists():
        try:
            raw = json.loads(target.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                config.update(raw)
        except (OSError, json.JSONDecodeError):
            pass
    return config


def save_default_config(path: Path | None = None) -> Path:
    """把默认配置写出去，方便人工改。"""
    target = Path(path) if path else CONFIG_PATH
    target.write_text(
        json.dumps(SHADOW_DEFAULTS, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return target


# Live delivery is opt-in and scoped to permitted sessions.
LIVE_DEFAULTS: dict[str, Any] = dict(SHADOW_DEFAULTS)
LIVE_DEFAULTS.update(
    {
        "enabled": False,
        "send_enabled": False,
        "session_allowlist": [],
        "cooldown_minutes": 30,
        "score_threshold": 60,
        "wait_max_attempts": 3,
        "wait_interval_seconds": 900,
        "wait_targets": [],
        "live_state_path": "live_state.json",
        "live_log_path": "live_log.jsonl",
        "max_text_chars": 60,
    }
)


def load_live_config(path: Path | None = None) -> dict[str, Any]:
    config = dict(LIVE_DEFAULTS)
    target = Path(path) if path else LIVE_CONFIG_PATH
    if target.exists():
        try:
            raw = json.loads(target.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                config.update(raw)
        except (OSError, json.JSONDecodeError):
            pass
    return config


def live_file(config: dict[str, Any], key: str, data_dir: Path | str | None = None) -> Path:
    """Resolve the same delivery files for the scheduler, inbound events and panel."""
    if key not in ("live_state_path", "live_log_path"):
        raise ValueError(key)
    path = Path(config.get(key) or LIVE_DEFAULTS[key])
    return path if path.is_absolute() else Path(data_dir or _paths.PLUGIN_DATA_DIR) / path


def save_live_config(path: Path | None = None) -> Path:
    target = Path(path) if path else LIVE_CONFIG_PATH
    target.write_text(
        json.dumps(LIVE_DEFAULTS, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return target
