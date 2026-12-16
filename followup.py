"""Turn a promised private follow-up into a real, auditable delivery."""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path

try:
    from . import paths
except ImportError:
    import paths

FILE = paths.PLUGIN_DATA_DIR / "private_followups.json"

# A promise has a future/commitment marker and lands on private chat.
_PROMISE_RE = re.compile(
    r"(?:我|那|好|嗯|行)[^，。！？!?\n]{0,10}?"
    r"(?:这就|马上|等[会会儿]|待会|一会儿|稍后|回头|现在|去)"
    r"[^，。！？!?\n]{0,12}?(?:私聊|私信|私你)"
    r"|(?:这就|马上|等[会会儿]|待会|一会儿|稍后|回头|现在)"
    r"[^，。！？!?\n]{0,8}?(?:私聊|私信|私你)"
)
_GROUP_PROMISE_RE = re.compile(
    r"(?:我|那|好|嗯|行)[^，。！？!?\n]{0,10}?"
    r"(?:这就|马上|等[会会儿]|待会|一会儿|稍后|回头|现在|去)"
    r"[^，。！？!?\n]{0,8}?(?:群里|群聊)"
    r"[^，。！？!?\n]{0,8}?(?:说|发|回|讲|提|告诉)"
    r"|(?:这就|马上|等[会会儿]|待会|一会儿|稍后|回头|现在)"
    r"[^，。！？!?\n]{0,8}?(?:群里|群聊)"
    r"[^，。！？!?\n]{0,8}?(?:说|发|回|讲|提|告诉)"
)
_NEGATION_RE = re.compile(
    r"(?:不|别|没|不要|不用|不用再|谁|哪)[^，。！？!?\n]{0,4}?(?:私聊|私信|私你|群里|群聊)"
)


def find_promise(text: str) -> str:
    """Return the promised sentence, or an empty string."""
    body = str(text or "")
    if not any(word in body for word in ("私聊", "私信", "私你", "群里", "群聊")):
        return ""
    for sentence in re.split(r"(?<=[。！？!?])", body):
        if (_PROMISE_RE.search(sentence) or _GROUP_PROMISE_RE.search(sentence)) and not _NEGATION_RE.search(sentence):
            return sentence.strip()
    return ""


def remove_promises(text: str) -> str:
    """Remove promised private-follow-up sentences, keeping the other content."""
    body = str(text or "")
    kept = []
    for sentence in re.split(r"(?<=[。！？!?])", body):
        if sentence.strip() and find_promise(sentence):
            continue
        if sentence.strip():
            kept.append(sentence.strip())
    return "".join(kept).strip()


def _load() -> list[dict]:
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def _save(items: list[dict]) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    temp = FILE.with_name(FILE.name + ".tmp")
    temp.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(FILE)


def enqueue(umo: str, text: str, *, source: str = "", at: float | None = None) -> dict:
    items = _load()
    item = {
        "id": uuid.uuid4().hex,
        "status": "scheduled",
        "created_at": time.time(),
        "at": float(at if at is not None else time.time()),
        "umo": str(umo),
        "text": str(text or "").strip(),
        "source": str(source or "")[:160],
        "attempts": 0,
    }
    items.append(item)
    _save(items[-100:])
    return item


def due(now: float | None = None) -> list[dict]:
    now = float(now if now is not None else time.time())
    return sorted(
        [
            item
            for item in _load()
            if item.get("status", "scheduled") == "scheduled"
            and float(item.get("at") or 0) <= now
        ],
        key=lambda item: float(item.get("at") or 0),
    )


def finish(item_id: str, ok: bool, max_retries: int = 3) -> None:
    items = _load()
    keep = []
    for item in items:
        if item.get("id") != item_id:
            keep.append(item)
            continue
        if ok:
            continue
        try:
            item["attempts"] = int(item.get("attempts") or 0) + 1
        except (TypeError, ValueError):
            item["attempts"] = 1
        try:
            limit = max(1, int(max_retries))
        except (TypeError, ValueError):
            limit = 3
        if item["attempts"] < limit:
            keep.append(item)
    _save(keep)
