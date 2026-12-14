"""新回复路径的本地请求追踪。

不接 injection_trace.py：它的 annotate_units 会按 domain 重写 ref，
正好覆盖掉已统一的共同 memory ref。这里做独立记录，并明确它不是
框架 final hook，也不是供应商抓包。

阶段语义（互斥，不叠加）：
- selection                材料被选中（打包 accepted 之后立即记）
- local_request            最终请求参数形成（build_prompt 完成）
- provider_result_unknown   调用抛出/超时：可能已发出，结果未知
- provider_returned_empty   调用返回但没有文本（不是"没发出"）
- pre_send_failed           确认在发送前就失败（例如没有 provider）
- reply_fallback            用户侧兜底回复（不影响上面的供应商状态）
- success                   供应商返回了非空文本
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

try:
    from .. import paths
except ImportError:
    import paths

TRACE_PATH = os.environ.get(
    "XIAOP_REPLY_TRACE", str(paths.DATA_DIR / "audit" / "reply_trace.jsonl")
)
# 单文件上限，超了就轮转一份 .1
MAX_BYTES = 2 * 1024 * 1024
# 默认开启，可用环境变量关掉
ENABLED = str(os.environ.get("XIAOP_REPLY_TRACE_ENABLED", "1")).lower() not in (
    "0",
    "false",
    "no",
)


def session_hash(session_id: str) -> str:
    """会话标识只留哈希，不把原值写进追踪文件。"""
    seed = str(session_id or "")
    if not seed:
        return ""
    return "s:" + hashlib.sha256(seed.encode("utf-8", "ignore")).hexdigest()[:12]


def request_id(session_id: str, event_key: str, started: float) -> str:
    """一轮一个身份。

    优先用调用方给的真实事件标识（原消息 ID / 接收 ID）；
    没有时退回「会话 + 微秒级起点」，不再靠 int(秒) ——
    那样会把同一秒内的两条不同消息合并成一次请求。
    """
    if event_key:
        seed = f"{session_id}|evt:{event_key}"
    else:
        seed = f"{session_id}|t:{started:.6f}"
    return "req:" + hashlib.sha256(seed.encode("utf-8", "ignore")).hexdigest()[:20]


def _rotate_if_needed(p: Path) -> None:
    try:
        if p.exists() and p.stat().st_size > MAX_BYTES:
            old = p.with_suffix(".jsonl.1")
            if old.exists():
                old.unlink()
            p.replace(old)
    except OSError:
        pass


def _brief(items, limit: int = 12) -> list:
    """取舍明细只留关键字段，避免单行过长。"""
    out = []
    for it in (items or [])[:limit]:
        if isinstance(it, dict):
            out.append(
                {
                    k: it.get(k)
                    for k in (
                        "id",
                        "kind",
                        "ref",
                        "reason",
                        "kept_ref",
                        "alias_kind",
                        "alias_id",
                        "alias_ref",
                        "kept_kind",
                        "kept_id",
                    )
                    if it.get(k) is not None
                }
            )
    return out


def record(
    req_id: str,
    stage: str,
    *,
    kind: str = "private",
    session_id: str = "",
    ids: list | None = None,
    attempt: int = 1,
    note: str = "",
    dropped: list | None = None,
    aliases: list | None = None,
) -> None:
    """写一条阶段记录；失败不抛，追踪不能影响回复。"""
    if not ENABLED:
        return
    try:
        entry = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "req": req_id,
            "stage": stage,
            "kind": kind,
            "session": session_hash(session_id),
            "attempt": int(attempt),
            "ids": [x for x in (ids or []) if type(x) in (int, str)],
            "note": str(note)[:120],
            "dropped": _brief(dropped),
            "aliases": _brief(aliases),
        }
        p = Path(TRACE_PATH)
        p.parent.mkdir(parents=True, exist_ok=True)
        _rotate_if_needed(p)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def read_recent(limit: int = 50) -> list[dict]:
    """只取文件尾部，不整文件读进内存。"""
    p = Path(TRACE_PATH)
    if not p.exists():
        return []
    try:
        with p.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            # 每行约 200 字节，按 400 字节/条估，最多回读 2MB
            back = min(size, min(MAX_BYTES, max(4096, limit * 400)))
            fh.seek(size - back)
            chunk = fh.read().decode("utf-8", "ignore")
    except OSError:
        return []
    lines = [x for x in chunk.split("\n") if x.strip()]
    if back < size and lines:
        lines = lines[1:]  # 第一行可能被截断
    out = []
    for line in lines[-limit:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out
