"""Maintain bounded local conversation history by session."""

from __future__ import annotations

import json
import os
import shutil
import threading
from contextlib import contextmanager
from copy import deepcopy
from functools import wraps
import tempfile
from pathlib import Path
from typing import Any

try:
    from .. import paths
except ImportError:
    import paths

HERE = Path(__file__).resolve().parent
LEGACY_PATH = HERE / "history.json"
DEFAULT_PATH = Path(paths.PLUGIN_DATA_DIR) / "history.json"


def _copy_legacy() -> None:
    if DEFAULT_PATH.exists() or not LEGACY_PATH.exists():
        return
    try:
        DEFAULT_PATH.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(LEGACY_PATH, DEFAULT_PATH)
    except OSError:
        pass


_copy_legacy()
# 每条 = 一轮里的一句话（他说 + 她回）。40 条正好 20 轮，
# 所以以前面板调到 20 以上全是空转。这里放宽到 120 条（约 60 轮）。
MAX_TURNS = 120


def _restore_voice_order(items: list[dict[str, Any]]) -> bool:
    """Move a mid-turn voice receipt after the user message it answered.

    Voice is sent while a turn is still running, so its delivery hook appends
    the assistant row before the turn's user row is written. Text replies do
    not have this path. Only swap that specific adjacent inversion, and leave
    ordinary asynchronous turn order (e.g. the next message arriving while a
    text reply was generating) untouched.
    """
    changed = False
    index = 0
    while index + 1 < len(items):
        current, following = items[index], items[index + 1]
        if (
            current.get("role") == "assistant"
            and current.get("voice") is True
            and following.get("role") == "user"
        ):
            try:
                current_at = float(current.get("at") or 0)
                following_at = float(following.get("at") or 0)
            except (TypeError, ValueError):
                current_at = following_at = 0
            if current_at > 0 and 0 < following_at < current_at:
                items[index], items[index + 1] = following, current
                changed = True
                index = max(0, index - 1)
                continue
        index += 1
    return changed


