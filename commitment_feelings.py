"""约定没兑现时，把"失望"真的记进情绪账本。

只做一件事：给「到期没做到」这件事落一条情绪读数和贡献，然后按现有规则
重算当前状态。事件身份用 commitment:<id>:<到期日>，同一件事不会记两遍。
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

def _ledger():
    try:
        from . import affect_ledger as ledger
    except (ImportError, ValueError, SystemError):
        import affect_ledger as ledger
    return ledger


def live_scope(db_path):
    """真正在用的心境命名空间。

    以前这里写死了一个 `owner:<qq号>`，可现网的心境是按
    persona_id/persona_sha256/owner_id/session_id 算的 sha256，
    于是"失望"全落进了一个没人读的假命名空间——记了，但没人看见。
    现在以 affect_current 里最近一次更新的那行为准；没有就返回空。
    """
    try:
        with closing(sqlite3.connect(db_path, timeout=10)) as con:
            row = con.execute(
                "SELECT scope_key FROM affect_current "
                "ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
    except sqlite3.Error:
        return ""
    return str(row[0]) if row and row[0] else ""


def note_disappointment(
    db_path, commitment_id, due_date, now_ts, strength=0.25, rate=0.5, scope=""
):
    """落一条失望。已经记过就跳过。返回 True 表示这次真的写了。

    ``strength`` 是这一下的分量，``rate`` 是要从现状往这个分量走多少
    （0.5 ≈ 走到一半）。原来是 0.02，等于只动 2%，写进去也看不出来。
    """
    scope = str(scope or "") or live_scope(db_path)
    if not scope:
        return False
    ledger = _ledger()
    event_key = "commitment:%s:%s" % (commitment_id, due_date)
    with closing(sqlite3.connect(db_path, timeout=10)) as con, con:
        con.row_factory = sqlite3.Row
        prior = con.execute(
            "SELECT 1 FROM affect_readings WHERE scope_key=? AND event_key=?",
            (scope, event_key),
        ).fetchone()
        if prior:
            return False
        try:
            ledger.note_event(
                con,
                scope=scope,
                event_key=event_key,
                occurred_at=now_ts,
                source_kind="commitment_overdue",
            )
            verdict = ledger.admit(
                con,
                scope=scope,
                event_key=event_key,
                source_kind="commitment_overdue",
                occurred_at=now_ts,
                request_id="commitment:%s" % commitment_id,
            )
            if not (isinstance(verdict, dict) and verdict.get("ok")):
                return False
            reading_id = ledger.add_reading(
                con,
                scope=scope,
                event_key=event_key,
                source_kind="commitment_overdue",
                target="",
                explanation="答应过的事到期没做到",
                event_vars={"sadness": float(strength)},
                confidence=0.6,
                created_at=now_ts,
                occurred_at=now_ts,
                request_id="commitment:%s" % commitment_id,
            )
            ledger.put(
                con,
                scope=scope,
                event_key=event_key,
                source_kind="commitment_overdue",
                dims={"sadness": float(strength)},
                rate=max(0.05, min(1.0, float(rate))),
                tau={d: 6.0 * 3600 for d in
                     ("joy", "anger", "sadness", "fear", "affection",
                      "aversion", "desire")},
                target_mode="shape",
                applied_at=now_ts,
                reading_id=reading_id,
                origin="commitment",
            )
            ledger.rebuild(con, scope=scope, identity=None, now=now_ts, write=True)
        except (sqlite3.Error, ValueError, KeyError, TypeError):
            return False
    return True


def note_recovered(db_path, commitment_id, due_date, now_ts, scope=""):
    """补上了：把这条失望撤掉，情绪回落。"""
    scope = str(scope or "") or live_scope(db_path)
    if not scope:
        return False
    ledger = _ledger()
    event_key = "commitment:%s:%s" % (commitment_id, due_date)
    with closing(sqlite3.connect(db_path, timeout=10)) as con, con:
        try:
            ledger.revoke(
                con,
                scope=scope,
                event_key=event_key,
                source_kind="commitment_overdue",
            )
            ledger.rebuild(con, scope=scope, identity=None, now=now_ts, write=True)
        except (sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
            return False
    return True


def current_sadness(db_path, scope=""):
    scope = str(scope or "") or live_scope(db_path)
    if not scope:
        return (None, None)
    with closing(sqlite3.connect(db_path, timeout=10)) as con:
        row = con.execute(
            "SELECT sadness,intensity FROM affect_current WHERE scope_key=? "
            "ORDER BY updated_at DESC LIMIT 1",
            (scope,),
        ).fetchone()
        return (float(row[0]), float(row[1])) if row else (None, None)
