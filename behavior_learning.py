"""Store interaction requirements and their explicit lifecycle changes."""

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone


def stamp():
    return datetime.now(timezone.utc).isoformat()


class BehaviorLearning:
    def __init__(self, db):
        self.db = str(db)
        with self.connect() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS behavior_corrections(
              id INTEGER PRIMARY KEY, owner TEXT NOT NULL, scope TEXT NOT NULL,
              payload TEXT NOT NULL, fingerprint TEXT UNIQUE NOT NULL,
              state TEXT NOT NULL DEFAULT 'review', created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS behavior_revisions(
              draft_id INTEGER PRIMARY KEY, replaces_id INTEGER NOT NULL,
              CHECK(draft_id <> replaces_id),
              FOREIGN KEY(draft_id) REFERENCES behavior_corrections(id),
              FOREIGN KEY(replaces_id) REFERENCES behavior_corrections(id));
            CREATE TABLE IF NOT EXISTS behavior_audit(
              id INTEGER PRIMARY KEY, correction_id INTEGER, event TEXT, detail TEXT, at TEXT);
            """)

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.db, timeout=15)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

    def propose(self, owner, scope, payload):
        required = (
            "source",
            "misunderstanding",
            "desired_change",
            "applies_when",
            "does_not_mean",
            "success_check",
        )
        if not owner or not scope or not isinstance(payload, dict):
            raise ValueError("missing_identity_or_payload")
        if any(not payload.get(k) for k in required):
            raise ValueError("incomplete_understanding")
        payload = dict(payload)
        payload["supersedes"] = None
        source = payload["source"]
        if not isinstance(source, dict) or any(
            not source.get(k) for k in ("platform", "message_id", "speaker", "quote")
        ):
            raise ValueError("source_required")
        if source["speaker"] != "user":
            raise ValueError("assistant_cannot_approve_own_correction")
        # Include the original message: new evidence is not silently deduplicated away.
        fingerprint = hashlib.sha256(
            json.dumps(
                [owner, scope, payload], ensure_ascii=False, sort_keys=True
            ).encode()
        ).hexdigest()
        with self.connect() as c:
            c.execute(
                "INSERT OR IGNORE INTO behavior_corrections(owner,scope,payload,fingerprint,created_at) VALUES(?,?,?,?,?)",
                (
                    owner,
                    scope,
                    json.dumps(payload, ensure_ascii=False),
                    fingerprint,
                    stamp(),
                ),
            )
            return c.execute(
                "SELECT id FROM behavior_corrections WHERE fingerprint=?",
                (fingerprint,),
            ).fetchone()[0]

    def approve(self, cid, verify_source, reviewer, note, supersedes=None):
        """verify_source must reread original text+speaker; reviewer checks scope/meaning.

        A quote match alone does not establish semantic entailment. No default approval.
        """
        if not reviewer or not note:
            raise ValueError("explicit_review_required")
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT * FROM behavior_corrections WHERE id=?", (cid,)
            ).fetchone()
            if row and row["state"] == "active":
                return
            if not row or row["state"] != "review":
                raise ValueError("not_reviewable")
            source = json.loads(row["payload"])["source"]
            if verify_source(source) is not True:
                raise ValueError("unverified_source")
            suggested_supersedes = supersedes
            relation = c.execute(
                "SELECT replaces_id FROM behavior_revisions WHERE draft_id=?", (cid,)
            ).fetchone()
            bound = relation["replaces_id"] if relation else None
            legacy = json.loads(row["payload"]).get("supersedes")
            if type(supersedes) is int and supersedes != bound:
                raise ValueError("replacement_not_bound")
            if not relation and type(legacy) is int:
                raise ValueError("replacement_not_bound")
            supersedes = bound
            if supersedes is not None:
                old = c.execute(
                    "SELECT * FROM behavior_corrections WHERE id=?", (supersedes,)
                ).fetchone()
                if (
                    not old
                    or old["state"] != "active"
                    or old["owner"] != row["owner"]
                    or old["scope"] != row["scope"]
                ):
                    raise ValueError("invalid_supersession")
                c.execute(
                    "UPDATE behavior_corrections SET state='superseded' WHERE id=?",
                    (supersedes,),
                )
            c.execute(
                "UPDATE behavior_corrections SET state='active' WHERE id=?", (cid,)
            )
            c.execute(
                "INSERT INTO behavior_audit(correction_id,event,detail,at) VALUES(?,?,?,?)",
                (
                    cid,
                    "approved",
                    json.dumps(
                        {
                            "reviewer": reviewer,
                            "note": note,
                            "supersedes": supersedes,
                            "ignored_reference": suggested_supersedes
                            if suggested_supersedes != supersedes
                            else None,
                        },
                        ensure_ascii=False,
                    ),
                    stamp(),
                ),
            )

    def revise(self, cid, changes, reviewer, note):
        """Revise an active requirement or replace a pending draft atomically.

        Args:
            cid: Requirement being edited.
            changes: Supported edited fields, with the original source preserved.
            reviewer: Current editor.
            note: Explanation retained in the change history.

        Returns:
            New pending requirement ID, or the same ID for an unchanged draft.

        Raises:
            ValueError: The original is no longer editable.
        """
        if not reviewer or not note:
            raise ValueError("explicit_review_required")
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT * FROM behavior_corrections WHERE id=?", (cid,)
            ).fetchone()
            if not row or row["state"] not in ("active", "review", "superseded"):
                raise ValueError("not_editable")
            payload = json.loads(row["payload"])
            for key in (
                "intent",
                "applies_when",
                "does_not_mean",
                "success_check",
                "desired_change",
            ):
                if changes.get(key):
                    payload[key] = changes[key]
            relation = c.execute(
                "SELECT replaces_id FROM behavior_revisions WHERE draft_id=?", (cid,)
            ).fetchone()
            previous = payload.get("supersedes")
            if row["state"] == "active":
                target = cid
            elif relation:
                target = relation["replaces_id"]
            elif (
                row["state"] == "superseded"
                and c.execute(
                    "SELECT 1 FROM behavior_revisions WHERE replaces_id=?", (cid,)
                ).fetchone()
            ):
                target = cid
            elif type(previous) is int:
                raise ValueError("replacement_not_bound")
            else:
                target = None
            payload["supersedes"] = target
            fingerprint = hashlib.sha256(
                json.dumps(
                    [row["owner"], row["scope"], payload],
                    ensure_ascii=False,
                    sort_keys=True,
                ).encode()
            ).hexdigest()
            if row["state"] == "superseded":
                existing = c.execute(
                    "SELECT id,state FROM behavior_corrections WHERE fingerprint=?",
                    (fingerprint,),
                ).fetchone()
                history = c.execute(
                    "SELECT detail FROM behavior_audit WHERE correction_id=? AND event='revised'",
                    (cid,),
                ).fetchall()
                if (
                    existing
                    and existing["state"] in ("review", "active")
                    and any(
                        json.loads(r["detail"]).get("replacement") == existing["id"]
                        for r in history
                    )
                ):
                    return existing["id"]
                raise ValueError("not_editable")
            inserted = c.execute(
                "INSERT OR IGNORE INTO behavior_corrections(owner,scope,payload,fingerprint,created_at) VALUES(?,?,?,?,?)",
                (
                    row["owner"],
                    row["scope"],
                    json.dumps(payload, ensure_ascii=False),
                    fingerprint,
                    stamp(),
                ),
            )
            new = c.execute(
                "SELECT id,state FROM behavior_corrections WHERE fingerprint=?",
                (fingerprint,),
            ).fetchone()
            if new["state"] != "review":
                raise ValueError("revision_not_pending")
            if target is not None:
                c.execute(
                    "INSERT OR IGNORE INTO behavior_revisions(draft_id,replaces_id) VALUES(?,?)",
                    (new["id"], target),
                )
                bound = c.execute(
                    "SELECT replaces_id FROM behavior_revisions WHERE draft_id=?",
                    (new["id"],),
                ).fetchone()
                if not bound or bound["replaces_id"] != target:
                    raise ValueError("replacement_not_bound")
            if inserted.rowcount == 0:
                return new["id"]
            if new["id"] != cid:
                if row["state"] == "review":
                    c.execute(
                        "UPDATE behavior_corrections SET state='superseded' WHERE id=?",
                        (cid,),
                    )
                c.execute(
                    "INSERT INTO behavior_audit(correction_id,event,detail,at) VALUES(?,?,?,?)",
                    (
                        cid,
                        "revised",
                        json.dumps(
                            {
                                "reviewer": reviewer,
                                "note": note,
                                "replacement": new["id"],
                            },
                            ensure_ascii=False,
                        ),
                        stamp(),
                    ),
                )
            return new["id"]

    def reject(self, cid, reviewer, note):
        if not reviewer or not note:
            raise ValueError("explicit_review_required")
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT * FROM behavior_corrections WHERE id=?", (cid,)
            ).fetchone()
            if row and row["state"] == "rejected":
                return
            if not row or row["state"] != "review":
                raise ValueError("not_rejectable")
            c.execute(
                "UPDATE behavior_corrections SET state='rejected' WHERE id=?", (cid,)
            )
            c.execute(
                "INSERT INTO behavior_audit(correction_id,event,detail,at) VALUES(?,?,?,?)",
                (
                    cid,
                    "rejected",
                    json.dumps(
                        {"reviewer": reviewer, "note": note}, ensure_ascii=False
                    ),
                    stamp(),
                ),
            )

    def withdraw(self, cid, reviewer, note):
        if not reviewer or not note:
            raise ValueError("explicit_review_required")
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT * FROM behavior_corrections WHERE id=?", (cid,)
            ).fetchone()
            if row and row["state"] == "withdrawn":
                return
            if not row or row["state"] != "active":
                raise ValueError("not_withdrawable")
            c.execute(
                "UPDATE behavior_corrections SET state='withdrawn' WHERE id=?", (cid,)
            )
            c.execute(
                "INSERT INTO behavior_audit(correction_id,event,detail,at) VALUES(?,?,?,?)",
                (
                    cid,
                    "withdrawn",
                    json.dumps(
                        {"reviewer": reviewer, "note": note}, ensure_ascii=False
                    ),
                    stamp(),
                ),
            )
