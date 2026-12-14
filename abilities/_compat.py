"""Provide storage paths, memory drafts and callback contracts for QQ actions."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_plugin_dir = str(_Path(__file__).resolve().parent.parent)
if _plugin_dir not in _sys.path:
    _sys.path.insert(0, _plugin_dir)
import paths as _paths

import dataclasses
from pathlib import Path
from typing import Any, Callable

DATA_DIR = _paths.PLUGIN_DATA_DIR


class _Paths:
    @staticmethod
    def avatar_dir() -> Path:
        target = DATA_DIR / "avatars"
        target.mkdir(parents=True, exist_ok=True)
        return target

    @staticmethod
    def data_dir() -> Path:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        return DATA_DIR


paths = _Paths()


@dataclasses.dataclass
class MemoryDraft:
    """Describe an observation before it enters memory processing."""

    kind: str = "event"
    text: str = ""
    subject: str = ""
    subject_key: str = ""
    experienced: bool = True
    importance: float = 0.5
    confidence: float = 0.6
    level: int = 2
    level_reason: str = ""
    level_tags: list[str] = dataclasses.field(default_factory=list)
    platform: str = ""
    source: str = ""
    keywords: list[str] = dataclasses.field(default_factory=list)


SELF_SUBJECT = "self"


def material_label(
    subject: Any, *, subject_ref: str = "", ref_status: str = ""
) -> str:
    """标出这段素材的主体是谁。

    说说和动态是公开的，视角错了就会把「别人对她说的话」写成「她自己的事」。
    所以这里必须分清：是我自己的经历、是别人的、还是没确认的。
    """
    subject = str(subject or "")
    ref = str(subject_ref or "")
    if subject in ("self", "我", "你") or ref.startswith("bot:"):
        return "[主体是我]"
    if ref.startswith("user:") or subject in ("owner", "你"):
        return f"[他人：{subject or '对方'}；不是我的经历]"
    return "[主体未确认；不能直接认领为我的经历]"


def exc_brief(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def memory_work(func: Callable) -> Callable:
    """Pass the callback through to the caller for execution.

    Args:
        func: Callback managed by the caller.

    Returns:
        The original callback.
    """
    return func


async def remember_action(
    plugin: Any,
    event_type: str = "",
    event_id: str = "",
    text: str = "",
    *,
    result: Any = None,
    **kwargs: Any,
) -> None:
    """记「我做过什么」。

    契约按真实调用来：remember_action(plugin, "qzone", fid, description, result={...})。
    先落库再报告成功；落不进去就只记警告，不冒充 recorded。
    """
    try:
        from astrbot.api import logger as _log
    except Exception:
        import logging as _logging

        _log = _logging.getLogger(__name__)

    event = str(event_type or "action")[:40]
    eid = str(event_id or "")[:80]
    # 正文默认截 400 是为了日志可读；发布回执需要完整正文时显式传 full_text，
    # 不能拿「摘要」冒充原始内容。
    full = kwargs.get("full_text")
    if full is not None:
        body = str(full or "")
    else:
        body = str(text or "")[:400]
    extra = {}
    if isinstance(result, dict):
        # 布尔/数字保持原类型，否则 False 会变成字符串 "False" 被当真的读
        extra = {
            str(k)[:30]: (
                v if isinstance(v, (bool, int, float)) else str(v)[:200]
            )
            for k, v in result.items()
        }

    # 调用方传进来的 plugin 通常是 PluginShim：
    #   .store  -> FileStore（只有 JSON kv，没有 SQL 连接）
    #   .memory -> MemoryShim(.store = 主插件的真库)
    # 所以要先往下钻，拿能写 memory_audit 的那个 store。
    store = kwargs.get("store")
    if store is None:
        memory = getattr(plugin, "memory", None)
        store = getattr(memory, "store", None) if memory is not None else None
    if store is None:
        inner = getattr(plugin, "_plugin", None)
        store = getattr(inner, "store", None) if inner is not None else None
    if store is None:
        # 还没钻到 SQL 层：直接用 shim 上的 .store 只可能拿到 FileStore，
        # 那种情况写不了审计，明确报出来，不假装成功。
        store = getattr(plugin, "store", None)
    if store is None or not hasattr(store, "_conn"):
        _log.warning(
            f"[xiaop] action not recorded (no sql store): {event}"
        )
        return

    payload = {
        "kind": "action",
        "event": event,
        "event_id": eid,
        "text": body,
        "text_len": len(body),
        "result": extra,
    }
    try:
        import json as _json
        import time as _time

        con = store._conn()
        try:
            con.execute(
                "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(NULL,?,?,?)",
                (
                    f"action_{event}",
                    _time.strftime("%Y-%m-%dT%H:%M:%S"),
                    _json.dumps(payload, ensure_ascii=False),
                ),
            )
            con.commit()
        finally:
            con.close()
    except Exception as exc:
        _log.warning(
            f"[xiaop] action record failed: {type(exc).__name__}: {exc}"
        )
        return

    _log.info(f"[xiaop] action recorded: {event} {eid}")


