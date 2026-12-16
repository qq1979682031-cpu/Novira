"""Resolve plugin resources and writable directories from environment, configuration and installation layout."""

from __future__ import annotations

import json
import os
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent
# 插件怎么称呼自己：跟着目录名走（目录叫 novira 就是 novira）
PLUGIN_NAME = PLUGIN_DIR.name
# plugins/<name> → plugins → data → AstrBot(第 2 个上级)
ASTROBOT_ROOT = PLUGIN_DIR.parents[2]

CONFIG_PATH = PLUGIN_DIR / "paths.json"


def _read_config() -> dict:
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


_CFG = _read_config()


def _pick(key: str, env_names: tuple[str, ...], default: Path) -> Path:
    """环境变量优先，其次配置文件，最后默认。"""
    for name in env_names:
        value = os.environ.get(name)
        if value:
            return Path(value).expanduser()
    raw = _CFG.get(key)
    if isinstance(raw, str) and raw.strip():
        return Path(raw.strip()).expanduser()
    return default


def _guess_data_dir() -> Path:
    """数据目录：配置里写的优先；其次挑那个真的有数据的库。"""
    plugin_data = ASTROBOT_ROOT / "data" / "plugin_data" / PLUGIN_NAME

    # 1 插件配置里明确写了 db_path 的，以它为准
    try:
        cfg_path = ASTROBOT_ROOT / "data" / "config" / (PLUGIN_NAME + "_config.json")
        cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        raw = str(cfg.get("db_path") or "").strip()
        if raw:
            candidate = Path(raw).expanduser()
            return candidate.parent
    except (OSError, ValueError):
        pass

    # 2 两个候选都存在时，挑文件大的那个（空库会挡住真库）
    candidates = [d for d in (plugin_data,) if (d / "memory.db").exists()]
    if candidates:
        return max(candidates, key=lambda d: (d / "memory.db").stat().st_size)
    return plugin_data


DATA_DIR = _pick("data_dir", ("XIAOP_DATA_DIR",), _guess_data_dir())
PLUGIN_DATA_DIR = _pick(
    "plugin_data_dir",
    ("XIAOP_PLUGIN_DATA",),
    ASTROBOT_ROOT / "data" / "plugin_data" / PLUGIN_NAME,
)
try:
    _plugin_values = json.loads(
        (ASTROBOT_ROOT / "data" / "config" / (PLUGIN_NAME + "_config.json")).read_text(
            encoding="utf-8-sig"
        )
    )
except (OSError, ValueError):
    _plugin_values = {}
_explicit_db = str(_plugin_values.get("db_path") or "").strip()
MEMORY_DB = _pick(
    "memory_db",
    ("NOVIRA_MEMORY_DB",),
    Path(_explicit_db).expanduser() if _explicit_db else DATA_DIR / "memory.db",
)
PERSONA_DB = _pick(
    "persona_db", ("XIAOP_PERSONA_DB",), ASTROBOT_ROOT / "data" / "data_v4.db"
)
LEGACY_DIR = _pick(
    "legacy_dir",
    ("XIAOP_LEGACY_DIR",),
    ASTROBOT_ROOT / "data" / "plugin_data" / "astrbot_plugin_congling",
)
LEGACY_DB = LEGACY_DIR / "congling.db"
LEGACY_CONFIG = (
    ASTROBOT_ROOT / "data" / "config" / "astrbot_plugin_congling_config.json"
)
PLUGIN_CONFIG = _pick(
    "plugin_config",
    ("XIAOP_PLUGIN_CONFIG",),
    ASTROBOT_ROOT / "data" / "config" / (PLUGIN_NAME + "_config.json"),
)

# 她自己建的目录，不依赖别人
WEB_DIR = PLUGIN_DIR / "web"
ENERGY_CONFIG = PLUGIN_DATA_DIR / "energy_config.json"
PERSONA_CHOICE = PLUGIN_DATA_DIR / "persona_choice.json"
ABILITIES_KV = PLUGIN_DATA_DIR / "abilities_kv.json"
REPLY_DIR = PLUGIN_DIR / "reply"
PROACTIVE_DIR = PLUGIN_DIR / "proactive"
ABILITIES_DIR = PLUGIN_DIR / "abilities"


def ensure_dirs() -> list[str]:
    """把该有的目录建出来，返回新建了哪些。"""
    created = []
    for folder in (PLUGIN_DATA_DIR, DATA_DIR):
        try:
            if not folder.exists():
                folder.mkdir(parents=True, exist_ok=True)
                created.append(str(folder))
        except OSError:
            pass
    return created


def summary() -> dict:
    """自检用：这些路径实际解析成什么。"""
    out = {
        "plugin_dir": str(PLUGIN_DIR),
        "astrbot_root": str(ASTROBOT_ROOT),
        "data_dir": str(DATA_DIR),
        "memory_db": str(MEMORY_DB),
        "memory_db_exists": MEMORY_DB.exists(),
        "plugin_data_dir": str(PLUGIN_DATA_DIR),
        "persona_db": str(PERSONA_DB),
        "persona_db_exists": PERSONA_DB.exists(),
        "config_file": str(CONFIG_PATH),
        "config_exists": CONFIG_PATH.exists(),
    }
    # 只有真的存在旧数据时才报这个路径：新用户装上去不该看到它。
    if LEGACY_DIR.exists():
        out["legacy_dir"] = str(LEGACY_DIR)
    return out


def write_default_config() -> Path:
    """第一次运行时写一份带注释含义的默认配置，方便别人改。"""
    if CONFIG_PATH.exists():
        return CONFIG_PATH
    payload = {
        "data_dir": str(DATA_DIR),
        "memory_db": str(MEMORY_DB),
        "plugin_data_dir": str(PLUGIN_DATA_DIR),
        "persona_db": str(PERSONA_DB),
        "legacy_dir": str(LEGACY_DIR),
    }
    CONFIG_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return CONFIG_PATH


def find_snowluma_root() -> Path:
    """动态找 SnowLuma 数据目录：配置/环境 > AstrBot 兄弟目录 > 各盘常见位置。"""
    env = os.environ.get("XIAOP_SNOWLUMA_ROOT")
    if env:
        return Path(env).expanduser()
    raw = _CFG.get("snowluma_root")
    if isinstance(raw, str) and raw.strip():
        return Path(raw.strip()).expanduser()
    default = ASTROBOT_ROOT.parent / "SnowLuma"
    cands = [default]
    for drive in "CDEFGH":
        root = Path(f"{drive}:\\")
        cands.append(root / "SnowLuma")
        for pat in ("*/03_SnowLuma/SnowLuma", "*/03_SnowLuma/*/SnowLuma", "*/03_SnowLuma/*/*/SnowLuma"):
            try:
                cands.extend(root.glob(pat))
            except OSError:
                pass
    for cand in cands:
        if (cand / "data").is_dir():
            return cand
    return default


SNOWLUMA_ROOT = find_snowluma_root()


def backup_dir() -> Path:
    """Keep a deployed legacy store's existing backups; isolate fresh installs."""
    db = MEMORY_DB.resolve()
    default = PLUGIN_DATA_DIR / "backup"
    if db.parent.parent.name.lower() == "astrbotdeploy" and db.parent.name == PLUGIN_NAME:
        default = db.parent.parent / "backup" / "daily"
    return _pick("backup_dir", ("XIAOP_BACKUP_DIR",), default)
