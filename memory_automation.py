"""有凭证的自动收录和限额重处理；不把失败、沉默、格式合格当成事实正确。"""

import copy
from contextlib import closing

try:
    from .identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import owner_id as _owner_id
import hashlib
import json
import os
import sqlite3
import time
try:
    import httpx
except ImportError:  # pragma: no cover
    from .soft_deps import Missing as _Missing

    httpx = _Missing("httpx")
from .budget_http import (
    BudgetHTTP,
    BudgetBlocked,
    BudgetRequestUnknown,
    BudgetAccountingError,
)
from .job_admission import JobAdmission
from datetime import datetime, timedelta, timezone

try:
    from .candidate_intake import ingest_card, prepare_card
    from . import extractor
except ImportError:
    from candidate_intake import ingest_card, prepare_card
    import extractor


def dumps(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True)


def digest(x):
    return hashlib.sha256(dumps(x).encode()).hexdigest()


def batch_key(turns):
    return "batch:" + digest(
        [
            {
                "session": t.get("session_id"),
                "sender": t.get("user_sender_id"),
                "message": str(t.get("user_msg_id") or t.get("receive_id") or ""),
                "user": t.get("user"),
                "assistant": t.get("assistant"),
                "occurred_at": t.get("occurred_at"),
            }
            for t in turns
        ]
    )


class RecoveryTurns(list):
    """A memory-only retry, never an independent new conversation."""


def safe_group(turns):
    if not isinstance(turns, list) or not turns or not all(isinstance(t, dict) for t in turns):
        return False
    owner = str(_owner_id() or "")
    first = turns[0]
    if first.get("scene_persona"):
        from .identity_who import persona_id
        if first["scene_persona"] != persona_id():
            return False
    kind, session = first.get("session_kind"), str(first.get("session_id") or "")
    if not owner or not ((kind == "private" and session == owner)
                         or (kind == "group" and session.startswith("group:") and len(session) > 6)):
        return False
    ids = {str(t.get("user_msg_id") or "") for t in turns}
    return "" not in ids and len(ids) == len(turns) and all(
        str(t.get("user_sender_id")) == owner and t.get("session_kind") == kind
        and str(t.get("session_id")) == session and t.get("platform") == first.get("platform")
        and t.get("scene_persona") == first.get("scene_persona")
        and str(t.get("user") or "").strip() for t in turns)


def split_once(db, key, turns, now):
    """Only a confirmed, settled length stop qualifies. Never replay an uncertain send."""
    if len(turns) < 2 or not safe_group(turns) or batch_key(turns) != key:
        return []
    row = db.execute(
        "SELECT j.payload FROM memory_retry_jobs j JOIN memory_model_budget b "
        "ON j.budget_request_key=b.request_key WHERE j.kind='batch' AND j.job_key=? "
        "AND j.state='inflight' AND j.attempts>0 AND b.state='settled' AND b.purpose='extract'",
        (key,)).fetchone()
    if not row:
        return []
    original = json.loads(row[0])
    if original.get("split_from") or original.get("turns") != turns:
        return []
    half = len(turns) // 2
    children = []
    for group in (turns[:half], turns[half:]):
        child = batch_key(group)
        inserted = db.execute(
            "INSERT OR IGNORE INTO memory_retry_jobs(job_key,kind,payload,state,due_at,updated_at) "
            "VALUES(?,'batch',?,'queued_extract',?,?)",
            (child, dumps({"turns": group, "split_from": key}), now, now))
        if inserted.rowcount:
            children.append(child)
    return children


