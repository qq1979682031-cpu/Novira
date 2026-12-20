"""Load response settings and simulation options."""

from __future__ import annotations

try:
    from ..identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import owner_id as _owner_id

import json
import shutil
from pathlib import Path
from typing import Any

try:
    from .. import paths
except ImportError:
    import paths

HERE = Path(__file__).resolve().parent
CONFIG_PATH = Path(paths.PLUGIN_DATA_DIR) / "reply_config.json"
_LEGACY_CONFIG_PATH = HERE / "reply_config.json"
if not CONFIG_PATH.exists() and _LEGACY_CONFIG_PATH.exists():
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(_LEGACY_CONFIG_PATH, CONFIG_PATH)
    except OSError:
        pass

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "reply_enabled": True,
    "unified_speech": True,
    "unified_speech_agent": True,
    "unified_speech_exclude": "",
    "allow_users": [],
    "group_reply_enabled": False,
    "group_allow": [],
    "group_names": [],
    "history_turns": 20,
    "group_context_lines": 6,
    "image_pool_keep": 8,
    "private_quiet_seconds": 0.0,
    "llm_timeout": 25,
    "persona_enabled": False,
    "fallback_enabled": False,
    "fallback_text": "在呢，刚才卡了一下",
    "max_bubbles": 3,
    "max_bubbles_private": 8,
    "max_bubbles_group": 6,
    "quote_probability": 0.08,
    "selftest_on_start": False,
    "session_id": _owner_id(),
    "limit": 10,
    "recall_limit": 6,
    "tick_seconds": 60,
    "log_path": "shadow_log.jsonl",
}


def load_config(path: Path | None = None, *, strict: bool = False) -> dict[str, Any]:
    config = dict(DEFAULTS)
    target = Path(path) if path else CONFIG_PATH
    if target.exists():
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                config.update(raw)
            elif strict:
                raise ValueError("Invalid reply settings")
        except (OSError, json.JSONDecodeError):
            if strict:
                raise
    owner = _owner_id()
    if not owner:
        config["reply_enabled"] = False
    elif not config.get("allow_users"):
        config["allow_users"] = [owner]
    return config


def save_default(path: Path | None = None) -> Path:
    target = Path(path) if path else CONFIG_PATH
    target.write_text(
        json.dumps(DEFAULTS, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return target
