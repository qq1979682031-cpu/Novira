"""情绪链路的退出原因观测（第一步）。

目的：能对一条真实消息回答四个问题——哪句由哪个入口处理、看到了哪些真实
上下文、评估成功与否及退出原因、回答最终拿到了哪份情绪材料。

三条硬约束：

1. **不拖慢回复。** 建表和写入分开。`ensure()` 由入口显式调用一次；`note()`
   只做一次短超时写入（默认 80ms），表不存在或锁冲突立即放弃并计数，不重试、
   不建表、不清理。
2. **不复制聊天正文。** `note()` 物理上不接受正文参数，只接受长度和哈希。
   detail 只允许调用方用代码构造的短诊断串；extra 只保留白名单键。
3. **不假装成功。** `note()` 返回是否真的写进去；`lost()` 给出进程内丢失计数，
   回放和自检可以据此断言，而不是"脚本跑完就当通过"。
"""

from __future__ import annotations

import datetime
import hashlib
import json
import sqlite3
import uuid
from contextlib import closing

TZ = datetime.timezone(datetime.timedelta(hours=8))

# 单次写入最多等这么久，超时即放弃。锁冲突下本函数的延迟上界约等于它。
BUSY_TIMEOUT_S = 0.08

# 每库保留的最大条数。超过后由下一次写入顺手裁掉最旧的。
MAX_ROWS = 5000

# 每写入这么多次触发一次裁剪，避免每条都跑 DELETE。
TRIM_EVERY = 200

STAGES = (
    "entry",
    "prepare",
    "card",
    "parse",
    "validate",
    "apply",
    "inject",
    "final",
)

CODES = (
    "accepted",
    "observed_only",
    "rejected",
    "no_candidate",
    "prepare_failed",
    "no_card",
    "parse_failed",
    "validate_rejected",
    "identity_mismatch",
    "source_stale",
    "future_source",
    "duplicate",
    "skipped_disabled",
    "technical_skip",
    "mood_fresh",
    "baseline_fallback",
    "episode_selected",
    "units_empty",
    "mood_used",
    "mood_empty",
    "errors_dropped",
    "late_dropped",
    "rollback",
    "request_built",
)

# extra 只保留这些键。任何未列出的键在写入前被丢弃。
ALLOWED_EXTRA = frozenset(
    {
        "episode_id",
        "episode_ids",
        "error_code",
        "error_codes",
        "existing_ids",
        "item_index",
        "outcomes",
        "unit_kind",
        "unit_kinds",
        "unit_ids",
        "background_kind",
        "drop_reason",
        "shape",
        "memory_units",
        "emotion",
        "target",
        "transition",
        "effective",
        "confidence",
        "prior_id",
        "has_wish",
        "source_count",
        "topic_key",
        "card_count",
        "raw_len",
        "relevance",
        "desirability",
        "certainty",
        "has_appraisal",
        "mode",
        "profile_affect",
        "rounds",
        "message_ids",
        "request_built",
    }
)

MAX_DETAIL = 300
# extra 先按结构收缩，再整体序列化；绝不对序列化后的字符串做切片。
MAX_EXTRA_ITEMS = 20
MAX_EXTRA_STR = 120
MAX_EXTRA_CHARS = 1200

_lost_writes = 0
_writes_since_trim = 0


def _compact(value, depth=0):
    """把任意值收缩成可 JSON 序列化的短结构。保证不产生坏 JSON。"""
    if depth > 3:
        return "<deep>"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= MAX_EXTRA_STR else value[:MAX_EXTRA_STR] + "…"
    if isinstance(value, (list, tuple)):
        items = list(value)
        head = [_compact(v, depth + 1) for v in items[:MAX_EXTRA_ITEMS]]
        if len(items) > MAX_EXTRA_ITEMS:
            head.append("<+%d more>" % (len(items) - MAX_EXTRA_ITEMS))
        return head
    if isinstance(value, dict):
        out = {}
        for key in list(value)[:MAX_EXTRA_ITEMS]:
            out[str(key)] = _compact(value[key], depth + 1)
        return out
    return str(value)[:MAX_EXTRA_STR]


def _pack_extra(extra) -> str:
    """白名单 + 结构收缩 + 完整序列化。超限时退化成可解析的摘要对象。"""
    if not isinstance(extra, dict) or not extra:
        return ""
    kept = {
        str(k): _compact(v)
        for k, v in extra.items()
        if k in ALLOWED_EXTRA
    }
    if not kept:
        return ""
    text = json.dumps(kept, ensure_ascii=False, default=str)
    if len(text) <= MAX_EXTRA_CHARS:
        return text
    # 超限：保留键与规模，内容退化成摘要，仍然是一段合法 JSON。
    shrunk = {}
    for key, value in kept.items():
        if isinstance(value, list):
            # 计数用原始输入，不能用已经压成 20 项 + 省略标记的缩略值。
            _raw = extra.get(key)
            _count = len(_raw) if isinstance(_raw, (list, tuple)) else len(value)
            shrunk[key] = {
                "_omitted": True,
                "_count": _count,
                "_head": value[:3],
            }
        elif isinstance(value, str):
            shrunk[key] = value[:40] + "…"
        else:
            shrunk[key] = value
    text2 = json.dumps(shrunk, ensure_ascii=False, default=str)
    if len(text2) <= MAX_EXTRA_CHARS:
        return text2
    return json.dumps(
        {
            "_truncated": True,
            "_chars": len(text),
            "_keys": list(kept)[:10],
        },
        ensure_ascii=False,
    )