class MemoryAutomation:
    def __init__(self, store, enabled=True, daily_limit=24, ledger=None, budget=None):
        self.store = store
        self.enabled = bool(enabled and store.eval_enabled)
        self.daily_limit = max(0, min(24, int(daily_limit)))
        self.ledger = ledger
        self.budget = budget
        self.gate = None
        if not self.enabled and self.budget is None:
            return
        c = store._conn()
        c.executescript("""
        CREATE TABLE IF NOT EXISTS memory_source_turns(
          source_key TEXT PRIMARY KEY,payload TEXT NOT NULL,state TEXT NOT NULL,created_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS memory_retry_jobs(
          id INTEGER PRIMARY KEY,job_key TEXT UNIQUE NOT NULL,kind TEXT NOT NULL,payload TEXT NOT NULL,
          state TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,due_at REAL NOT NULL,
          result TEXT,updated_at REAL NOT NULL,ledger_task_key TEXT);
        CREATE TABLE IF NOT EXISTS memory_retry_calls(
          id INTEGER PRIMARY KEY,job_id INTEGER,day TEXT NOT NULL,started_at REAL NOT NULL,usage TEXT,outcome TEXT);
        """)
        cols = {r[1] for r in c.execute("PRAGMA table_info(memory_retry_jobs)")}
        if "ledger_task_key" not in cols:
            c.execute("ALTER TABLE memory_retry_jobs ADD COLUMN ledger_task_key TEXT")
        # 进程中断后不盲目重发可能已付费的请求；保留现场，后续新消息仍正常运行。
        c.execute(
            "UPDATE memory_retry_jobs SET state='deferred',result='interrupted_request_unknown' WHERE state='inflight' AND updated_at<?"
            + (
                " AND budget_request_key IS NULL"
                if "budget_request_key" in cols
                else ""
            ),
            (time.time() - 600,),
        )
        # Recover legacy queued sources covered by an already-issued batch.
        for job in c.execute(
            "SELECT payload,state FROM memory_retry_jobs WHERE kind='batch' AND state NOT IN ('queued_extract','waiting_budget')"
        ).fetchall():
            try:
                for turn in json.loads(job[0]).get("turns", []):
                    key = digest(
                        [
                            turn.get("session_id"),
                            str(turn.get("user_msg_id")),
                            turn.get("assistant"),
                        ]
                    )
                    c.execute(
                        "UPDATE memory_source_turns SET state=? WHERE source_key=? AND state='queued'",
                        ("processing" if job[1] == "processing" else "processed", key),
                    )
            except (ValueError, TypeError, AttributeError):
                continue
        c.execute(
            "UPDATE memory_retry_jobs SET state='deferred',result='interrupted_batch_result_unknown' "
            "WHERE kind='batch' AND state='processing'"
        )
        c.commit()
        c.close()

    def capture(self, turn):
        if not self.enabled and self.budget is None:
            return
        owner = _owner_id()
        kind = str(turn.get("session_kind") or "")
        if str(turn.get("user_sender_id")) != owner or not turn.get("user_msg_id"):
            return
        session = str(turn.get("session_id") or "")
        if kind == "private":
            if session != owner:
                return
        elif kind == "group":
            # 群里只收"他本人说的"那一轮；别人的话不进抽取。
            if not session.startswith("group:"):
                return
        else:
            return
        key = digest(
            [turn["session_id"], str(turn["user_msg_id"]), turn.get("assistant")]
        )
        c = self.store._conn()
        c.execute(
            "INSERT OR IGNORE INTO memory_source_turns VALUES(?,?,'queued',?)",
            (key, dumps(turn), time.time()),
        )
        c.commit()
        c.close()

    def recover_turns(self):
        if not self.enabled and self.budget is None:
            return []
        c = self.store._conn()
        rows = c.execute(
            "SELECT payload FROM memory_source_turns WHERE state='queued' ORDER BY created_at LIMIT 30"
        ).fetchall()
        c.close()
        return [json.loads(r["payload"]) for r in rows]

    def next_extract_turns(self):
        """Read a previously registered unsent batch without changing its grouping.

        Returns:
            Original turns, [] when empty, or None while the batch is not due.
        """
        if self.budget is None:
            return []
        con = self.store._conn()
        try:
            row = con.execute(
                "SELECT job_key,payload, (due_at<=? AND (state='queued_extract' OR "
                "COALESCE(julianday(budget_next_at),0)<=julianday('now'))) AS ready "
                "FROM memory_retry_jobs WHERE kind='batch' AND attempts<2 AND "
                "(state='queued_extract' OR (state='waiting_budget' AND budget_purpose='extract')) "
                "AND (? OR CASE WHEN json_valid(payload) THEN json_type(payload,'$.split_from') IS NULL ELSE 1 END) "
                "ORDER BY ready DESC,id LIMIT 1", (time.time(), bool(self.enabled and self.daily_limit))
            ).fetchone()
            if not row:
                return []
            if not row["ready"]:
                return None
            data = json.loads(row["payload"])
            turns = data.get("turns", [])
            if data.get("split_from"):
                if not self.enabled or not self.daily_limit:
                    return []
                if not safe_group(turns) or batch_key(turns) != row["job_key"]:
                    con.execute("UPDATE memory_retry_jobs SET state='deferred',result=? WHERE job_key=? "
                                "AND state IN ('queued_extract','waiting_budget')",
                                (dumps({"error":"recovery_scope_mismatch"}), row["job_key"]))
                    con.commit()
                    return []
                return RecoveryTurns(turns)
            return turns
        finally:
            con.close()

    def begin_batch(self, turns):
        """Persist unsent work; actual claiming occurs with token reservation.

        Args:
            turns: Captured source turns with immutable IDs and timestamps.

        Returns:
            Stable batch key; no attempt, call or source state is consumed.
        """
        if not self.enabled and self.budget is None:
            return None
        key = batch_key(turns)
        c = self.store._conn()
        try:
            c.execute(
                "INSERT OR IGNORE INTO memory_retry_jobs(job_key,kind,payload,state,due_at,updated_at) VALUES(?,'batch',?,'queued_extract',?,?)",
                (key, dumps({"turns": turns}), time.time(), time.time()),
            )
            c.commit()
            return key
        finally:
            c.close()

    def finish_batch(self, key, turns, error, raw, usage):
        if (not self.enabled and self.budget is None) or not key:
            return
        now = time.time()
        outcome = {"error": error, "raw_output": raw, "usage": usage}
        with closing(self.store._conn()) as c, c:
            c.execute("BEGIN IMMEDIATE")
            if (error == "extract_truncated" and self.enabled and self.budget is not None
                    and self.daily_limit and usage and self.gate is not None):
                children = split_once(c, key, turns, now)
                if children:
                    outcome["split_children"] = children
            c.execute(
                "UPDATE memory_retry_jobs SET state=?,result=?,updated_at=? WHERE job_key=? AND state NOT IN ('done','deferred','unknown_request')",
                (
                    (
                        "unknown_request"
                        if error
                        in ("budget_transport_unknown", "budget_accounting_unknown")
                        else ("deferred" if error else "done")
                    ),
                    dumps(outcome),
                    now,
                    key,
                ),
            )
            for t in turns:
                source = digest(
                    [t.get("session_id"), str(t.get("user_msg_id")), t.get("assistant")]
                )
                c.execute(
                    "UPDATE memory_source_turns SET state='processed' WHERE source_key=?",
                    (source,),
                )

    def enqueue(self, kind, payload, key):
        if not self.enabled:
            return None
        c = self.store._conn()
        now = time.time()
        c.execute(
            "INSERT OR IGNORE INTO memory_retry_jobs(job_key,kind,payload,state,due_at,updated_at) VALUES(?,?,?,?,?,?)",
            (key, kind, dumps(payload), "deferred" if kind == "batch" else "pending", now + 300, now),
        )
        c.commit()
        # 返回真实 job id：预算准入要它才能领取
        row = c.execute(
            "SELECT id FROM memory_retry_jobs WHERE job_key=?", (key,)
        ).fetchone()
        job_id = int(row[0]) if row else None
        c.close()
        if self.ledger and isinstance(payload, dict) and payload.get("turns"):
            try:
                turns = payload.get("turns") or []
                keys = self.ledger.ensure_many(
                    turns, platform=(turns[0].get("platform") if turns else "unknown")
                )
                if keys:
                    task_key = self.ledger.task(
                        keys,
                        "memory_repair",
                        evidence_version=self.ledger.evidence_version(turns),
                        rule_version=self.ledger.rule_versions(
                            [
                                __file__,
                                os.path.join(
                                    os.path.dirname(__file__), "candidate_intake.py"
                                ),
                                os.path.join(os.path.dirname(__file__), "extractor.py"),
                            ]
                        ),
                        status="queued",
                        reason="queue_enqueued",
                        subject=key,
                    )
                    c2 = self.store._conn()
                    c2.execute(
                        "UPDATE memory_retry_jobs SET ledger_task_key=? WHERE job_key=?",
                        (task_key, key),
                    )
                    c2.commit()
                    c2.close()
            except Exception:
                pass
        # 调用方忽略返回值时无影响；预算准入需要真实 job id
        return job_id if job_id else key

    def process_card(self, card, turns, payload, pre_commit=None):
        decision = card.get("decision", "keep")
        if decision not in ("keep", "defer", "discard"):
            decision = "defer"
        if decision == "discard" or not str(card.get("text") or "").strip():
            # 不建垃圾星星；原文仍在消息日志及本批原始输出中。
            c = self.store._conn()
            c.execute(
                "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(NULL,?,?,?)",
                (
                    "automatic_not_retained",
                    datetime.now().astimezone().isoformat(),
                    dumps({"decision": decision, "card": card, "source_turns": turns}),
                ),
            )
            c.commit()
            c.close()
            return {
                "memory_id": None,
                "state": "discarded" if decision == "discard" else "deferred",
                "reused": False,
                "card": card,
            }
        if decision == "defer":
            card = copy.deepcopy(card)
            card["eval"]["state"] = "review"
        result = ingest_card(self.store, card, turns, payload, pre_commit=pre_commit)
        if result["state"] in ("review", "pending_eval"):
            mid = result["memory_id"]
            self.enqueue(
                "memory",
                {
                    "memory_id": mid,
                    "card": card,
                    "turns": turns,
                    "expected_text": card["text"],
                    "expected_snapshot": self._snapshot(mid),
                },
                "memory:" + str(mid),
            )
        return result

    def import_pending(self):
        """现有有出处的旧队列自动接管，不批准、不修改原记录。"""
        if not self.enabled:
            return 0
        c = self.store._conn()
        rows = [dict(r) for r in c.execute("SELECT * FROM pending")]
        c.close()
        count = 0
        for r in rows:
            try:
                p = json.loads(r.get("payload") or "{}")
            except ValueError:
                continue
            if not p.get("source_turns"):
                continue
            card = dict(
                text=r["text"],
                category=r["category"],
                tags=json.loads(r.get("tags") or "[]"),
                importance=r["importance"],
                eval=p.get("eval") or {},
            )
            self.enqueue(
                "pending",
                {
                    "pending_id": r["id"],
                    "snapshot": r,
                    "card": card,
                    "turns": p["source_turns"],
                },
                "pending:" + str(r["id"]),
            )
            count += 1
        # 新流程中的review可直接拿到事务内保存的来源包，无需再查聊天。
        c = self.store._conn()
        rows = c.execute(
            "SELECT m.id,m.text,m.category,m.tags,m.importance,a.detail FROM memories m JOIN memory_eval e ON m.id=e.memory_id JOIN memory_audit a ON a.memory_id=m.id AND a.event='automatic_intake' WHERE m.status='active' AND e.state IN ('review','pending_eval') ORDER BY a.id DESC"
        ).fetchall()
        c.close()
        for r in rows:
            try:
                p = json.loads(r["detail"])
            except ValueError:
                continue
            if not p.get("source_turns"):
                continue
            card = dict(
                text=r["text"],
                category=r["category"],
                tags=json.loads(r["tags"] or "[]"),
                importance=r["importance"],
                eval=p.get("eval") or {},
            )
            self.enqueue(
                "memory",
                {
                    "memory_id": r["id"],
                    "expected_text": r["text"],
                    "card": card,
                    "turns": p["source_turns"],
                    "expected_snapshot": self._snapshot(r["id"]),
                },
                "memory:" + str(r["id"]),
            )
            count += 1
        # 老版本没有带来源的review，从限定私聊原库自动回溯其产生前10分钟。
        # 这是提供候选语境，绝不声称候选摘要已经被原话证明。
        c = self.store._conn()
        legacy = c.execute(
            "SELECT m.id,m.text,m.category,m.tags,m.importance,m.created_at FROM memories m JOIN memory_eval e ON m.id=e.memory_id WHERE m.status='active' AND e.state IN ('review','pending_eval') AND NOT EXISTS(SELECT 1 FROM memory_retry_jobs j WHERE j.job_key='memory:'||m.id)"
        ).fetchall()
        c.close()
        for r in legacy:
            turns = self._archive_turns(r["created_at"])
            if not turns:
                continue
            card = dict(
                text=r["text"],
                category=r["category"],
                tags=json.loads(r["tags"] or "[]"),
                importance=r["importance"],
                eval={},
            )
            self.enqueue(
                "memory",
                {
                    "memory_id": r["id"],
                    "expected_text": r["text"],
                    "expected_snapshot": self._snapshot(r["id"]),
                    "card": card,
                    "turns": turns,
                    "source_recovery": "qq_private_bounded_context_not_proof",
                },
                "memory:" + str(r["id"]),
            )
            count += 1
        return count

    def _snapshot(self, mid):
        c = self.store._conn()
        try:
            m = c.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone()
            e = c.execute(
                "SELECT * FROM memory_eval WHERE memory_id=?", (mid,)
            ).fetchone()
            return {"memory": dict(m) if m else None, "eval": dict(e) if e else None}
        finally:
            c.close()

    def _archive_turns(self, created_at):
        try:
            dt = datetime.fromisoformat(created_at)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
            end = dt.timestamp() + 60
            from .identity_who import message_archive, bot_id

            archive_path = message_archive()
            if archive_path is None:
                return []
            c = sqlite3.connect(archive_path.resolve().as_uri() + "?mode=ro", uri=True)
            rows = c.execute(
                "SELECT message_hash,timestamp,data FROM messages WHERE is_group=0 AND session_id=? AND timestamp BETWEEN ? AND ? ORDER BY timestamp LIMIT 80",
                (_owner_id(), end - 660, end),
            ).fetchall()
            c.close()
            turns = []
            last = None
            for mid, ts, raw in rows:
                d = json.loads(raw)
                sender = str(
                    (d.get("sender") or {}).get("user_id") or d.get("user_id") or ""
                )
                text = "".join(
                    str(m.get("data", {}).get("text") or "")
                    for m in d.get("message", [])
                    if isinstance(m, dict) and m.get("type") == "text"
                )
                if not text.strip():
                    continue
                at = datetime.fromtimestamp(
                    ts, timezone(timedelta(hours=8))
                ).isoformat()
                if sender == _owner_id():
                    last = dict(
                        user=text,
                        assistant="",
                        user_msg_id=str(mid),
                        user_sender_id=sender,
                        session_id=_owner_id(),
                        session_kind="private",
                        occurred_at=at,
                        captured_at=at,
                    )
                    turns.append(last)
                elif sender == bot_id() and last:
                    if not last["assistant"]:
                        last.update(
                            assistant=text,
                            assistant_msg_id=str(mid),
                            assistant_sender_id=sender,
                            assistant_origin="qq_archive_message",
                            assistant_delivery_verified=True,
                        )
                    else:
                        extra = dict(last)
                        extra.update(assistant=text, assistant_msg_id=str(mid))
                        turns.append(extra)
            return (
                turns
                if sum(len(t["user"]) + len(t["assistant"]) for t in turns) <= 12000
                else []
            )
        except (
            sqlite3.Error,
            ValueError,
            TypeError,
            OSError,
            AttributeError,
            KeyError,
        ):
            return []

    def _claim(self):
        """Read a due candidate without consuming its execution attempt.

        Returns:
            Snapshot and no call ID; admission rechecks it before sending.
        """
        c = self.store._conn()
        try:
            # 明确消费者：普通修复只领 memory/pending，不领 qzone_judge
            row = c.execute(
                "SELECT * FROM memory_retry_jobs "
                "WHERE (state='pending' OR (state='waiting_budget' "
                "AND budget_purpose='repair' AND COALESCE(julianday(budget_next_at),0)<=julianday('now'))) "
                "AND attempts<2 AND due_at<=? "
                "AND kind IN ('memory','pending','import') "
                "ORDER BY id LIMIT 1",
                (time.time(),),
            ).fetchone()
            return (dict(row), None) if row else None
        finally:
            c.close()

    def review_once(self, reviewer=None, transport=None):
        if not self.enabled or not self.daily_limit:
            return None
        if self.budget is None:
            return None
        if self.gate is None:
            self.gate = JobAdmission(self.store.db_path, self.budget)
        claim = self._claim()
        if not claim:
            return None
        job, call_id = claim
        if job["kind"] == "memory":
            from .memory_recheck import repair_status
            with closing(self.store._conn()) as con, con:
                con.execute("BEGIN IMMEDIATE")
                reason = repair_status(con, job["payload"])
                if reason:
                    updated = con.execute(
                        "UPDATE memory_retry_jobs SET state='deferred',result=?,updated_at=?,budget_reason=NULL "
                        "WHERE id=? AND state=? AND attempts=? AND payload=?",
                        (dumps({"reason":reason}), time.time(), job["id"], job["state"],
                         job["attempts"], job["payload"]))
                    if not updated.rowcount:
                        return None
                    return {"job_id": job["id"], "state": "deferred", "reason": reason}
        ledger_task = job.get("ledger_task_key")
        if (
            self.ledger
            and getattr(self.ledger, "enabled", True)
            and job.get("budget_purpose") == "extract"
        ):
            try:
                previous_task = ledger_task
                source_turns = json.loads(job["payload"]).get("turns", [])
                sources = self.ledger.ensure_many(
                    source_turns,
                    platform=(source_turns[0].get("platform") or "unknown")
                    if source_turns
                    else "unknown",
                )
                if sources:
                    ledger_task = self.ledger.task(
                        sources,
                        "memory_repair",
                        evidence_version=self.ledger.evidence_version(source_turns),
                        rule_version=self.ledger.rule_versions(
                            [__file__, extractor.__file__]
                        ),
                        status="queued",
                        reason="issued_extract_output_requires_repair",
                        retry_of=previous_task,
                        subject=job["job_key"],
                    )
                    con = self.store._conn()
                    try:
                        con.execute(
                            "UPDATE memory_retry_jobs SET ledger_task_key=? WHERE id=? AND state IN ('pending','waiting_budget') AND attempts=?",
                            (ledger_task, job["id"], job["attempts"]),
                        )
                        con.commit()
                    finally:
                        con.close()
            except (sqlite3.Error, ValueError, TypeError):
                ledger_task = None
        ledger_attempt = None
        grant = None

        def admit_prepared(estimate, maximum):
            nonlocal grant, call_id, ledger_attempt
            grant = self.gate.admit(
                job["id"],
                "repair",
                estimate,
                maximum,
                expected={k: job[k] for k in ("payload", "job_key", "attempts")},
                call_limit=self.daily_limit,
            )
            if grant.get("allowed"):
                call_id = grant["call_id"]
                if self.ledger and ledger_task:
                    try:
                        ledger_attempt = self.ledger.start_attempt(
                            ledger_task, "memory_repair_send"
                        )
                    except Exception:
                        ledger_attempt = None
            return grant

        request_http = BudgetHTTP(
            self.budget, transport or httpx, "", "repair", admission=admit_prepared
        )
        data = json.loads(job["payload"])
        turns = data["turns"]
        usage = None
        cards = None
        raw_output = ""
        request_meta = {}
        try:
            # 来源太长宁可延后，不在后台无上限烧额度。原文不截断冒充完整。
            if (
                sum(
                    len(str(t.get("user", ""))) + len(str(t.get("assistant", "")))
                    for t in turns
                )
                > 12000
            ):
                raise ValueError("source_exceeds_automatic_budget")
            if reviewer:
                cards, usage, error = reviewer(data)
            else:
                cards = extractor.extract(
                    turns,
                    self.store.context_for_extract(data["turns"], 4),
                    datetime.now().astimezone().isoformat(),
                    "Asia/Shanghai",
                    None,
                    {
                        "target": data.get("card"),
                        "previous_issues": (data.get("card") or {})
                        .get("eval", {})
                        .get("reason"),
                        "last_failure": job.get("result"),
                    }
                    if job["kind"] != "batch"
                    else None,
                    request_http,
                    request_meta,
                )
                usage = request_meta.get("usage")
                error = request_meta.get("error")
                raw_output = request_meta.get("raw", "")
            if error:
                raise ValueError(error)
            if job["kind"] == "batch":
                output = []
                for card in cards:
                    if card.get("text") or card.get("decision") == "discard":
                        output.append(
                            self.process_card(
                                card,
                                turns,
                                {
                                    "source_turns": turns,
                                    "raw_output": raw_output,
                                    "repair_batch": job["id"],
                                },
                            )
                        )
                outcome = {"state": "done", "cards": len(output), "items": output}
            else:
                if not cards:
                    outcome = {"state": "deferred", "reason": "no_explicit_decision"}
                elif len(cards) != 1:
                    raise ValueError("repair_requires_one_explicit_decision")
                else:
                    outcome = self._apply(job, data, cards[0], usage)
            state = outcome.pop("state")
            error = None
        except BudgetBlocked as exc:
            return {
                "job_id": job["id"],
                "state": "waiting_budget",
                "budget": exc.receipt,
            }
        except (BudgetRequestUnknown, BudgetAccountingError) as exc:
            state = "unknown_request"
            outcome = {"error": type(exc).__name__}
            error = type(exc).__name__
        except Exception as exc:
            state = "pending" if job["attempts"] + 1 < 2 else "deferred"
            outcome = {"error": str(exc)[:180]}
            error = str(exc)[:180]
        if grant is None or not grant.get("allowed"):
            # A permanently oversized source will never fit another preparation attempt.
            if error == "source_exceeds_automatic_budget":
                with closing(self.store._conn()) as con, con:
                    con.execute("UPDATE memory_retry_jobs SET state='deferred',result=?,updated_at=? "
                                "WHERE id=? AND state IN ('pending','waiting_budget') AND attempts=?",
                                (dumps(outcome), time.time(), job["id"], job["attempts"]))
                return {"job_id": job["id"], "state": "deferred", "reason": error}
            c = self.store._conn()
            try:
                c.execute(
                    "UPDATE memory_retry_jobs SET result=?,due_at=? WHERE id=? AND state IN ('pending','waiting_budget') AND attempts=?",
                    (dumps(outcome), time.time() + 300, job["id"], job["attempts"]),
                )
                c.commit()
            finally:
                c.close()
            return {"job_id": job["id"], "state": "preparation_wait", "reason": error}
        if self.ledger and ledger_task:
            try:
                items = list((outcome or {}).get("items") or [])
                if not items and (outcome or {}).get("memory_id") is not None:
                    items = [outcome]
                for item in items:
                    mid = item.get("memory_id") if isinstance(item, dict) else None
                    if mid is None:
                        continue
                    confirmed = (self.ledger.repair_sources(ledger_task, turns, cards[0])
                                 if len(cards or []) == 1 and job["kind"] != "batch" else [])
                    if confirmed:
                        for source in confirmed:
                            self.ledger.artifact(ledger_task, "memory", mid, source_key=source,
                                                 relation_basis="memory_repair")
                    else:
                        self.ledger.artifact_undetermined(
                            ledger_task,
                            "memory",
                            mid,
                            reason="source_anchor_undetermined",
                        )
            except Exception:
                pass
        outcome["raw_output"] = raw_output
        outcome["parsed_cards"] = cards
        c = self.store._conn()
        c.execute(
            "UPDATE memory_retry_jobs SET state=?,due_at=?,result=?,updated_at=? WHERE id=?",
            (state, time.time() + 3600, dumps(outcome), time.time(), job["id"]),
        )
        if state == "unknown_request":
            c.execute(
                "UPDATE memory_retry_jobs SET budget_reason=? WHERE id=? AND budget_request_key=?",
                (error, job["id"], grant["request_key"]),
            )
        c.execute(
            "UPDATE memory_retry_calls SET usage=?,outcome=? WHERE id=?",
            (dumps(usage), error or state, call_id),
        )
        c.commit()
        c.close()
        if self.ledger and ledger_task:
            try:
                self.ledger.finish(
                    ledger_task,
                    state,
                    str(error or ""),
                    str(error or ""),
                    attempt_key=ledger_attempt,
                )
            except Exception:
                pass
        return {
            "job_id": job["id"],
            "state": state,
            "result": outcome,
            "usage": usage,
            "turns": (data or {}).get("turns") if isinstance(data, dict) else None,
        }

    def _apply(self, job, data, card, usage):
        if card.get("decision") not in ("keep", "discard", "defer"):
            raise ValueError("missing_repair_decision")
        if card["decision"] == "defer":
            return {
                "state": "deferred",
                "reason": card.get("reason") or (card.get("eval") or {}).get("reason"),
            }
        prepared = prepare_card(self.store, card, data["turns"])
        ev = prepared["eval"]
        # Carry only the revalidated server binding back to the ledger.
        card.setdefault("eval", {})["evidence_check"] = copy.deepcopy(ev.get("evidence_check") or {})
        checked = self.store.validate_eval(ev)
        check = ev.get("evidence_check") or {}
        from .memory_safety import restrict
        # 后台重处理强制要求服务端原消息引用，不能把旧模型自填quote_match当作凭证。
        not_retaining = card["decision"] == "discard"
        # 丢弃一次性闲聊不建立任何人物事实，故不要求模型为它编claim_owner；
        # 但必须有真正绑定的原消息，越界、跨会话、空来源仍不能处理旧记录。
        discard_source_ok = (
            not_retaining
            and bool(check.get("matches"))
            and set(check.get("issues") or []) <= {"描述人物不明确"}
        )
        if check.get("binding") != "server_original_message_v1" or (
            not discard_source_ok
            and (not check.get("quote_match") or check.get("issues"))
        ):
            raise ValueError("repair_source_not_bound")
        if card["decision"] == "keep" and not checked:
            raise ValueError(
                "invalid_contract: core/slow/fast/short；short必须ISO期限；slow/fast必须有效窗口"
            )
        if card["decision"] == "keep" and checked["state"] not in (
            "active",
            "archived",
        ):
            return {"state": "deferred", "reason": "semantic_uncertain"}
        c = self.store._conn()
        try:
            c.execute("BEGIN IMMEDIATE")
            if job["kind"] == "pending":
                row = c.execute(
                    "SELECT * FROM pending WHERE id=?", (data["pending_id"],)
                ).fetchone()
                if not row:
                    return {"state": "done", "reason": "already_processed"}
                if dict(row) != data["snapshot"]:
                    raise ValueError("source_changed")
                old = dict(row)
                repeated = self._repeat(
                    c, job, data, prepared, checked, old, None, usage
                )
                if repeated:
                    return repeated
                if card["decision"] == "discard":
                    c.execute(
                        "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(NULL,?,?,?)",
                        (
                            "automatic_pending_discarded",
                            datetime.now().astimezone().isoformat(),
                            dumps({"old": old, "decision": prepared, "usage": usage}),
                        ),
                    )
                    c.execute("DELETE FROM pending WHERE id=?", (row["id"],))
                    c.commit()
                    return {"state": "done", "decision": "discard"}
                # 在相同连接内插入，确保旧候选转移不产生半条记录。
                cur = c.execute(
                    "INSERT INTO memories(text,category,tags,importance,source,created_at,protected,status) VALUES(?,?,?,?,?,?,0,'active')",
                    (
                        prepared["text"],
                        prepared.get("category") or old["category"],
                        dumps(prepared.get("tags") or []),
                        old["importance"],
                        "auto_repair",
                        old["created_at"],
                    ),
                )
                mid = cur.lastrowid
                c.execute(
                    "INSERT INTO memory_eval(memory_id,state) VALUES(?,?)",
                    (mid, "pending_eval"),
                )
                c.execute("DELETE FROM pending WHERE id=?", (old["id"],))
            else:
                from .memory_recheck import repair_status
                reason = repair_status(c, job["payload"])
                if reason:
                    return {"state": "deferred", "reason": reason}
                mid = data["memory_id"]
                row = c.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone()
                prior = c.execute(
                    "SELECT * FROM memory_eval WHERE memory_id=?", (mid,)
                ).fetchone()
                old = {"memory": dict(row), "eval": dict(prior)}
                repeated = self._repeat(
                    c, job, data, prepared, checked, old, mid, usage
                )
                if repeated:
                    return repeated
                if card["decision"] == "discard":
                    c.execute(
                        "UPDATE memories SET status='archived' WHERE id=?", (mid,)
                    )
                    c.execute(
                        "UPDATE memory_eval SET state='archived',always_inject=0 WHERE memory_id=?",
                        (mid,),
                    )
                    c.execute(
                        "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                        (
                            mid,
                            "automatic_review_discarded",
                            datetime.now().astimezone().isoformat(),
                            dumps({"old": old, "decision": prepared, "usage": usage}),
                        ),
                    )
                    c.commit()
                    return {"state": "done", "decision": "discard", "memory_id": mid}
            # 关系对象在事务内再次核对，不能因为模型给了正整数就放行。
            rel = checked.get("relation_id")
            if rel and (
                rel not in checked.get("candidate_ids", [])
                or not c.execute(
                    "SELECT 1 FROM memories WHERE id=? AND status='active'", (rel,)
                ).fetchone()
            ):
                raise ValueError("invalid_relation")
            created = (
                row["created_at"] if job["kind"] == "memory" else old["created_at"]
            )
            try:
                start = datetime.fromisoformat(created)
            except (ValueError, TypeError):
                raise ValueError("unusable_original_creation_time")
            expiry = checked.get("valid_until")
            if not expiry and checked["retention"] in ("slow", "fast"):
                expiry = (start + timedelta(days=checked["window_days"])).isoformat()
            if checked["retention"] == "core":
                expiry = None
            state = checked["state"]
            if expiry:
                dt = datetime.fromisoformat(expiry)
                if dt <= datetime.now(dt.tzinfo):
                    state = "archived"
            d = checked.get("direction") or {}
            c.execute(
                "UPDATE memories SET visibility=?,text=?,category=?,tags=?,status=? WHERE id=?",
                (
                    restrict(old["memory"]["visibility"], ev.get("visibility")) if job["kind"] == "memory"
                    else ev.get("visibility", "private"),
                    prepared["text"],
                    prepared.get("category") or "其他",
                    dumps(prepared.get("tags") or []),
                    "archived" if state == "archived" else "active",
                    mid,
                ),
            )
            c.execute(
                "UPDATE memory_eval SET retention=?,state=?,always_inject=0,expires_at=?,window_days=?,basis=?,source_type=?,confidence=?,evidence=?,review_reason=?,wake_cues=?,dir_subject=?,dir_object=?,dir_action=?,dir_mode=?,relation_type=?,relation_id=?,relation_detail=? WHERE memory_id=?",
                (
                    checked["retention"],
                    state,
                    expiry,
                    checked.get("window_days"),
                    checked.get("basis"),
                    checked["source_type"],
                    checked["confidence"],
                    checked["evidence"],
                    checked.get("reason"),
                    dumps(checked.get("wake_cues") or []),
                    d.get("subject"),
                    d.get("object"),
                    d.get("action"),
                    checked.get("dir_mode"),
                    checked.get("relation_type"),
                    rel,
                    checked.get("relation_detail"),
                    mid,
                ),
            )
            self.store.write_retention_policy(c, mid, checked, expiry)
            c.execute(
                "INSERT OR REPLACE INTO memory_evidence_check(memory_id,details) VALUES(?,?)",
                (mid, dumps(check)),
            )
            if checked.get("relation_type") == "revision" and state == "active":
                context = prepared.get("_revision_context")
                if not context:
                    raise ValueError("revision_context_missing")
                self.store.apply_fact_revision(c, mid, context)
            c.execute(
                "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                (
                    mid,
                    "automatic_review_resolved",
                    datetime.now().astimezone().isoformat(),
                    dumps(
                        {
                            "old": old,
                            "decision": prepared,
                            "source_turns": data["turns"],
                            "usage": usage,
                        }
                    ),
                ),
            )
            c.commit()
            return {
                "state": "done",
                "decision": "keep",
                "memory_id": mid,
                "memory_state": state,
            }
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

    def _repeat(self, c, job, data, card, checked, old, source_mid, usage):
        if (
            card.get("decision") != "keep"
            or not checked
            or checked.get("state") != "active"
            or checked.get("relation_type") != "repeat"
            or card.get("category") in ("事件", "里程碑")
        ):
            return None
        target = checked.get("relation_id")
        if (
            not target
            or target not in checked.get("candidate_ids", [])
            or not self.store.injectable(target)
        ):
            raise ValueError("repeat_target_not_injectable")
        from .memory_safety import tighten
        tighten(c, target, card.get("visibility"))
        if source_mid:
            tighten(c, target, old["memory"].get("visibility"))
        if job["kind"] == "pending":
            c.execute("DELETE FROM pending WHERE id=?", (data["pending_id"],))
        else:
            c.execute("UPDATE memories SET status='archived' WHERE id=?", (source_mid,))
            c.execute(
                "UPDATE memory_eval SET state='archived',always_inject=0 WHERE memory_id=?",
                (source_mid,),
            )
        c.execute(
            "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
            (
                target,
                "automatic_repeat_reused",
                datetime.now().astimezone().isoformat(),
                dumps(
                    {
                        "old": old,
                        "source_memory_id": source_mid,
                        "decision": card,
                        "source_turns": data["turns"],
                        "usage": usage,
                    }
                ),
            ),
        )
        c.commit()
        for m in checked.get("evidence_check", {}).get("matches", []):
            if m.get("role") == "user" and m.get("user_msg_id"):
                self.store.record_repeat_evidence(
                    target,
                    "qq",
                    str(m["session_id"]),
                    str(m["user_msg_id"]),
                    _owner_id(),
                    m.get("occurred_at") or m.get("captured_at") or "",
                    m.get("quote") or "",
                )
        return {"state": "done", "decision": "repeat", "memory_id": target}
