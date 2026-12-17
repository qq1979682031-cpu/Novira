"""Adapt the current plugin instance to the configuration and storage interfaces used by QQ actions."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_plugin_dir = str(_Path(__file__).resolve().parent.parent)
if _plugin_dir not in _sys.path:
    _sys.path.insert(0, _plugin_dir)
import paths as _paths

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DATA_DIR = _paths.PLUGIN_DATA_DIR
KV_PATH = DATA_DIR / "abilities_kv.json"
ABILITIES_CONFIG = DATA_DIR / "abilities_config.json"
_LEGACY_ABILITIES_CONFIG = HERE / "abilities_config.json"
if not ABILITIES_CONFIG.exists() and _LEGACY_ABILITIES_CONFIG.exists():
    try:
        import shutil

        ABILITIES_CONFIG.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(_LEGACY_ABILITIES_CONFIG, ABILITIES_CONFIG)
    except OSError:
        pass

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    # 不写死角色名：空值表示跟随当前人格（见 persona_id 属性）
    "persona_id": "",
    "min_gap_minutes": 90,
    "daily_hour": 20,
    # Use the public qq_extra namespace for capability options.
    "qq_extra": {
        "poke_enabled": False,
        "poke_antipoke": True,
        "poke_talk_probability": 0.45,
        "poke_talk_when_no_antipoke": True,
        "poke_follow_probability": 0.2,
        "poke_cooldown_seconds": 15,
        "poke_notice_in_prompt": True,
        "signature_auto_update": False,
        "signature_interval_hours": 6,
        "profile_card_enabled": False,
        "qzone_auto_post": False,
        "qzone_daily_min": 1,
        "qzone_daily_max": 3,
        "qzone_post_chance": 0.45,
        "qzone_read_others": False,
        "qzone_allow_write": False,
        "qzone_feed_browse": False,
        "qzone_feed_reply": False,
        "qzone_feed_like": False,
        "qzone_write_confirm": True,
        "avatar_allow_user_request": False,
        "avatar_auto_change": False,
    },
}


class Cfg:
    """Read nested settings through dotted keys."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data

    def _get(self, key: str, default: Any = None) -> Any:
        cur: Any = self.data
        for part in str(key or "").split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def get(self, key: str, default: Any = None) -> Any:
        return self._get(key, default)

    def bool(self, key: str, default: bool = False) -> bool:
        value = self._get(key, default)
        return bool(value) if isinstance(value, bool) else default

    def int(self, key: str, default: int = 0) -> int:
        try:
            return int(self._get(key, default))
        except (TypeError, ValueError):
            return default

    def float(self, key: str, default: float = 0.0) -> float:
        try:
            return float(self._get(key, default))
        except (TypeError, ValueError):
            return default

    def str(self, key: str, default: str = "") -> str:
        value = self._get(key, default)
        return str(value) if value is not None else default

    def list(self, key: str, default: list | None = None) -> list:
        value = self._get(key, default)
        return list(value) if isinstance(value, list) else list(default or [])

    @property
    def persona_id(self) -> str:
        """当前用哪张人格：配置优先，空着就跟面板里选的那张走。"""
        configured = str(self.str("persona_id", "") or "").strip()
        if configured:
            return configured
        try:
            from reply import persona_choice as _pc

            for value in (_pc.current_choice(), _pc.default_persona_id()):
                if value:
                    return value
        except Exception:
            pass
        return ""


