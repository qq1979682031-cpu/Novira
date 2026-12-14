"""Shadow bridge for behavior corrections; never injects or approves in shadow mode."""

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from .behavior_learning import BehaviorLearning


class BehaviorShadow:
    def __init__(self, db, enabled=False, mode=None, owner_ids=None):
        self.mode = mode or ("shadow" if enabled else "off")
        self.enabled = bool(enabled) and self.mode in ("shadow", "assist")
        self.db = str(db)
        # 谁是「本人」。以前这里写死了一个号码，换个人用就得改代码。
        self.owner_ids = {str(x) for x in (owner_ids or ()) if str(x).strip()}
        self.learning = None
        if not self.enabled:
            return
        self.learning = BehaviorLearning(self.db)

    def active_rules(self, owner, scope, limit=2, request_key=""):
        """Rotate compact active requests without observations or extra model calls.

        Args:
            owner: Verified rule namespace.
            scope: Current conversation scope.
            limit: Maximum count, capped at two.
            request_key: Reserved request identifier.

        Returns:
            Up to two requirements containing only meaning and applicability.
        """
        if not self.enabled or self.mode != "assist":
            return []
        with sqlite3.connect(self.db) as con:
            rows = con.execute(
                "SELECT id,payload FROM behavior_corrections WHERE owner=? AND scope=? AND state='active' ORDER BY id",
                (owner, scope),
            ).fetchall()
        if not rows:
            return []
        cursors = getattr(self, "_rule_cursors", {})
        start = cursors.get((owner, scope), 0) % len(rows)
        count = max(0, min(int(limit), 2, len(rows)))
        selected = [rows[(start + i) % len(rows)] for i in range(count)]
        cursors[(owner, scope)] = (start + count) % len(rows)
        self._rule_cursors = cursors
        return [
            {
                "id": cid,
                "requirement": str(json.loads(raw).get("desired_change") or "").replace(
                    "\n", " "
                )[:60],
                "applies_when": str(json.loads(raw).get("applies_when") or "").replace(
                    "\n", " "
                )[:40],
            }
            for cid, raw in selected
        ]

    def _log(self, phase, owner, scope, payload, request_key=""):
        def clean(value):
            if isinstance(value, (str, int, float, bool)) or value is None:
                return value
            if isinstance(value, dict):
                return {str(k): clean(v) for k, v in value.items()}
            if isinstance(value, (list, tuple)):
                return [clean(x) for x in value]
            return str(value)[:200]

        safe = {}
        for k, v in (payload or {}).items():
            if k in ("user_text", "assistant_text"):
                safe[k + "_sha1"] = hashlib.sha1(str(v).encode("utf-8")).hexdigest()[
                    :16
                ]
                safe[k + "_len"] = len(str(v))
            elif k in ("text",):
                safe["text_sha1"] = hashlib.sha1(str(v).encode("utf-8")).hexdigest()[
                    :16
                ]
                safe["text_len"] = len(str(v))
            else:
                safe[k] = clean(v)
        with sqlite3.connect(self.db) as c:
            c.execute(
                "INSERT INTO behavior_shadow_log(phase,owner,scope,request_key,payload,at) VALUES(?,?,?,?,?,?)",
                (
                    phase,
                    owner,
                    scope,
                    request_key,
                    json.dumps(safe, ensure_ascii=False),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            c.execute(
                "DELETE FROM behavior_shadow_log WHERE id NOT IN "
                "(SELECT id FROM behavior_shadow_log ORDER BY id DESC LIMIT 1000)"
            )

    def propose_card(self, card, turns, owner="dad", scope="private", request_key=""):
        if not self.enabled:
            return None
        bu = card.get("behavior_update")
        if not isinstance(bu, dict):
            return None
        src = bu.get("source") if isinstance(bu.get("source"), dict) else {}
        quote = str(src.get("quote") or "").strip()
        if not quote:
            self._log(
                "propose_rejected",
                owner,
                scope,
                {"reason": "quote_required"},
                request_key,
            )
            return None
        # Only a real user turn from this extraction batch can be the source.
        candidates = []
        for idx, turn in enumerate(turns or []):
            if not turn.get("user_msg_id"):
                continue
            if self.owner_ids and str(turn.get("user_sender_id")) not in self.owner_ids:
                continue
            if turn.get("session_kind") != "private":
                continue
            if not turn.get("session_id") or not turn.get("captured_at"):
                continue
            text = str(turn.get("user") or "")
            if quote in text:
                candidates.append((idx, turn, text))
        wanted = src.get("turn")
        if isinstance(wanted, int) and 0 <= wanted < len(turns or []):
            candidates = [x for x in candidates if x[0] == wanted]
        if len(candidates) != 1:
            self._log(
                "propose_rejected",
                owner,
                scope,
                {
                    "reason": "source_not_unique_user_turn",
                    "quote_sha1": hashlib.sha1(quote.encode()).hexdigest()[:16],
                    "candidates": len(candidates),
                },
                request_key,
            )
            return None
        idx, turn, text = candidates[0]
        source = {
            "platform": "qq",
            "message_id": str(turn["user_msg_id"]),
            "speaker": "user",
            "quote": quote,
            "turn": idx,
            "session_id": str(turn.get("session_id") or ""),
            "occurred_at": str(turn.get("captured_at") or ""),
        }
        payload = {
            k: bu.get(k)
            for k in (
                "misunderstanding",
                "desired_change",
                "applies_when",
                "does_not_mean",
                "success_check",
                "supersedes",
                "intent",
            )
        }
        payload["source"] = source
        # Extracted memory IDs never authorize replacing an existing requirement.
        # The requirement editor binds replacements using its own numeric IDs.
        payload["supersedes"] = None
        try:
            cid = self.learning.propose(owner, scope, payload)
            self._log(
                "proposed_review",
                owner,
                scope,
                {
                    "correction_id": cid,
                    "source": source,
                    "supersedes": bu.get("supersedes"),
                },
                request_key,
            )
            return cid
        except ValueError as exc:
            self._log(
                "propose_rejected", owner, scope, {"reason": str(exc)}, request_key
            )
            return None

    def withdraw(self, cid, reviewer, note):
        if not self.enabled or not reviewer or not note:
            raise ValueError("explicit_review_required")
        with sqlite3.connect(self.db) as c:
            c.execute(
                "UPDATE behavior_corrections SET state='withdrawn' WHERE id=? AND state='active'",
                (cid,),
            )
            c.execute(
                "INSERT INTO behavior_audit(correction_id,event,detail,at) VALUES(?,?,?,?)",
                (
                    cid,
                    "withdrawn",
                    json.dumps(
                        {"reviewer": reviewer, "note": note}, ensure_ascii=False
                    ),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def note_capture(
        self,
        owner,
        scope,
        request_key,
        user_msg_id,
        assistant_msg_id,
        hit_ids,
        user_text,
        assistant_text,
    ):
        if not self.enabled:
            return
        self._log(
            "capture",
            owner,
            scope,
            {
                "user_msg_id": user_msg_id,
                "assistant_msg_id": assistant_msg_id,
                "hit_ids": list(hit_ids or []),
                "user_text": user_text,
                "assistant_text": assistant_text,
                "stage": "on_llm_response",
            },
            request_key,
        )
