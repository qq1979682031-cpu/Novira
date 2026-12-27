"""Atomic budget/job admission; network execution is explicitly outside SQLite."""

import sqlite3
import os
import time
import psutil
from contextlib import closing
from datetime import datetime, timezone, timedelta
from pathlib import Path


class JobAdmission:
    """Grant a real queued job and its token hold in one short transaction."""

    def __init__(self, path, budget, enabled=True):
        self.path = str(path)
        self.budget = budget
        self.enabled = bool(enabled)
        if Path(self.path).resolve() != Path(budget.path).resolve():
            raise ValueError("budget_and_jobs_must_share_database")
        if not self.enabled:
            return
        with closing(sqlite3.connect(self.path)) as con, con:
            for table in ("dialogue_learning_jobs", "memory_retry_jobs"):
                columns = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
                if not columns:
                    continue
                for name, sqltype in (
                    ("budget_reason", "TEXT"),
                    ("budget_next_at", "TEXT"),
                    ("budget_request_key", "TEXT"),
                    ("budget_purpose", "TEXT"),
                    ("budget_owner_pid", "INTEGER"),
                    ("budget_owner_started", "REAL"),
                ):
                    if name not in columns:
                        con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sqltype}")

    def admit(
        self,
        job_id,
        purpose,
        input_estimate,
        output_limit,
        now=None,
        expected=None,
        call_limit=None,
    ):
        """Atomically reserve then claim a specific real job without any HTTP.

        Args:
            job_id: Actual persistent job ID, not a model-provided identifier.
            purpose: learning, repair, or extract for an existing batch job.
            input_estimate: Estimate for the already prepared full request.
            output_limit: That request's provider max_tokens.
            now: Optional aware clock passed to the shared accounting engine.

        Returns:
            A grant with stable request key, or an explicit no-send receipt.
            Queue owners must persist final outcomes using this request key.
        """
        if purpose not in ("learning", "repair", "extract") or type(job_id) is not int:
            raise ValueError("invalid_job_identity")
        if not self.enabled:
            return {"allowed": False, "reason": "background_budget_disabled"}
        table = (
            "dialogue_learning_jobs" if purpose == "learning" else "memory_retry_jobs"
        )
        running = "running" if purpose == "learning" else "inflight"
        eligible = (
            ("queued", "waiting_budget")
            if purpose == "learning"
            else (
                ("queued_extract", "waiting_budget")
                if purpose == "extract"
                else ("pending", "waiting_budget")
            )
        )
        with closing(sqlite3.connect(self.path, timeout=10)) as con, con:
            con.row_factory = sqlite3.Row
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(f"SELECT * FROM {table} WHERE id=?", (job_id,)).fetchone()
            if not row or row["state"] not in eligible:
                return {"allowed": False, "reason": "job_not_ready"}
            epoch = now.timestamp() if now else datetime.now(timezone.utc).timestamp()
            due = row["next_attempt"] if purpose == "learning" else row["due_at"]
            if due and due > epoch:
                return {"allowed": False, "reason": "job_not_due"}
            if expected and any(row[k] != value for k, value in expected.items()):
                return {"allowed": False, "reason": "job_snapshot_changed"}
            if row["state"] == "waiting_budget" and row["budget_purpose"] not in (
                None,
                purpose,
            ):
                return {"allowed": False, "reason": "different_waiting_purpose"}
            if row["attempts"] >= 2:
                return {"allowed": False, "reason": "attempt_limit"}
            if purpose == "extract" and row["kind"] != "batch":
                raise ValueError("extraction_requires_batch_job")
            if purpose == "repair" and row["kind"] == "memory":
                from .memory_recheck import repair_status
                reason = repair_status(con, row["payload"])
                if reason:
                    return {"allowed": False, "reason": reason}
            identity = row["source_key"] if purpose == "learning" else row["job_key"]
            request_key = f"{purpose}:{identity}:attempt:{row['attempts'] + 1}"
            day = (
                (now or datetime.now().astimezone())
                .astimezone(timezone(timedelta(hours=8)))
                .date()
                .isoformat()
            )
            call_table = (
                "dialogue_learning_calls"
                if purpose == "learning"
                else "memory_retry_calls"
            )
            if purpose != "extract" and call_limit is not None:
                used = con.execute(
                    f"SELECT COUNT(*) FROM {call_table} WHERE day=?", (day,)
                ).fetchone()[0]
                if purpose == "learning":
                    used += con.execute(
                        "SELECT COUNT(*) FROM memory_model_budget WHERE day=? "
                        "AND request_key LIKE 'novira:reflection:%' AND state!='released'", (day,)
                    ).fetchone()[0]
                if used >= call_limit:
                    next_day = datetime.combine(
                        (now or datetime.now().astimezone())
                        .astimezone(timezone(timedelta(hours=8)))
                        .date()
                        + timedelta(days=1),
                        datetime.min.time(),
                        timezone(timedelta(hours=8)),
                    ).isoformat()
                    con.execute(
                        f"UPDATE {table} SET state='waiting_budget',budget_reason='purpose_call_budget_exhausted',budget_next_at=?,budget_purpose=? WHERE id=?",
                        (next_day, purpose, job_id),
                    )
                    return {
                        "allowed": False,
                        "reason": "purpose_call_budget_exhausted",
                        "state": "waiting_budget",
                        "next_eligible_at": next_day,
                    }
            receipt = self.budget.reserve_in_transaction(
                con, request_key, purpose, input_estimate, output_limit, now
            )
            if not receipt["allowed"]:
                # Existing transmission is not a new-budget wait or permission
                # to choose another identity. Stop it for outcome reconciliation.
                waiting = (
                    "unknown_request"
                    if receipt.get("reason") == "existing_request"
                    else "waiting_budget"
                )
                con.execute(
                    f"UPDATE {table} SET state=?,budget_reason=?,budget_next_at=?,budget_request_key=?,budget_purpose=? WHERE id=?",
                    (
                        waiting,
                        receipt.get("reason"),
                        receipt.get("next_eligible_at"),
                        request_key,
                        purpose,
                        job_id,
                    ),
                )
                return receipt
            con.execute(
                f"UPDATE {table} SET state=?,attempts=attempts+1,budget_reason=NULL,budget_next_at=NULL,budget_request_key=? WHERE id=?",
                (running, request_key, job_id),
            )
            call_id = None
            if purpose != "extract":
                call_id = con.execute(
                    f"INSERT INTO {call_table}(job_id,day,started_at) VALUES(?,?,?)",
                    (job_id, day, epoch),
                ).lastrowid
            con.execute(
                f"UPDATE {table} SET budget_purpose=?,budget_owner_pid=?,budget_owner_started=? WHERE id=?",
                (purpose, os.getpid(), psutil.Process().create_time(), job_id),
            )
            return {
                **receipt,
                "call_id": call_id,
                "request_key": request_key,
                "job_id": job_id,
                "purpose": purpose,
                "state": running,
                "attempt": row["attempts"] + 1,
                "granted_at": datetime.now(timezone.utc).isoformat(),
            }

    @staticmethod
    def _resume_unsent(con, row):
        """Only the pre-transport state is proof that no request left this process."""
        purpose = row["budget_purpose"]
        if purpose not in ("extract", "repair") or row["attempts"] != 1:
            return False
        if ((purpose == "extract" and row["kind"] != "batch")
                or (purpose == "repair" and row["kind"] not in ("pending", "memory", "import"))):
            return False
        key = row["budget_request_key"]
        if key != f"{purpose}:{row['job_key']}:attempt:1":
            return False
        # mark_sent() is mandatory before transport. Keep the old key as an
        # audit receipt and allocate a distinct key on the final bounded attempt.
        changed = con.execute(
            "UPDATE memory_model_budget SET state='released',reason='worker_stopped_before_send',updated_at=? "
            "WHERE request_key=? AND purpose=? AND state='reserved'",
            (datetime.now(timezone.utc).isoformat(), key, purpose)).rowcount
        if not changed:
            return False
        con.execute("UPDATE memory_retry_jobs SET state=?,budget_reason='recovered_unsent',"
                    "budget_owner_pid=NULL,budget_owner_started=NULL,due_at=?,updated_at=? WHERE id=?",
                    ("queued_extract" if purpose == "extract" else "pending", time.time(), time.time(), row["id"]))
        return True

    def recover_dead_owners(self):
        """Conservatively preserve unknown requests owned by proven-dead workers.

        Returns:
            Orphans handled. A possibly transmitted request is never reissued.
        """
        changed = 0
        with closing(sqlite3.connect(self.path, timeout=10)) as con, con:
            con.row_factory = sqlite3.Row
            con.execute("BEGIN IMMEDIATE")
            for table in ("dialogue_learning_jobs", "memory_retry_jobs"):
                if not con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (table,),
                ).fetchone():
                    continue
                for row in con.execute(
                    f"SELECT * FROM {table} WHERE state IN ('running','inflight') AND budget_request_key IS NOT NULL AND budget_owner_pid IS NOT NULL"
                ).fetchall():
                    try:
                        owner = psutil.Process(row["budget_owner_pid"])
                        alive = (
                            owner.is_running()
                            and abs(owner.create_time() - row["budget_owner_started"])
                            < 0.01
                        )
                    except psutil.NoSuchProcess:
                        alive = False
                    except (psutil.AccessDenied, TypeError):
                        continue
                    if alive:
                        continue
                    if table == "memory_retry_jobs" and self._resume_unsent(con, row):
                        changed += 1
                        continue
                    con.execute(
                        f"UPDATE {table} SET state='unknown_request',budget_reason='interrupted_request_unknown',updated_at=? WHERE id=?",
                        (time.time(), row["id"]),
                    )
                    con.execute(
                        "UPDATE memory_model_budget SET state='unknown',reason='interrupted_request_unknown' WHERE request_key=? AND state IN ('reserved','sent')",
                        (row["budget_request_key"],),
                    )
                    changed += 1
        return changed
