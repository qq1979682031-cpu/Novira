"""Grounded, revisable interpretations of shared experiences, not new personality rules.

No autonomous side effects. The existing dialogue model supplies brief interpretations
in its existing extraction batch. Literal provenance does not prove the interpretation.
"""

import hashlib
try:
    from .identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import owner_id as _owner_id
import json
import math
import sqlite3
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone

try:
    from .relationship_understanding import bind_relationship
except ImportError:
    from relationship_understanding import bind_relationship

CHOICES = {"reply", "listen", "ask", "offer", "disagree", "quiet"}


ADJUSTMENT_ACTIONS = {
    "respond_to_content": {
        "contexts": ["casual", "support"],
        "instruction": "直接回应眼前的具体内容，表达自己的想法；轻松交流保持自然，建议留给确实需要建议的场景。",
    },
    "accept_praise": {
        "contexts": ["praise"],
        "instruction": "自然接住你的夸奖，表达当下的开心或自己的想法，保留原有人设的亲近。",
    },
    "listen_before_advice": {
        "contexts": ["support"],
        "instruction": "先听懂眼前的感受并回应具体内容，给对方表达的空间；确实需要帮助时再商量做法。",
    },
}


def response_adjustment(note):
    """Derive only bounded expression choices from source-bound user feedback.

    Args:
        note: Existing tentative interpretation with actual source quotations.

    Returns:
        A versioned low-risk expression option, or None. This is a conservative
        lexical qualification, not semantic proof, a persona edit or a success.
    """
    confidence = note.get("confidence")
    if type(confidence) not in (int, float) or not math.isfinite(confidence):
        return None
    if (
        note.get("learning_origin") != "dedicated_source_bound"
        or note.get("learning_kind")
        not in ("style", "response_style", "response_correction")
        or note.get("learning_applicability") in ("observe_only", "needs_revision")
        or note.get("response_adjustment_status") == "observe_only"
        or confidence < 0.7
    ):
        return None
    sources = note.get("sources") or []
    if not sources or any(
        x.get("speaker") != "user"
        or not x.get("message_id")
        or str(x.get("session_id")) != _owner_id()
        or not x.get("quote")
        for x in sources
    ):
        return None
    quotes = "\n".join(x["quote"] for x in sources).casefold()
    interpretation = str(note.get("understanding") or "")
    scope = str(note.get("scope") or "")
    qualified = []
    if "夸" in quotes and any(x in quotes for x in ("谢谢", "客套")):
        qualified.append("accept_praise")
    if any(
        x in quotes for x in ("不需要提醒", "不要建议", "别催", "不要安排", "别安排")
    ):
        qualified.append("listen_before_advice")
    if (
        any(x in quotes for x in ("端着", "太端", "像ai", "人机", "客套"))
        and any(x in interpretation for x in ("直接", "自然", "模板", "收尾"))
        and any(x in scope for x in ("日常", "闲聊", "轻松", "私聊"))
    ):
        qualified.append("respond_to_content")
    requested = note.get("response_adjustment")
    action = requested.get("action") if isinstance(requested, dict) else None
    if action is not None and action not in qualified:
        return None
    action = action or next(iter(qualified), None)
    if action is None:
        return None
    return {
        "version": "source_expression_v1",
        "action": action,
        "contexts": ADJUSTMENT_ACTIONS[action]["contexts"],
        "instruction": ADJUSTMENT_ACTIONS[action]["instruction"],
        "semantic_verified": False,
        "source_ids": list(dict.fromkeys(str(x["message_id"]) for x in sources)),
    }


