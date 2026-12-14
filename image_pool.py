"""他最近发过的图：短期图池，给她"存哪张"的判断依据。

每个会话留最近 8 张：时间、引用（url/本地文件）、一句客观描述、消息 id。
存 plugin_data/image_pool.json，重启不丢。
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

try:
    import paths as _paths

    _DATA = Path(_paths.PLUGIN_DATA_DIR)
except Exception:
    _DATA = Path(__import__("tempfile").gettempdir()) / "novira_data"

FILE = _DATA / "image_pool.json"


def _keep() -> int:
    import json
    from pathlib import Path as _P

    try:
        p = _P(__file__).resolve().parent / "reply" / "reply_config.json"
        return max(
            1,
            min(
                50,
                int(
                    json.loads(p.read_text(encoding="utf-8-sig")).get(
                        "image_pool_keep", 8
                    )
                ),
            ),
        )
    except Exception:
        return 8


KEEP = 8


def _load() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass


def image_id(session: str, item: dict) -> str:
    """Identify a real image within its conversation.

    Args:
        session: The private conversation identity.
        item: A received or generated image record.

    Returns:
        A stable opaque ID, without exposing a local path to the model.
    """
    seed = (
        session
        + "|"
        + str(item.get("origin") or "received")
        + "|"
        + str(item.get("message_id") or "")
        + "|"
        + str(item.get("ref") or "")
    )
    return "img:" + hashlib.sha256(seed.encode()).hexdigest()[:16]


def remember(session: str, items: list[dict], origin: str = "received") -> None:
    """Remember observed images with authoritative provenance.

    Args:
        session: The current conversation.
        items: Actual received or sent image records.
        origin: Program-supplied provenance, never inferred from the picture's style.
    """
    if not items:
        return
    data = _load()
    pool = data.setdefault(str(session), [])
    now = time.time()
    for item in items:
        actual_origin = str(item.get("origin") or origin)
        record = {
            "image_id": image_id(str(session), {**item, "origin": actual_origin}),
            "origin": actual_origin,
            "media_kind": str(item.get("media_kind") or "unknown"),
            "ref": str(item.get("ref") or ""),
            "caption": str(item.get("caption") or ""),
            "message_id": str(item.get("message_id") or ""),
            "at": now,
        }
        if item.get("meme_id"):
            record["meme_id"] = item["meme_id"]
        old = next((i for i in pool if i.get("image_id") == record["image_id"]), {})
        pool[:] = [i for i in pool if i.get("image_id") != record["image_id"]]
        pool.append({**old, **record})
    del pool[: -_keep()]
    _save(data)


def list_recent(session: str) -> list[dict]:
    data = _load()
    return list(data.get(str(session), []) or [])


def describe_for_prompt(session: str, limit: int = 6) -> str:
    """给她看的一段话：他最近发过哪几张图。没有就返回空串。"""
    items = list_recent(session)[-limit:]
    if not items:
        return ""
    lines = ["本会话最近图片（来源分别记录，不以画风推断创作者）："]
    for idx, item in enumerate(items, 1):
        when = time.strftime("%H:%M", time.localtime(float(item.get("at") or 0)))
        cap = str(item.get("caption") or "（没有描述）")[:60]
        ident = item.get("image_id") or image_id(str(session), item)
        lines.append(
            f"  {idx}) {ident} {when} 来源={item.get('origin', 'received')} 类型={item.get('media_kind', 'unknown')} {cap}"
        )
    lines.append('他说"存这个/存那张"时，按序号或描述对上哪张；对不上就问他是哪张。')
    return "\n".join(lines)


def resolve(session: str, which: str = "") -> dict | None:
    """他说的是哪张：空=最近一张；数字=序号；其它=按描述匹配。"""
    items = list_recent(session)
    if not items:
        return None
    text = str(which or "").strip()
    if text.startswith("img:"):
        return next(
            (i for i in items if i.get("image_id", image_id(str(session), i)) == text),
            None,
        )
    if not text or text in ("最近一张", "最新一张", "这张", "刚才那张"):
        return items[-1]
    if text.isdigit():
        idx = int(text)
        if 1 <= idx <= len(items):
            return items[idx - 1]
        if 1 <= idx <= len(items):
            return items[-idx]
        return None
    grams = []
    for size in (4, 3, 2):
        for i in range(0, max(0, len(text) - size + 1)):
            grams.append(text[i : i + size])
    grams = [g for g in dict.fromkeys(grams) if len(g) >= 2]
    best, best_score = None, 0
    for item in items:
        cap = str(item.get("caption") or "")
        score = sum(len(g) for g in grams if g in cap)
        if score > best_score:
            best, best_score = item, score
    return best if best_score >= 2 else None


def mark_saved(session: str, ref: str, meme_id: int) -> None:
    """记下：这张图已经收进库里了（对应哪个 id）。"""
    data = _load()
    pool = data.get(str(session), [])
    for item in pool:
        if str(item.get("ref") or "") == str(ref or ""):
            item["meme_id"] = int(meme_id)
    _save(data)


def latest_with_meme(session: str) -> dict | None:
    for item in reversed(_load().get(str(session), []) or []):
        if item.get("meme_id"):
            return item
    return None
