"""Non-generative checks of memory repair targets and subsequent first-party evidence."""
import hashlib
import json
import sqlite3
from datetime import datetime


def repair_status(db, payload):
    """Preflight only. The writer must still compare snapshots under its write lock."""
    try:
        data = json.loads(payload)
        mid = data["memory_id"]
        if type(mid) is not int or mid <= 0:
            return "invalid_snapshot"
        row = db.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone()
        prior = db.execute("SELECT * FROM memory_eval WHERE memory_id=?", (mid,)).fetchone()
        if not row or not prior or row["status"] != "active" or prior["state"] not in ("review", "pending_eval"):
            return "source_changed"
        if data.get("expected_text") != row["text"] or data.get("expected_snapshot") != {
                "memory": dict(row), "eval": dict(prior)}:
            return "source_changed"
        if prior["expires_at"] and datetime.fromisoformat(prior["expires_at"]).astimezone() <= datetime.now().astimezone():
            return "source_expired"
        if not isinstance(data.get("turns"), list) or not data["turns"]:
            return "invalid_snapshot"
    except (TypeError, ValueError, KeyError, IndexError, OverflowError):
        return "invalid_snapshot"
    return None


def _verified(db, check):
    if (check.get("binding") != "server_original_message_v1" or check.get("issues") != []
            or check.get("quote_match") is not True or check.get("claim_owner") != "user"
            or check.get("declared_role") != "user" or len(check.get("matches", [])) != 1):
        return
    m = check["matches"][0]
    owner, mid = str(m.get("sender_id") or ""), str(m.get("user_msg_id") or "")
    quote = m.get("quote")
    if (not owner or not mid or m.get("role") != "user" or m.get("origin") != "received_message"
            or str(m.get("session_id")) != owner or str(m.get("message_id")) != mid
            or not quote or quote != check.get("quote")
            or hashlib.sha256(quote.encode()).hexdigest() != m.get("text_sha256")):
        return
    rows = db.execute("SELECT platform, occurred_at, text, conflict, status FROM source_events "
                      "WHERE session_kind='private' AND session_id=? AND owner_id=? AND message_id=? LIMIT 2",
                      (owner, owner, mid)).fetchall()
    if len(rows) != 1:
        return
    platform, at, body, conflict, status = rows[0]
    if (not platform or platform == "unknown" or status not in ("ok","complete") or conflict
            or body != quote or not at or at != m.get("occurred_at")):
        return
    stamp = datetime.fromisoformat(at).astimezone()
    if stamp <= datetime.now().astimezone():
        return (owner, platform, quote), mid, stamp


def later_evidence(db, job_id):
    """A hint only, never an approval. Limit reads and return no source text or IDs."""
    try:
        row = db.execute("""
            SELECT m.id,c.details FROM memory_retry_jobs j
            JOIN memories m ON m.id=json_extract(CASE WHEN json_valid(j.payload) THEN j.payload END,'$.memory_id')
            JOIN memory_eval e ON e.memory_id=m.id JOIN memory_evidence_check c ON c.memory_id=m.id
            WHERE j.id=? AND j.state='deferred' AND j.kind='memory' AND m.status='active'
              AND m.source='auto' AND m.category IN ('喜好','习惯','底线')
              AND m.text=json_extract(j.payload,'$.expected_text')
              AND e.state='review' AND e.retention IN ('core','slow','fast')
              AND COALESCE(e.expires_at,'')='' AND COALESCE(e.relation_type,'') NOT IN ('revision','conflict')
              AND NOT EXISTS (SELECT 1 FROM memory_split_containers s WHERE s.source_id=m.id)
        """, (job_id,)).fetchone()
        if not row:
            return False
        first = _verified(db, json.loads(row[1]))
        if not first:
            return False
        for (details,) in db.execute("SELECT detail FROM memory_audit WHERE memory_id=? "
                                     "AND event='review_repeat_seen' ORDER BY id DESC LIMIT 20", (row[0],)):
            other = _verified(db, json.loads(details))
            if other and other[0] == first[0] and other[1] != first[1] and other[2] > first[2]:
                return True
    except (sqlite3.Error, TypeError, ValueError, KeyError, AttributeError, IndexError, OverflowError):
        return False
    return False