class ExperienceLearning:
    def __init__(self, path):
        self.path = str(path)

    @contextmanager
    def connection(self):
        c = sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

    def initialize(self):
        with self.connection() as c:
            c.executescript("""
        CREATE TABLE IF NOT EXISTS shared_experiences(
        id INTEGER PRIMARY KEY, persona_id TEXT, owner_id TEXT, session_id TEXT,
        topic TEXT, revision INTEGER, previous_id INTEGER, state TEXT,
        persona_sha256 TEXT, payload TEXT, source_key TEXT UNIQUE, created_at TEXT);
        CREATE TABLE IF NOT EXISTS experience_choices(
        id INTEGER PRIMARY KEY, experience_id INTEGER, request_key TEXT UNIQUE,
        choice TEXT, status TEXT, receipt TEXT, feedback TEXT, created_at TEXT);
        CREATE TABLE IF NOT EXISTS experience_observations(
        request_key TEXT PRIMARY KEY, experience_id INTEGER NOT NULL, parent_request TEXT NOT NULL,
        user_message_id TEXT, input_text TEXT, input_at TEXT,
        generated_text TEXT, generated_sha256 TEXT, generated_chars INTEGER,
        sent_text TEXT DEFAULT '', sent_chars INTEGER DEFAULT 0, sent_parts INTEGER DEFAULT 0,
        delivery_state TEXT DEFAULT 'generated', delivery_reference TEXT, delivered_at TEXT,
        truncated INTEGER DEFAULT 0, created_at TEXT);
        CREATE TABLE IF NOT EXISTS experience_feedback_checks(
        id INTEGER PRIMARY KEY, request_key TEXT NOT NULL, feedback_message_id TEXT NOT NULL,
        outcome TEXT NOT NULL, eligible INTEGER NOT NULL DEFAULT 0, reason TEXT,
        observed_quote TEXT, source_json TEXT, created_at TEXT,
        UNIQUE(request_key,feedback_message_id));
        """)

    def record(
        self,
        update,
        turns,
        *,
        persona_id,
        persona_sha256,
        owner_id,
        session_id,
        prior_id=None,
        connection=None,
    ):
        if not all((persona_id, persona_sha256, owner_id, session_id)):
            raise ValueError("context_required")
        if any(
            not isinstance(update.get(k), str)
            or not update[k].strip()
            or len(update[k]) > 500
            for k in ("topic", "situation", "understanding", "scope", "uncertainty")
        ):
            raise ValueError("bounded_interpretation_required")
        choices = update.get("possible_choices")
        if (
            not isinstance(choices, list)
            or not choices
            or any(x not in CHOICES for x in choices)
        ):
            raise ValueError("invalid_choices")
        # A record describes possible responses, never an executable action or command.
        if "quiet" not in choices:
            raise ValueError("quiet_must_remain_possible")
        anchors = update.get("anchors")
        sources = []
        if not isinstance(anchors, list) or not 1 <= len(anchors) <= 4:
            raise ValueError("source_required")
        for a in anchors:
            i = a.get("turn")
            quote = a.get("quote")
            if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(turns):
                raise ValueError("bad_turn")
            t = turns[i]
            if (
                str(t.get("user_sender_id")) != owner_id
                or str(t.get("session_id")) != session_id
                or t.get("session_kind") != "private"
            ):
                raise ValueError("wrong_context")
            if (
                not t.get("user_msg_id")
                or not t.get("captured_at")
                or not isinstance(quote, str)
                or not quote.strip()
                or quote not in t.get("user", "")
            ):
                raise ValueError("unverified_user_source")
            sources.append(
                {
                    "message_id": str(t["user_msg_id"]),
                    "speaker": "user",
                    "quote": quote,
                    "captured_at": t["captured_at"],
                    "occurred_at": t.get("occurred_at"),
                    "session_id": session_id,
                }
            )
        payload = {
            k: update[k]
            for k in (
                "topic",
                "situation",
                "understanding",
                "scope",
                "uncertainty",
                "possible_choices",
            )
        }
        payload.update(
            sources=sources, interpretation_status="tentative", semantic_verified=False
        )
        if update.get("learning_origin") == "dedicated_source_bound":
            payload.update(
                learning_origin="dedicated_source_bound",
                learning_kind=update.get("learning_kind"),
                cue_terms=update.get("cue_terms") or [],
                confidence=update.get("confidence"),
                learning_applicability="tentative"
                if float(update.get("confidence", 0)) >= 0.65
                else "observe_only",
            )
        adjustment = response_adjustment(
            {**payload, "response_adjustment": update.get("response_adjustment")}
        )
        if adjustment:
            payload["response_adjustment"] = adjustment
        elif update.get("response_adjustment") is not None:
            payload["response_adjustment_status"] = "observe_only"
        if update.get("learning_kind") == "relationship":
            payload["relationship_context"] = bind_relationship(update, sources)
            if (
                payload["relationship_context"]["horizon"] == "uncertain"
                or payload["relationship_context"]["meaning"] == "uncertain"
            ):
                payload["learning_applicability"] = "observe_only"
        key = hashlib.sha256(
            json.dumps(
                [persona_id, owner_id, session_id, payload, prior_id],
                ensure_ascii=False,
                sort_keys=True,
            ).encode()
        ).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        with (
            nullcontext(connection) if connection is not None else self.connection()
        ) as c:
            if connection is None:
                c.execute("BEGIN IMMEDIATE")
            old = c.execute(
                "SELECT id FROM shared_experiences WHERE source_key=?", (key,)
            ).fetchone()
            if old:
                return old[0]
            revision = 1
            if prior_id is not None:
                prior = c.execute(
                    "SELECT * FROM shared_experiences WHERE id=?", (prior_id,)
                ).fetchone()
                if (
                    not prior
                    or prior["state"] != "current"
                    or any(
                        prior[k] != v
                        for k, v in [
                            ("persona_id", persona_id),
                            ("owner_id", owner_id),
                            ("session_id", session_id),
                            ("topic", update["topic"]),
                        ]
                    )
                ):
                    raise ValueError("invalid_revision")
                revision = prior["revision"] + 1
                c.execute(
                    "UPDATE shared_experiences SET state='superseded' WHERE id=?",
                    (prior_id,),
                )
            return c.execute(
                "INSERT INTO shared_experiences(persona_id,owner_id,session_id,topic,revision,previous_id,state,persona_sha256,payload,source_key,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    persona_id,
                    owner_id,
                    session_id,
                    update["topic"],
                    revision,
                    prior_id,
                    "current",
                    persona_sha256,
                    json.dumps(payload, ensure_ascii=False),
                    key,
                    now,
                ),
            ).lastrowid

    def contextual(self, ids, *, persona_id, owner_id, session_id, persona_sha256):
        """IDs must come from caller's actual retrieval, not every recent experience."""
        out = []
        with self.connection() as c:
            for mid in dict.fromkeys(ids):
                r = c.execute(
                    "SELECT * FROM shared_experiences WHERE id=? AND state='current'",
                    (mid,),
                ).fetchone()
                if not r:
                    continue
                payload = json.loads(r["payload"])
                if payload.get("learning_applicability") == "needs_revision" or (
                    payload.get("learning_origin") == "dedicated_source_bound"
                    and payload.get("learning_applicability") == "observe_only"
                ):
                    continue
                if payload.get("learning_kind") == "relationship":
                    try:
                        relation = bind_relationship(
                            payload, payload.get("sources") or []
                        )
                        if (
                            relation["horizon"] == "uncertain"
                            or relation["meaning"] == "uncertain"
                        ):
                            continue
                    except (ValueError, TypeError, AttributeError):
                        continue
                days = (
                    180
                    if payload.get("learning_origin") == "dedicated_source_bound"
                    and payload.get("learning_kind") in ("style", "lexicon")
                    else 30
                )
                if datetime.fromisoformat(r["created_at"]) < datetime.now(
                    timezone.utc
                ) - timedelta(days=days):
                    continue
                if any(
                    r[k] != v
                    for k, v in [
                        ("persona_id", persona_id),
                        ("owner_id", owner_id),
                        ("session_id", session_id),
                        ("persona_sha256", persona_sha256),
                    ]
                ):
                    continue
                out.append({"id": mid, **json.loads(r["payload"])})
                if len(out) == 2:
                    break
        return out

    @staticmethod
    def _reuse_key(row, identity):
        # Pin consent to this exact source revision and target prompt, never the display name.
        body = [identity, row["id"], row["source_key"], row["persona_sha256"], row["payload"]]
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()

    def reuse_options(self, identity, *, approved_only=False):
        if not identity or not all(identity.get(k) for k in
                ("persona_id", "persona_sha256", "owner_id", "session_id")):
            return {}
        if identity["session_id"] != identity["owner_id"]:
            return {}
        with self.connection() as c:
            exists = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='experience_reuse'").fetchone()
            if approved_only and not exists:
                return {}
            # Use the panel's exact window. A note can never stay active after
            # falling out of the list where the user could withdraw consent.
            rows = c.execute(
                "SELECT * FROM (SELECT * FROM shared_experiences WHERE persona_id=? AND owner_id=? "
                "AND session_id=? ORDER BY id DESC LIMIT 100) WHERE persona_sha256<>? AND state='current' "
                "AND created_at>=? ORDER BY id DESC",
                (identity["persona_id"], identity["owner_id"], identity["session_id"],
                 identity["persona_sha256"], (datetime.now(timezone.utc)-timedelta(days=180)).isoformat())
            ).fetchall()
            decisions = {x[0] for x in c.execute("SELECT token FROM experience_reuse")} if exists else set()
        options = {}
        for row in rows:
            token = self._reuse_key(row, identity)
            if not row["source_key"] or not row["persona_sha256"] or (approved_only and token not in decisions):
                continue
            try:
                old = dict(identity, persona_sha256=row["persona_sha256"])
                found = self.contextual([row["id"]], **old)
                if not found:
                    continue
                note = found[0]
                kind = note.get("learning_kind")
                if (note.get("learning_origin") != "dedicated_source_bound"
                        or note.get("learning_applicability") != "tentative"
                        or kind not in ("lexicon", "relationship")
                        or kind == "relationship" and note["relationship_context"]["horizon"] != "ongoing"
                        or not 0.65 <= float(note["confidence"]) <= 1):
                    continue
                sources = note["sources"]
                if not sources or not all(s.get("speaker") == "user" and s.get("message_id")
                        and s.get("quote") and str(s.get("session_id")) == identity["session_id"] for s in sources):
                    continue
                if not isinstance(note.get("cue_terms"), list):
                    continue
                cues = [t for t in note["cue_terms"] if isinstance(t, str) and len(t.strip()) >= 2
                        and any(t in s["quote"] for s in sources)]
                if cues:
                    options[row["id"]] = dict(token=token, approved=token in decisions, cues=cues, note=note)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        return options

    def set_reuse(self, identity, mid, token, enabled):
        if type(enabled) is not bool or type(mid) is not int:
            raise ValueError("invalid decision")
        choice = self.reuse_options(identity).get(mid)
        if not choice or choice["token"] != token:
            raise ValueError("review expired")
        with self.connection() as c:
            c.execute("CREATE TABLE IF NOT EXISTS experience_reuse(token TEXT PRIMARY KEY)")
            if enabled:
                c.execute("INSERT OR IGNORE INTO experience_reuse VALUES (?)", (token,))
            else:
                c.execute("DELETE FROM experience_reuse WHERE token=?", (token,))

    def inherited(self, identity, query):
        for option in self.reuse_options(identity, approved_only=True).values():
            if any(term in query for term in option["cues"]):
                return [option["note"]]
        return []

    def chose(self, eid, request_key, choice):
        if choice not in CHOICES or not request_key:
            raise ValueError("invalid_choice")
        with self.connection() as c:
            if not c.execute(
                "SELECT id FROM shared_experiences WHERE id=? AND state='current'",
                (eid,),
            ).fetchone():
                raise ValueError("not_current")
            c.execute(
                "INSERT OR IGNORE INTO experience_choices(experience_id,request_key,choice,status,created_at) VALUES(?,?,?,?,?)",
                (
                    eid,
                    request_key,
                    choice,
                    "chosen",
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def receipt(self, request_key, *, status, reference):
        if status not in ("generated", "sent", "failed", "quiet") or not reference:
            raise ValueError("receipt_required")
        with self.connection() as c:
            r = c.execute(
                "SELECT * FROM experience_choices WHERE request_key=?", (request_key,)
            ).fetchone()
            if not r:
                raise ValueError("choice_missing")
            if r["choice"] == "quiet" and status != "quiet":
                raise ValueError("quiet_not_a_sent_message")
            if r["status"] in ("sent", "quiet", "failed"):
                if r["status"] == status and r["receipt"] == str(reference):
                    return
                raise ValueError("terminal_receipt_immutable")
            c.execute(
                "UPDATE experience_choices SET status=?,receipt=? WHERE id=?",
                (status, str(reference), r["id"]),
            )

    def observe_generated(self, key, request, text, turn=None):
        """Bind bounded generated material to an actual selected interpretation.

        Args:
            key: Existing per-interpretation choice key.
            request: Runtime request identifier, not a model-provided ID.
            text: Generated reply, not evidence of delivery.
            turn: Optional server-captured private input.
        """
        turn = turn or {}
        with self.connection() as c:
            choice = c.execute(
                "SELECT experience_id FROM experience_choices WHERE request_key=?",
                (key,),
            ).fetchone()
            if not choice:
                raise ValueError("choice_missing")
            c.execute(
                "INSERT OR IGNORE INTO experience_observations"
                "(request_key,experience_id,parent_request,user_message_id,input_text,input_at,"
                "generated_text,generated_sha256,generated_chars,truncated,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    key,
                    choice["experience_id"],
                    request.split(":reply:", 1)[0],
                    str(turn.get("user_msg_id") or ""),
                    str(turn.get("user") or "")[:1000],
                    turn.get("occurred_at") or turn.get("captured_at"),
                    text[:2000],
                    hashlib.sha256(text.encode()).hexdigest(),
                    len(text),
                    int(len(text) > 2000 or len(str(turn.get("user") or "")) > 1000),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def observe_delivery(
        self, key, *, text="", accepted=True, complete=False, reference
    ):
        """Record actual adapter acceptance separately from generated text.

        Args:
            key: Choice key bound by the runtime to the sending event.
            text: Plain text actually passed to the adapter in this send.
            accepted: Whether this adapter call returned without error.
            complete: Whether all sends in the reply completed without error.
            reference: Runtime send reference, never an invented QQ message ID.
        """
        with self.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT * FROM experience_observations WHERE request_key=?", (key,)
            ).fetchone()
            if not row or not reference:
                return
            if row["delivery_state"] == "failed" or (
                complete and not text and row["delivery_state"] == "accepted"
            ):
                return
            body = row["sent_text"] or ""
            chars = row["sent_chars"]
            parts = row["sent_parts"]
            truncated = bool(row["truncated"])
            if accepted and text:
                body += ("\n" if body else "") + text
                chars += len(text)
                parts += 1
                truncated = truncated or len(body) > 2000 or parts > 8
                body = body[:2000]
            state = (
                "failed"
                if not accepted
                else "accepted"
                if complete and chars
                else "partial"
            )
            c.execute(
                "UPDATE experience_observations SET sent_text=?,sent_chars=?,sent_parts=?,delivery_state=?,"
                "delivery_reference=?,delivered_at=?,truncated=? WHERE request_key=?",
                (
                    body,
                    chars,
                    parts,
                    state,
                    str(reference)[:200],
                    datetime.now(timezone.utc).isoformat(),
                    int(truncated),
                    key,
                ),
            )

    def feedback(self, request_key, turn, assessment=None, connection=None):
        """Attach real later feedback and assess only witnessed delivered behavior.

        Args:
            request_key: Offered historical choice identifier.
            turn: Server-bound later user message and its source identity.
            assessment: Tentative interpretation with outcome, reason, observed_quote.
            connection: Optional transaction shared with version revisions.

        Returns:
            Assessment eligibility and outcome; no promise is counted as success.
        """
        assessment = assessment or {}
        with (
            nullcontext(connection) if connection is not None else self.connection()
        ) as c:
            if connection is None:
                c.execute("BEGIN IMMEDIATE")
            r = c.execute(
                "SELECT x.id,x.created_at,x.feedback,x.experience_id,e.owner_id,e.session_id,e.payload "
                "FROM experience_choices x JOIN shared_experiences e ON e.id=x.experience_id WHERE x.request_key=?",
                (request_key,),
            ).fetchone()
            if (
                not r
                or str(turn.get("user_sender_id")) != r["owner_id"]
                or str(turn.get("session_id")) != r["session_id"]
                or turn.get("session_kind") != "private"
                or not turn.get("user_msg_id")
                or not turn.get("user")
            ):
                raise ValueError("real_followup_required")
            try:
                at = datetime.fromisoformat(
                    turn.get("occurred_at") or turn["captured_at"]
                )
                if at.tzinfo is None or at < datetime.fromisoformat(r["created_at"]):
                    raise ValueError("not_later_feedback")
                if at > datetime.now(timezone.utc) + timedelta(minutes=5):
                    raise ValueError("future_feedback")
            except (KeyError, TypeError):
                raise ValueError("feedback_time_required")
            mid = str(turn["user_msg_id"])
            old = c.execute(
                "SELECT eligible,outcome FROM experience_feedback_checks WHERE request_key=? AND feedback_message_id=?",
                (request_key, mid),
            ).fetchone()
            if old:
                return dict(old)
            observation = c.execute(
                "SELECT * FROM experience_observations WHERE request_key=?",
                (request_key,),
            ).fetchone()
            outcome = assessment.get("outcome", "uncertain")
            if outcome not in ("supports", "contradicts", "uncertain"):
                raise ValueError("invalid_feedback_outcome")
            quote = str(assessment.get("observed_quote") or "")
            reason = str(
                assessment.get("reason")
                or "Feedback retained without a behavior assessment"
            )[:240]
            witnessed = bool(
                observation
                and observation["delivery_state"] == "accepted"
                and not observation["truncated"]
                and observation["sent_text"]
                and observation["delivered_at"]
                and datetime.fromisoformat(observation["delivered_at"]) < at
                and 0
                < (
                    at - datetime.fromisoformat(observation["delivered_at"])
                ).total_seconds()
                <= 86400
                and mid != str(observation["user_message_id"])
            )
            eligible = bool(
                witnessed
                and quote.strip()
                and quote in observation["sent_text"]
                and outcome != "uncertain"
            )
            if eligible and outcome == "supports":
                import re

                # An acknowledgement or future promise is not an observed change.
                if re.fullmatch(
                    r"[，。！!、；;\s]*(?:好[的啦]?|嗯[嗯呐]?|知道了|记住了|我会改[的]?|以后不会[了]?|下次注意|我会注意[的]?)[，。！!、；;\s]*",
                    quote,
                ):
                    eligible = False
                if re.search(
                    r"^(?:好的?[，。！!\s]*)?(?:我会改|我会注意|我一定会|我以后|以后我|以后不会|下次我|下次注意|记住了|知道了)",
                    quote.strip(),
                ):
                    eligible = False
            if eligible and outcome == "supports":
                import re

                if re.search(
                    r"(?:^|[，。…\s])(?:那)?我(?:以后|会改|会注意|一定会)|(?:^|[，。…\s])以后(?:我|就这样|不会)",
                    quote,
                ):
                    eligible = False
                if re.fullmatch(
                    r"[，。！!、；;\s]*(?:好[的啦]?|嗯[嗯呐]?|对[的]?|谢谢[你啦]?|爱你|真乖|棒棒[的]?)[，。！!、；;\s]*",
                    str(turn["user"]).strip(),
                ):
                    eligible = False
            if not eligible:
                outcome = "uncertain"
                reason = (
                    "No complete, source-bound delivered behavior supporting a scored outcome; "
                    + reason
                )
            feedback = json.loads(r["feedback"] or "[]")
            if not any(str(x["message_id"]) == mid for x in feedback):
                feedback.append(
                    {
                        "message_id": mid,
                        "text": turn["user"],
                        "at": turn["captured_at"],
                        "assessment": outcome if eligible else "unassessed",
                    }
                )
                c.execute(
                    "UPDATE experience_choices SET feedback=? WHERE id=?",
                    (json.dumps(feedback, ensure_ascii=False), r["id"]),
                )
            source = {
                "message_id": mid,
                "sender_id": str(turn["user_sender_id"]),
                "session_id": str(turn["session_id"]),
                "occurred_at": turn.get("occurred_at"),
                "captured_at": turn["captured_at"],
                "quote": turn["user"][:500],
                "quote_truncated": len(turn["user"]) > 500,
                "sha256": hashlib.sha256(turn["user"].encode()).hexdigest(),
            }
            c.execute(
                "INSERT INTO experience_feedback_checks(request_key,feedback_message_id,outcome,eligible,reason,"
                "observed_quote,source_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (
                    request_key,
                    mid,
                    outcome,
                    int(eligible),
                    reason[:500],
                    quote[:500],
                    json.dumps(source, ensure_ascii=False),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            if eligible and outcome == "contradicts":
                payload = json.loads(r["payload"])
                payload["learning_applicability"] = "needs_revision"
                payload["performance_status"] = "needs_revision"
                c.execute(
                    "UPDATE shared_experiences SET payload=? WHERE id=?",
                    (json.dumps(payload, ensure_ascii=False), r["experience_id"]),
                )
            return {"eligible": eligible, "outcome": outcome}

    def progress(self, experience_id):
        """Summarize independent feedback without claiming a stable learned trait.

        Args:
            experience_id: Exact interpretation version; old successes do not transfer.

        Returns:
            Delivery counts, distinct later feedback, and a conservative status.
        """
        with self.connection() as c:
            row = c.execute(
                "SELECT payload FROM shared_experiences WHERE id=?", (experience_id,)
            ).fetchone()
            observations = c.execute(
                "SELECT delivery_state,COUNT(*) AS n FROM experience_observations WHERE experience_id=? GROUP BY delivery_state",
                (experience_id,),
            ).fetchall()
            checks = c.execute(
                "SELECT f.*,o.parent_request FROM experience_feedback_checks f "
                "JOIN experience_observations o ON o.request_key=f.request_key WHERE o.experience_id=? ORDER BY f.id",
                (experience_id,),
            ).fetchall()
        latest = {}
        for check in checks:
            latest[check["parent_request"]] = dict(check)
        counted = set()
        counts = {"supports": 0, "contradicts": 0, "uncertain": 0}
        for check in sorted(latest.values(), key=lambda item: item["id"], reverse=True):
            if check["feedback_message_id"] in counted:
                continue
            counted.add(check["feedback_message_id"])
            counts[check["outcome"] if check["eligible"] else "uncertain"] += 1
        payload = json.loads(row["payload"]) if row else {}
        state = (
            "needs_revision"
            if payload.get("performance_status") == "needs_revision"
            else "initial_positive_feedback"
            if counts["supports"] >= 3 and not counts["contradicts"]
            else "observing"
        )
        return {
            "status": state,
            "feedback": counts,
            "delivery": {x["delivery_state"]: x["n"] for x in observations},
            "stable_change_verified": False,
        }