class FileStore:
    """Persist capability state as local key-value data."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else KV_PATH
        self._data: dict[str, Any] = {}
        self._loaded = False

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._data = raw
        except (OSError, json.JSONDecodeError):
            self._data = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._data, fh, ensure_ascii=False, indent=1)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    async def kv_get(self, key: str, default: Any = None) -> Any:
        self._load()
        return self._data.get(key, default)

    async def kv_set(self, key: str, value: Any) -> None:
        self._load()
        self._data[key] = value
        self._save()


class MemoryShim:
    """Route memory operations through the local memory store."""

    def __init__(self, store: Any = None) -> None:
        self.store = store

    async def relation(self, user_id: str) -> dict[str, Any]:
        return {}

    @property
    def atoms(self):
        return None


class ContextShim:
    """Expose the active model provider and platform through the plugin context."""

    def __init__(self, plugin: Any) -> None:
        self._plugin = plugin

    def get_using_provider(self):
        return getattr(self._plugin, "context", None).get_using_provider()

    def get_provider_by_id(self, provider_id: str):
        return getattr(self._plugin, "context", None).get_provider_by_id(provider_id)

    @property
    def platform_manager(self):
        return getattr(getattr(self._plugin, "context", None), "platform_manager", None)


class ProbeShim:
    """Provide the capability probe expected by the QQ adapter."""

    def present(self, name: str) -> bool:
        return False

    def should_yield(self, name: str) -> bool:
        return False


class PluginShim:
    def __init__(self, plugin: Any, config: dict[str, Any]) -> None:
        self._plugin = plugin
        self.cfg = Cfg(config)
        self.store = FileStore()
        self.memory = MemoryShim(getattr(plugin, "store", None))
        self.context = ContextShim(plugin)
        self.probe = ProbeShim()
        self.qqext = None
        self._current_bot = None
        self._current_event = None
        # Set defaults for integer options read by interaction handlers.
        self.config = self.cfg

    def attach_event(self, event: Any) -> None:
        """OneBot 调用得靠事件上的 bot。"""
        self._current_event = event
        self._current_bot = getattr(event, "bot", None)


def load_abilities_config(path: Path | None = None) -> dict[str, Any]:
    config = dict(DEFAULTS)
    target = Path(path) if path else ABILITIES_CONFIG
    if target.exists():
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                config.update(raw)
        except (OSError, json.JSONDecodeError):
            pass
    return config


def save_abilities_config(path: Path | None = None) -> Path:
    target = Path(path) if path else ABILITIES_CONFIG
    target.write_text(
        json.dumps(DEFAULTS, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return target


def last_run_path(name: str) -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR / f"ability_{name}_last.json"


def last_run(name: str) -> float:
    try:
        data = json.loads(last_run_path(name).read_text(encoding="utf-8"))
        return float(data.get("at") or 0)
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return 0.0


def mark_run(name: str, extra: dict[str, Any] | None = None) -> None:
    payload = {"at": time.time()}
    if extra:
        payload.update(extra)
    try:
        last_run_path(name).write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
    except OSError:
        pass


class AvatarStore:
    """Scoped SQL adapter for avatar data; never replace the shared KV adapter."""

    def __init__(self, memory_store, persona):
        self.memory_store = memory_store
        self.persona = persona
        self.ready = False

    def _connection(self):
        con = self.memory_store._conn()
        if not self.ready:
            con.execute(
                "CREATE TABLE IF NOT EXISTS qq_avatar_pool(id INTEGER PRIMARY KEY,persona_id TEXT NOT NULL,path TEXT,sha1 TEXT,source TEXT,trusted INTEGER,added_by TEXT,added_at INTEGER,last_used_at INTEGER,use_count INTEGER,tags TEXT,note TEXT,UNIQUE(persona_id,sha1))"
            )
            con.commit()
            self.ready = True
        return con

    async def fetch_all(self, sql, parameters=()):
        con = self._connection()
        try:
            rows = con.execute(sql, parameters).fetchall()
            return [
                dict(row) for row in rows if str(row["persona_id"]) == self.persona()
            ]
        finally:
            con.close()

    async def fetch_one(self, sql, parameters=()):
        rows = await self.fetch_all(sql, parameters)
        return rows[0] if rows else None

    async def execute(self, sql, parameters=()):
        con = self._connection()
        try:
            if not sql.lstrip().upper().startswith("INSERT"):
                # Mutations are guarded by the current persona in the SQL itself.
                if "WHERE id=?" in sql:
                    sql += " AND persona_id=?"
                    parameters = tuple(parameters) + (self.persona(),)
            cur = con.execute(sql, parameters)
            con.commit()
            return cur.lastrowid
        finally:
            con.close()
