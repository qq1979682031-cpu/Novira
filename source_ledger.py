"""Server-side source and processing ledger.

Stage 1 traceability only. It never retrieves memory, injects context, or calls
a model. Missing legacy identity is explicitly marked incomplete; it is never
filled in by guessing.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def _digest(value) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _normalize_status(status: str) -> str:
    return {"complete": "done", "done": "done", "skip": "skipped",
            "skipped": "skipped", "uncertain": "uncertain",
            "failed": "failed", "cancelled": "cancelled",
            "pending": "pending", "deferred": "deferred",
            "queued": "queued"}.get(str(status), str(status))


def _same_instant(a, b) -> bool:
    try:
        return datetime.fromisoformat(str(a)) == datetime.fromisoformat(str(b))
    except (TypeError, ValueError):
        return str(a) == str(b)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _valid_iso(value: str) -> bool:
    if not value:
        return False
    try:
        datetime.fromisoformat(str(value))
        return True
    except (TypeError, ValueError):
        return False


class SourceLedger:
    PURPOSES = {
        "extract",
        "experience_ingest",
        "behavior_propose",
        "memory_ingest",
        "dialogue_learning",
        "memory_repair",
        "fact_revision",
        "feedback_assessment",
    }
    TERMINAL = {"done", "failed", "skipped", "cancelled", "complete", "uncertain"}

    def __init__(self, db_path, enabled=True):
        self.db_path = str(db_path)
        self.enabled = bool(enabled)
        if self.enabled:
            self.initialize()

    @contextmanager
    def _connection(self):
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def initialize(self):
        if not self.enabled:
            return None
        with self._connection() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS source_events(
                    source_key TEXT PRIMARY KEY,
                    receive_id TEXT,
                    platform TEXT NOT NULL,
                    owner_id TEXT,
                    session_id TEXT,
                    session_kind TEXT,
                    message_id TEXT,
                    occurred_at TEXT,
                    captured_at TEXT,
                    text TEXT,
                    text_sha256 TEXT,
                    text_len INTEGER,
                    status TEXT NOT NULL,
                    missing_fields TEXT,
                    conflict INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS source_events_message
                    ON source_events(platform, session_id, message_id);
                CREATE TABLE IF NOT EXISTS source_revisions(
                    revision_key TEXT PRIMARY KEY,
                    source_key TEXT NOT NULL,
                    text TEXT NOT NULL,
                    text_sha256 TEXT NOT NULL,
                    text_len INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS source_revisions_source
                    ON source_revisions(source_key, created_at);
                CREATE TABLE IF NOT EXISTS source_conflicts(
                    conflict_key TEXT PRIMARY KEY,
                    source_key TEXT NOT NULL,
                    field TEXT NOT NULL,
                    old_value TEXT,
                    new_value TEXT,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS source_tasks(
                    task_key TEXT PRIMARY KEY,
                    source_keys TEXT NOT NULL,
                    purpose TEXT NOT NULL,
                    evidence_version TEXT NOT NULL DEFAULT '',
                    rule_version TEXT NOT NULL DEFAULT '',
                    parent_task TEXT,
                    subject TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    reason TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    retry_of TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS source_tasks_state
                    ON source_tasks(status, updated_at);
                CREATE TABLE IF NOT EXISTS source_attempts(
                    attempt_key TEXT PRIMARY KEY,
                    task_key TEXT NOT NULL,
                    attempt INTEGER NOT NULL,
                    reason TEXT,
                    status TEXT NOT NULL,
                    error TEXT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT
                );
                CREATE TABLE IF NOT EXISTS source_artifacts(
                    artifact_key TEXT PRIMARY KEY,
                    task_key TEXT NOT NULL,
                    source_key TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    artifact_id TEXT NOT NULL,
                    conclusion_key TEXT,
                    relation_basis TEXT,
                    created_at TEXT NOT NULL,
                    UNIQUE(task_key,kind,artifact_id,source_key)
                );
                CREATE INDEX IF NOT EXISTS source_artifacts_task
                    ON source_artifacts(task_key);
                CREATE INDEX IF NOT EXISTS source_artifacts_source
                    ON source_artifacts(source_key);
                """
            )
            # Additive migration for the first ledger draft; never drops data.
            cols = {r[1] for r in con.execute("PRAGMA table_info(source_events)")}
            for name, ddl in (
                ("receive_id", "TEXT"),
                ("conflict", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in cols:
                    con.execute(f"ALTER TABLE source_events ADD COLUMN {name} {ddl}")
            cols = {r[1] for r in con.execute("PRAGMA table_info(source_tasks)")}
            for name, ddl in (
                ("parent_task", "TEXT"),
                ("subject", "TEXT NOT NULL DEFAULT ''"),
            ):
                if name not in cols:
                    con.execute(f"ALTER TABLE source_tasks ADD COLUMN {name} {ddl}")


    @staticmethod
    def evidence_version(turns):
        """Content digest of ordered real source turns and the evidence text."""
        rows = []
        for turn in turns or []:
            rows.append(
                {
                    "message_id": str(turn.get("user_msg_id") or ""),
                    "occurred_at": str(turn.get("occurred_at") or ""),
                    "user": str(turn.get("user") or ""),
                    "assistant": str(turn.get("assistant") or ""),
                }
            )
        return "sha256:" + _digest(["evidence", rows])

    @staticmethod
    def rule_version(path):
        """Hash the actual rule/prompt source file, not a moving label."""
        try:
            raw = Path(path).read_bytes()
            return "sha256:" + hashlib.sha256(raw).hexdigest()[:32]
        except OSError:
            return "unavailable"

    @staticmethod
    def _metadata_missing(row):
        missing = []
        if not row["platform"] or row["platform"] == "unknown":
            missing.append("platform")
        if not row["owner_id"]:
            missing.append("owner_id")
        if not row["session_id"]:
            missing.append("session_id")
        if row["session_kind"] != "private":
            missing.append("session_kind" if not row["session_kind"] else "session_kind_invalid")
        if not row["message_id"]:
            missing.append("message_id")
        if not _valid_iso(row["occurred_at"]):
            missing.append("occurred_at" if not row["occurred_at"] else "occurred_at_invalid")
        if not _valid_iso(row["captured_at"]):
            missing.append("captured_at" if not row["captured_at"] else "captured_at_invalid")
        return missing

    def _refresh_status(self, con, source_key):
        row = con.execute("SELECT * FROM source_events WHERE source_key=?", (source_key,)).fetchone()
        if not row:
            return
        missing = self._metadata_missing(row)
        if row["conflict"] not in (None, "", 0, "0"):
            status = "conflict"
        elif missing:
            status = "incomplete"
        else:
            status = "complete"
        con.execute(
            "UPDATE source_events SET status=?,missing_fields=? WHERE source_key=?",
            (status, json.dumps(missing, ensure_ascii=False) if missing else None, source_key),
        )

    @staticmethod
    def rule_versions(paths):
        """Hash an explicit release/dependency list; no secrets included."""
        h = hashlib.sha256()
        for path in paths or []:
            try:
                h.update(Path(path).read_bytes())
                h.update(b"\0")
            except OSError:
                h.update(b"<unavailable>\0")
        return "sha256:" + h.hexdigest()[:32]

    def ensure(self, turn, platform="unknown", receive_id=None):
        """Register one real user turn without silently rewriting its source."""
        if not self.enabled:
            return None
        turn = turn or {}
        owner = str(turn.get("user_sender_id") or "")
        session = str(turn.get("session_id") or "")
        message = str(turn.get("user_msg_id") or "")
        text = str(turn.get("user") or "")
        captured = str(turn.get("captured_at") or "")
        occurred = str(turn.get("occurred_at") or "")
        kind = str(turn.get("session_kind") or "")
        if not receive_id:
            receive_id = turn.get("receive_id") or _digest(
                ["receive", platform, owner, session, captured, text]
            )
        if message:
            source_key = _digest(["source", platform, owner, session, message])
        else:
            source_key = _digest(["source", platform, owner, session, "receive", receive_id])
        with self._connection() as con:
            row = con.execute("SELECT * FROM source_events WHERE source_key=?", (source_key,)).fetchone()
            if row and row["text"] and text and row["text"] != text:
                con.execute(
                    "INSERT OR IGNORE INTO source_revisions VALUES(?,?,?,?,?,?,?)",
                    (
                        _digest(["revision", source_key, text]),
                        source_key,
                        text,
                        hashlib.sha256(text.encode("utf-8")).hexdigest(),
                        len(text),
                        "conflicting_replay",
                        _now(),
                    ),
                )
                con.execute("UPDATE source_events SET conflict=1,status='conflict' WHERE source_key=?", (source_key,))
                return source_key
            if row:
                conflicts = []
                if _valid_iso(row["occurred_at"]) and _valid_iso(occurred) and not _same_instant(row["occurred_at"], occurred):
                    conflicts.append(("occurred_at", row["occurred_at"], occurred, "different_event_time"))
                if row["session_kind"] == "private" and kind and kind != "private":
                    conflicts.append(("session_kind", row["session_kind"], kind, "different_session_kind"))
                for field, old, new, reason in conflicts:
                    con.execute(
                        "INSERT OR IGNORE INTO source_conflicts VALUES(?,?,?,?,?,?,?)",
                        (_digest(["conflict", source_key, field, old, new]), source_key, field, old, new, reason, _now()),
                    )
                if conflicts:
                    con.execute("UPDATE source_events SET conflict=1,status='conflict' WHERE source_key=?", (source_key,))
            if not row:
                con.execute(
                    """INSERT INTO source_events(
                        source_key,receive_id,platform,owner_id,session_id,session_kind,
                        message_id,occurred_at,captured_at,text,text_sha256,text_len,
                        status,missing_fields,conflict,created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?)""",
                    (
                        source_key, receive_id, platform, owner or None, session or None,
                        kind or None, message or None, occurred or None, captured or None,
                        text, hashlib.sha256(text.encode("utf-8")).hexdigest(), len(text),
                        "incomplete", None, _now(),
                    ),
                )
            else:
                # Fill only genuinely missing metadata; never replace an observed value.
                con.execute(
                    """UPDATE source_events SET
                        receive_id=COALESCE(receive_id,?),
                        owner_id=COALESCE(owner_id,?),
                        session_id=COALESCE(session_id,?),
                        session_kind=CASE WHEN session_kind IS NULL OR session_kind='' THEN ? ELSE session_kind END,
                        message_id=COALESCE(message_id,?),
                        occurred_at=CASE WHEN occurred_at IS NULL OR occurred_at='' THEN ? ELSE occurred_at END,
                        captured_at=CASE WHEN captured_at IS NULL OR captured_at='' THEN ? ELSE captured_at END,
                        text=CASE WHEN text IS NULL OR text='' THEN ? ELSE text END,
                        text_sha256=CASE WHEN text IS NULL OR text='' THEN ? ELSE text_sha256 END,
                        text_len=CASE WHEN text IS NULL OR text='' THEN ? ELSE text_len END
                    WHERE source_key=?""",
                    (
                        receive_id, owner or None, session or None, kind or None, message or None,
                        occurred or None, captured or None, text,
                        hashlib.sha256(text.encode("utf-8")).hexdigest(), len(text), source_key,
                    ),
                )
            self._refresh_status(con, source_key)
        return source_key

    def ensure_many(self, turns, platform="unknown"):
        if not self.enabled:
            return []
        return [self.ensure(t, platform=t.get("platform") or platform) for t in (turns or [])]

    def task(
        self,
        source_keys,
        purpose,
        *,
        evidence_version="",
        rule_version="",
        status="registered",
        reason="",
        retry_of=None,
        parent_task=None,
        subject="",
    ):
        if not self.enabled:
            return None
        if purpose not in self.PURPOSES:
            raise ValueError("unsupported_purpose")
        keys = sorted({str(k) for k in (source_keys or []) if k})
        if not keys:
            raise ValueError("source_required")
        task_key = _digest(
            ["task", keys, purpose, evidence_version, rule_version, parent_task or "", subject, retry_of or ""]
        )
        with self._connection() as con:
            con.execute(
                """
                INSERT INTO source_tasks(
                    task_key,source_keys,purpose,evidence_version,rule_version,
                    parent_task,subject,status,reason,attempts,retry_of,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,0,?,?,?)
                ON CONFLICT(task_key) DO UPDATE SET
                    reason=COALESCE(NULLIF(excluded.reason,''),source_tasks.reason),
                    updated_at=excluded.updated_at
                """,
                (
                    task_key,
                    json.dumps(keys, ensure_ascii=False),
                    purpose,
                    evidence_version,
                    rule_version,
                    parent_task,
                    subject,
                    status,
                    reason or None,
                    retry_of,
                    _now(),
                    _now(),
                ),
            )
        return task_key

    def task_sources(self, task_key):
        if not self.enabled:
            return []
        with self._connection() as con:
            row = con.execute("SELECT source_keys FROM source_tasks WHERE task_key=?", (task_key,)).fetchone()
        return json.loads(row["source_keys"]) if row else []

    def repair_sources(self, task_key, turns, card):
        """Bind a repair to the quoted original, never to task ordering or text alone."""
        allowed = set(self.task_sources(task_key))
        check = (card.get("eval") or {}).get("evidence_check") or {}
        refs = check.get("matches")
        if (not allowed or check.get("binding") != "server_original_message_v1"
                or check.get("issues") or not check.get("quote_match") or not isinstance(refs, list)):
            return []
        keys = set()
        with self._connection() as con:
            for ref in refs:
                if not isinstance(ref, dict) or ref.get("role") != "user":
                    continue
                index, quote = ref.get("turn"), ref.get("quote")
                if type(index) is not int or not 0 <= index < len(turns):
                    return []
                t = turns[index]
                text = t.get("user")
                if not isinstance(text,str) or not isinstance(quote,str) or not quote.strip() or quote not in text:
                    return []
                identity = [str(t.get(k) or "") for k in
                            ("platform","user_sender_id","session_id","user_msg_id")]
                if (not all(identity) or quote != text or str(ref.get("message_id")) != identity[3]
                        or str(ref.get("sender_id")) != identity[1] or str(ref.get("session_id")) != identity[2]):
                    return []
                key = _digest(["source", *identity])
                if key not in allowed:
                    return []
                row = con.execute("SELECT session_kind,text,occurred_at FROM source_events "
                                  "WHERE source_key=? AND conflict=0", (key,)).fetchone()
                if (not row or row["text"] != text or not t.get("session_kind")
                        or row["session_kind"] != t["session_kind"]
                        or (t.get("occurred_at") and not _same_instant(row["occurred_at"], t["occurred_at"]))):
                    return []
                keys.add(key)
        return sorted(keys)

    def task_for_subject(self, subject):
        if not self.enabled:
            return None
        with self._connection() as con:
            row = con.execute(
                "SELECT task_key FROM source_tasks WHERE subject=? ORDER BY updated_at DESC LIMIT 1",
                (str(subject),),
            ).fetchone()
        return row["task_key"] if row else None

    def start_attempt(self, task_key, reason=""):
        """Atomically claim one attempt; return its attempt_key or None."""
        if not self.enabled:
            return None
        with self._connection() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                "SELECT status,attempts FROM source_tasks WHERE task_key=?", (task_key,)
            ).fetchone()
            if not row or _normalize_status(row["status"]) in self.TERMINAL:
                return None
            if row["status"] in ("started", "processing"):
                return None
            attempt = int(row["attempts"]) + 1
            attempt_key = _digest(["attempt", task_key, attempt])
            con.execute(
                "UPDATE source_tasks SET status='started',attempts=?,reason=?,updated_at=? WHERE task_key=?",
                (attempt, reason or None, _now(), task_key),
            )
            con.execute(
                "INSERT OR IGNORE INTO source_attempts VALUES(?,?,?,?,?,?,?,?)",
                (attempt_key, task_key, attempt, reason or None, "started", None, _now(), None),
            )
        return attempt_key

    def start(self, task_key, reason=""):
        if not self.enabled:
            return False
        return bool(self.start_attempt(task_key, reason))

    def finish(self, task_key, status, reason="", error="", attempt_key=None):
        if not self.enabled:
            return None
        normalized = _normalize_status(status)
        with self._connection() as con:
            task = con.execute(
                "SELECT status,attempts FROM source_tasks WHERE task_key=?", (task_key,)
            ).fetchone()
            if not task:
                raise ValueError("task_not_found")
            if attempt_key:
                attempt = con.execute(
                    "SELECT * FROM source_attempts WHERE attempt_key=?", (attempt_key,)
                ).fetchone()
                if not attempt or attempt["task_key"] != task_key:
                    raise ValueError("attempt_not_in_task")
                if attempt["status"] != "started":
                    # Already terminal: keep the first result, record a late observation.
                    late = (
                        _normalize_status(task["status"]) in self.TERMINAL
                        or int(attempt["attempt"]) != int(task["attempts"])
                    )
                    con.execute(
                        "UPDATE source_attempts SET status=?,error=?,finished_at=? WHERE attempt_key=?",
                        (
                            "late_ignored" if late else attempt["status"],
                            "late_result:" + normalized,
                            _now(),
                            attempt_key,
                        ),
                    )
                    return
                if int(attempt["attempt"]) != int(task["attempts"]) or _normalize_status(task["status"]) in self.TERMINAL:
                    con.execute(
                        "UPDATE source_attempts SET status='late_ignored',error=?,finished_at=? WHERE attempt_key=?",
                        ("late_after_current:" + normalized, _now(), attempt_key),
                    )
                    return
                con.execute(
                    "UPDATE source_attempts SET status=?,error=?,finished_at=? WHERE attempt_key=?",
                    (normalized, error or reason or None, _now(), attempt_key),
                )
            else:
                con.execute(
                    "UPDATE source_attempts SET status=?,error=?,finished_at=? "
                    "WHERE attempt_key=(SELECT attempt_key FROM source_attempts "
                    "WHERE task_key=? AND status='started' ORDER BY attempt DESC LIMIT 1)",
                    (normalized, error or reason or None, _now(), task_key),
                )
            con.execute(
                "UPDATE source_tasks SET status=?,reason=?,updated_at=? WHERE task_key=?",
                (normalized, reason or None, _now(), task_key),
            )

    def artifact(
        self,
        task_key,
        kind,
        artifact_id,
        *,
        conclusion_key="",
        relation_basis="",
        source_key=None,
    ):
        if not self.enabled:
            return None
        if not task_key or artifact_id is None:
            raise ValueError("artifact_required")
        with self._connection() as con:
            task = con.execute(
                "SELECT source_keys FROM source_tasks WHERE task_key=?", (task_key,)
            ).fetchone()
            if not task:
                raise ValueError("task_not_found")
            keys = json.loads(task["source_keys"])
            if not keys:
                raise ValueError("source_required")
            if source_key is None:
                if len(keys) != 1:
                    raise ValueError("source_ambiguous")
                source_key = keys[0]
            source_key = str(source_key)
            if source_key not in keys:
                raise ValueError("source_not_in_task")
            event = con.execute(
                "SELECT 1 FROM source_events WHERE source_key=?", (source_key,)
            ).fetchone()
            if not event:
                raise ValueError("source_not_found")
            artifact_key = _digest(["artifact", task_key, kind, str(artifact_id), source_key])
            con.execute(
                """
                INSERT OR IGNORE INTO source_artifacts(
                    artifact_key,task_key,source_key,kind,artifact_id,
                    conclusion_key,relation_basis,created_at
                ) VALUES(?,?,?,?,?,?,?,?)
                """,
                (artifact_key, task_key, source_key, kind, str(artifact_id),
                 conclusion_key or None, relation_basis or None, _now()),
            )
        return artifact_key

    def artifact_undetermined(self, task_key, kind, artifact_id, reason="source_anchor_undetermined"):
        """Keep the product ID even when no precise support source is known."""
        if not self.enabled:
            return None
        if not task_key or artifact_id is None:
            raise ValueError("artifact_required")
        with self._connection() as con:
            task = con.execute("SELECT 1 FROM source_tasks WHERE task_key=?", (task_key,)).fetchone()
            if not task:
                raise ValueError("task_not_found")
            key = _digest(["artifact-undetermined", task_key, kind, str(artifact_id)])
            con.execute(
                "INSERT OR IGNORE INTO source_artifacts VALUES(?,?,?,?,?,?,?,?)",
                (key, task_key, "", kind, str(artifact_id), "", reason, _now()),
            )
        return key

    def query_source(self, source_key):
        if not self.enabled:
            return {'source': None, 'tasks': [], 'artifacts': [], 'revisions': []}
        with self._connection() as con:
            event = con.execute(
                "SELECT * FROM source_events WHERE source_key=?", (source_key,)
            ).fetchone()
            tasks = con.execute(
                "SELECT * FROM source_tasks WHERE source_keys LIKE ? ORDER BY updated_at DESC",
                ('%' + source_key + '%',),
            ).fetchall()
            artifacts = con.execute(
                "SELECT * FROM source_artifacts WHERE source_key=? ORDER BY created_at DESC",
                (source_key,),
            ).fetchall()
            revisions = con.execute(
                "SELECT * FROM source_revisions WHERE source_key=? ORDER BY created_at",
                (source_key,),
            ).fetchall()
            conflicts = con.execute(
                "SELECT * FROM source_conflicts WHERE source_key=? ORDER BY created_at",
                (source_key,),
            ).fetchall()
        return {
            "source": dict(event) if event else None,
            "tasks": [dict(r) for r in tasks],
            "artifacts": [dict(r) for r in artifacts],
            "revisions": [dict(r) for r in revisions],
            "conflicts": [dict(r) for r in conflicts],
        }

    def unresolved(self, limit=100):
        if not self.enabled:
            return []
        with self._connection() as con:
            rows = con.execute(
                "SELECT * FROM source_events WHERE status!='complete' ORDER BY created_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]