def new_trace() -> str:
    """一次请求/一条样例的串联标识。由调用方持有并逐层传下去。"""
    return uuid.uuid4().hex[:12]


def digest(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()[:16]


def ensure(path) -> bool:
    """显式建表。只在观测启用时由入口调用一次；关闭态不调用也不建表。"""
    try:
        with closing(sqlite3.connect(str(path), timeout=1.0)) as con, con:
            con.executescript(
                """CREATE TABLE IF NOT EXISTS affect_obs(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                at REAL NOT NULL,
                trace TEXT NOT NULL DEFAULT '',
                stage TEXT NOT NULL,
                code TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                session_id TEXT NOT NULL DEFAULT '',
                message_id TEXT NOT NULL DEFAULT '',
                batch_id TEXT NOT NULL DEFAULT '',
                request_id TEXT NOT NULL DEFAULT '',
                text_len INTEGER,
                text_sha TEXT,
                extra TEXT NOT NULL DEFAULT '');
                CREATE INDEX IF NOT EXISTS idx_affect_obs_trace ON affect_obs(trace,id);
                CREATE INDEX IF NOT EXISTS idx_affect_obs_stage ON affect_obs(stage,code);"""
            )
        return True
    except Exception:
        return False


def note(
    path,
    stage: str,
    code: str,
    *,
    trace: str = "",
    session_id: str = "",
    message_id: str = "",
    batch_id: str = "",
    request_id: str = "",
    text_len=None,
    text_sha: str = "",
    detail: str = "",
    now=None,
    extra: dict | None = None,
) -> bool:
    """最佳努力写一条观测。不建表、不重试、不抛异常。

    Returns:
        真的写进去了返回 True；表不存在/锁超时/任何错误返回 False，
        并累加进程内丢失计数。
    """
    global _lost_writes, _writes_since_trim
    try:
        payload = _pack_extra(extra)
        at = float(now) if now is not None else datetime.datetime.now(TZ).timestamp()
        with closing(sqlite3.connect(str(path), timeout=BUSY_TIMEOUT_S)) as con:
            con.execute(
                "INSERT INTO affect_obs(at,trace,stage,code,detail,session_id,"
                "message_id,batch_id,request_id,text_len,text_sha,extra) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    at,
                    str(trace or ""),
                    str(stage),
                    str(code),
                    str(detail or "")[:MAX_DETAIL],
                    str(session_id or ""),
                    str(message_id or ""),
                    str(batch_id or ""),
                    str(request_id or ""),
                    int(text_len) if text_len is not None else None,
                    str(text_sha or "") or None,
                    payload,
                ),
            )
            con.commit()
        _writes_since_trim += 1
        if _writes_since_trim >= TRIM_EVERY:
            _writes_since_trim = 0
            _trim(str(path))
        return True
    except Exception:
        _lost_writes += 1
        return False


def _trim(path) -> None:
    """保留最近 MAX_ROWS 条。失败就算了，不影响调用方。"""
    try:
        with closing(sqlite3.connect(str(path), timeout=BUSY_TIMEOUT_S)) as con, con:
            con.execute(
                "DELETE FROM affect_obs WHERE id <= "
                "(SELECT MAX(id) FROM affect_obs) - ?",
                (int(MAX_ROWS),),
            )
    except Exception:
        pass


def lost() -> int:
    """进程内观测丢失次数。回放用它断言"没录上"而不是静默。"""
    return int(_lost_writes)


def reset_lost() -> None:
    global _lost_writes
    _lost_writes = 0


def recent(path, *, trace="", stage="", limit=50) -> list[dict]:
    """读回观测。不建表；表不存在返回空。"""
    try:
        with closing(sqlite3.connect(str(path), timeout=BUSY_TIMEOUT_S)) as con:
            con.row_factory = sqlite3.Row
            sql = "SELECT * FROM affect_obs"
            where, args = [], []
            if trace:
                where.append("trace=?")
                args.append(str(trace))
            if stage:
                where.append("stage=?")
                args.append(str(stage))
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY id LIMIT ?"
            args.append(int(limit))
            return [dict(r) for r in con.execute(sql, args).fetchall()]
    except Exception:
        return []


def summary(path) -> dict:
    """按 stage:code 计数，用于看空转分布。"""
    try:
        with closing(sqlite3.connect(str(path), timeout=BUSY_TIMEOUT_S)) as con:
            rows = con.execute(
                "SELECT stage,code,COUNT(*) n FROM affect_obs GROUP BY stage,code ORDER BY n DESC"
            ).fetchall()
            return {"%s:%s" % (s, c): int(n) for s, c, n in rows}
    except Exception:
        return {}


def by_trace(path, trace: str) -> dict:
    """一条链路的分段结果，回放断言用。"""
    rows = recent(path, trace=trace, limit=200)
    return {
        "n": len(rows),
        "stages": [r["stage"] for r in rows],
        "codes": [r["code"] for r in rows],
        "rows": rows,
    }


def has(path, trace: str, stage: str, code: str) -> bool:
    return any(
        r["stage"] == stage and r["code"] == code
        for r in recent(path, trace=trace, limit=200)
    )