def _locked(method):
    @wraps(method)
    def run(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return run


@contextmanager
def _writer(path):
    # The module can be imported under two names and old workers may outlive a reload.
    # Lock a stable sibling because the actual data file is atomically replaced.
    with path.with_name(path.name + ".lock").open("a+b") as guard:
        if os.name == "nt":
            import msvcrt
            guard.seek(0)
            msvcrt.locking(guard.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(guard, fcntl.LOCK_EX)
        yield  # closing releases the OS lock even on error


def _key(row):
    role = row.get("role")
    mid = row.get("message_id") or (row.get("user_msg_id") if role == "user" else "")
    return (role, str(mid)) if mid else (role, str(row.get("at")), str(row.get("text")))


def _merge(base, local, disk):
    """Rebase only local edits. Unchanged stale rows must never resurrect cleared history."""
    for sid in base.keys() | local.keys():
        if base.get(sid) == local.get(sid):
            continue
        old = {_key(t): t for t in base.get(sid, [])}
        rows = disk.setdefault(sid, [])
        current = {_key(t): t for t in rows}
        for item in local.get(sid, []):
            key = _key(item)
            if key not in old and key not in current:
                rows.append(item)
                current[key] = item
            elif key in old and key in current and old[key] != item:
                current[key].update({k: v for k, v in item.items() if old[key].get(k) != v})
        if sid not in local:
            rows[:] = [t for t in rows if _key(t) not in old]
            if not rows:
                disk.pop(sid)
        _restore_voice_order(rows)
        del rows[:-MAX_TURNS]
    return disk


class History:
    def __init__(self, path: Path | str | None = None) -> None:
        if path:
            self.path = Path(path)
        else:
            self.path = DEFAULT_PATH
            _copy_legacy()
        self.data: dict[str, list[dict[str, Any]]] = {}
        self._lock = threading.RLock()
        self._base = {}
        self._stamp = None

    def _version(self):
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            return (0,)
        return stat.st_ino, stat.st_mtime_ns, stat.st_size

    def _refresh(self):
        stamp = self._version()
        if stamp == self._stamp:
            return
        raw = json.loads(self.path.read_text(encoding="utf-8-sig")) if stamp != (0,) else {}
        if not isinstance(raw, dict) or any(
            not isinstance(v, list) or any(not isinstance(t, dict) for t in v)
            for v in raw.values()
        ):
            raise ValueError("invalid history format")
        for items in raw.values():
            _restore_voice_order(items)
        base = deepcopy(raw)
        self.data = _merge(self._base, self.data, raw)
        self._base, self._stamp = base, stamp

    @_locked
    def load(self) -> None:
        try:
            self._refresh()
        except (OSError, ValueError):
            # Continue reading the last valid snapshot. Save must validate again.
            return

    def turns(self, session_id: str, limit: int = 20) -> list[dict[str, Any]]:
        self.load()
        out: list[dict[str, Any]] = []
        seen = set()
        for item in self.data.get(str(session_id), []):
            key = (
                item.get("role"),
                item.get("text"),
                item.get("at"),
                item.get("message_id"),
            )
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
        return out[-limit:]

    @_locked
    def append(
        self,
        session_id: str,
        role: str,
        text: str,
        at: float,
        meta: dict | None = None,
    ) -> None:
        """追加一条。

        meta 用来带事件元数据（消息 ID、引用关系、平台、发生时间等）。
        旧条目没有这些字段，读取方必须容忍缺失。
        """
        self.load()
        items = self.data.setdefault(str(session_id), [])
        mid = str(
            (meta or {}).get("message_id") or (meta or {}).get("user_msg_id") or ""
        ) if isinstance(meta, dict) else ""
        if mid and any(
            str(existing.get("message_id") or "") == mid
            and existing.get("role") == role
            for existing in items
        ):
            return
        item = {"role": role, "text": text, "at": at}
        if isinstance(meta, dict) and meta:
            for key in (
                "message_id",
                "sender_id",
                "user_sender_id",
                "original_text",
                "user_msg_id",
                "receive_id",
                "reply_to_user_msg_id",
                "platform",
                "occurred_at",
                "captured_at",
                "session_kind",
                # 主动发送要留下：是自己主动说的、发到哪个会话
                "proactive",
                "greeting",
                "umo",
                # 这条是语音消息（她说话时用了声音，不是打字）
                "voice",
                "voice_scope",
                "action_scope",
                "action_status",
                # 主动消息附带的原始话题来源，供下一轮接住自己的话题
                "proactive_context",
            ):
                if meta.get(key) not in (None, ""):
                    item[key] = meta[key]
        items.append(item)
        if len(items) > MAX_TURNS:
            del items[: len(items) - MAX_TURNS]
        _restore_voice_order(items)

    def last_message_id(self, session_id: str) -> str:
        """最近一条用户消息的身份，供指代消歧用。没有就是空串。"""
        self.load()
        for item in reversed(self.data.get(str(session_id), []) or []):
            if str(item.get("role")) != "user":
                continue
            for key in ("message_id", "user_msg_id", "receive_id"):
                val = str(item.get(key) or "")
                if val:
                    return val
            return ""
        return ""

    @_locked
    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _writer(self.path):
            self._refresh()
            if self.data == self._base:
                return
            self._write()
            self._base, self._stamp = deepcopy(self.data), self._version()

    def _write(self):
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, ensure_ascii=False, indent=1)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def find_by_message_id(self, session_id: str, message_id: str) -> dict | None:
        """按原消息身份找回合，供引用锚点使用。"""
        self.load()
        target = str(message_id or "")
        if not target:
            return None
        for item in reversed(self.data.get(str(session_id), []) or []):
            for key in ("message_id", "user_msg_id", "receive_id"):
                if str(item.get(key) or "") == target:
                    return dict(item)
        return None

    def last_assistant_text(
        self, session_id: str, before_at: float | None = None
    ) -> str:
        """最近一条助手回复的正文，供「你刚刚说了什么」这类追问。"""
        self.load()
        for item in reversed(self.data.get(str(session_id), []) or []):
            if str(item.get("role")) != "assistant":
                continue
            body = str(item.get("text") or "").strip()
            if body:
                return body
        return ""

    def find_assistant_by_text(self, session_id: str, text: str) -> dict | None:
        """按正文找助手回合（用于引用指向助手消息的情况）。"""
        self.load()
        target = str(text or "").strip()
        if not target:
            return None
        for item in reversed(self.data.get(str(session_id), []) or []):
            if str(item.get("role")) != "assistant":
                continue
            if str(item.get("text") or "").strip() == target:
                return dict(item)
        return None


class SessionWindow(History):
    """Bounded in-process continuity for users who disabled persistent history."""

    def __init__(self):
        self.data = {}
        self._lock = threading.RLock()

    def load(self):
        pass

    def save(self):
        for key, rows in self.data.items():
            self.data[key] = rows[-24:]
        while len(self.data) > 64:
            self.data.pop(next(iter(self.data)))
