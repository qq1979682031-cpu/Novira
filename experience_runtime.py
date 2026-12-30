import sys as _sys

try:
    from .identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import owner_id as _owner_id
from pathlib import Path as _Path

_plugin_dir = str(_Path(__file__).resolve().parent)
for _up in (0, 1):
    _cand = str(_Path(_plugin_dir).parents[_up - 1]) if _up else _plugin_dir
    if (_Path(_cand) / "paths.py").exists():
        _plugin_dir = _cand
        break
if _plugin_dir not in _sys.path:
    _sys.path.insert(0, _plugin_dir)
import paths as _paths

"""Adapters for existing extraction, retrieval, generation and later feedback.

The model provides tentative interpretations, not executable instructions. No extra
provider call is made here. No external action is triggered by an experience.
"""

import hashlib
import json
from astrbot.api import logger
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import httpx
except ImportError:  # pragma: no cover
    from .soft_deps import Missing as _Missing

    httpx = _Missing("httpx")

from .contact_events import ContactEvents
from .experience_learning import (
    ADJUSTMENT_ACTIONS,
    ExperienceLearning,
    response_adjustment,
)


def response_material(note):
    """Keep learned response corrections out of ordinary conversation material.

    Args:
        note: Source-bound interpretation payload.

    Returns:
        Whether the note can be offered as tentative conversation background.
        This does not approve its factual or semantic correctness.
    """
    if note.get("learning_origin") != "dedicated_source_bound" or note.get(
        "learning_kind"
    ) not in ("style", "response_style", "response_correction"):
        return True
    sources = note.get("sources") or []
    return (
        float(note.get("confidence") or 0) >= 0.7
        and note.get("learning_applicability") not in ("observe_only", "needs_revision")
        and note.get("response_adjustment_status") != "observe_only"
        and bool(note.get("understanding"))
        and bool(note.get("scope"))
        and bool(sources)
        and all(
            isinstance(x, dict)
            and x.get("speaker") == "user"
            and x.get("message_id")
            and str(x.get("session_id")) == _owner_id()
            and x.get("quote")
            for x in sources
        )
    )


class ExperienceRuntime:
    def __init__(
        self,
        db,
        enabled=False,
        url="http://127.0.0.1:6193",
        persona_id="",
        persona_db=str(_paths.PERSONA_DB),
        contact_enabled=False,
    ):
        self.db = str(db)
        self.enabled = enabled is True
        self.url = url.rstrip("/")
        self.persona_id = persona_id
        self.persona_db = persona_db
        self.store = ExperienceLearning(db) if self.enabled else None
        if self.store:
            self.store.initialize()
        self.contact = (
            ContactEvents(db) if self.enabled and contact_enabled is True else None
        )
        if self.contact:
            self.contact.initialize()

    def identity(self):
        if not self.enabled:
            return None
        from .identity_who import persona_id

        selected = self.persona_id or persona_id()
        if not selected or not _owner_id():
            return None
        with closing(
            sqlite3.connect(Path(self.persona_db).as_uri() + "?mode=ro", uri=True)
        ) as c:
            r = c.execute(
                "SELECT system_prompt FROM personas WHERE persona_id=?",
                (selected,),
            ).fetchone()
        if not r or not str(r[0] or "").strip():
            return None
        return {
            "persona_id": selected,
            "persona_sha256": hashlib.sha256(r[0].strip().encode()).hexdigest(),
            "owner_id": _owner_id(),
            "session_id": _owner_id(),
        }

    def extraction_context(self, turns=None):
        identity = self.identity()
        if not identity:
            return None
        with self.store.connection() as c:
            rs = c.execute(
                "SELECT id,payload,created_at FROM shared_experiences WHERE state='current' AND persona_id=? AND persona_sha256=? AND owner_id=? AND session_id=? AND created_at>=? ORDER BY id DESC LIMIT 4",
                tuple(
                    identity[k]
                    for k in ("persona_id", "persona_sha256", "owner_id", "session_id")
                )
                + ((datetime.now(timezone.utc) - timedelta(days=180)).isoformat(),),
            ).fetchall()
            cutoff = datetime.now(timezone.utc)
            if turns:
                times = []
                for turn in turns:
                    try:
                        stamp = datetime.fromisoformat(
                            turn.get("occurred_at") or turn["captured_at"]
                        )
                        if stamp.tzinfo is not None:
                            times.append(stamp)
                    except (ValueError, TypeError, KeyError):
                        pass
                if times:
                    cutoff = min(cutoff, max(times))
            cutoff = cutoff.astimezone(timezone.utc)
            choices = c.execute(
                "SELECT x.request_key,x.experience_id,x.choice,x.status,o.input_text,o.user_message_id,"
                "o.generated_text,o.sent_text,o.delivery_state,o.delivered_at,o.truncated "
                "FROM experience_choices x JOIN shared_experiences e ON x.experience_id=e.id "
                "LEFT JOIN experience_observations o ON o.request_key=x.request_key "
                "WHERE e.persona_id=? AND e.owner_id=? AND e.session_id=? AND e.persona_sha256=? "
                "AND e.state='current' AND x.created_at>=? AND x.created_at<? ORDER BY (o.delivery_state='accepted') DESC,x.id DESC LIMIT 8",
                (
                    identity["persona_id"],
                    identity["owner_id"],
                    identity["session_id"],
                    identity["persona_sha256"],
                    (cutoff - timedelta(days=1)).isoformat(),
                    cutoff.isoformat(),
                ),
            ).fetchall()
        with closing(
            sqlite3.connect(Path(self.persona_db).as_uri() + "?mode=ro", uri=True)
        ) as c:
            p = c.execute(
                "SELECT system_prompt FROM personas WHERE persona_id=?",
                (identity["persona_id"],),
            ).fetchone()
        reference = str(p[0] or "").strip() if p else ""
        if hashlib.sha256(reference.encode()).hexdigest() != identity["persona_sha256"]:
            return None
        offered = []
        choice_chars = 0
        for row in choices:
            item = dict(row)
            item.pop("generated_text", None)
            complete = bool(
                item.get("delivery_state") == "accepted" and not item.get("truncated")
            )
            if not complete:
                item["sent_text"] = ""
            size = len(str(item.get("input_text") or "")) + len(
                str(item.get("sent_text") or "")
            )
            if choice_chars + size > 2400:
                continue
            item["content_complete"] = complete
            offered.append(item)
            choice_chars += size
            if len(offered) >= 4:
                break
        relevant = list(dict.fromkeys(item["experience_id"] for item in offered))
        existing = {row["id"]: row for row in rs}
        with self.store.connection() as c:
            for eid in relevant:
                if eid not in existing:
                    row = c.execute(
                        "SELECT id,payload,created_at FROM shared_experiences WHERE id=? AND state='current' "
                        "AND persona_id=? AND persona_sha256=? AND owner_id=? AND session_id=?",
                        (
                            eid,
                            identity["persona_id"],
                            identity["persona_sha256"],
                            identity["owner_id"],
                            identity["session_id"],
                        ),
                    ).fetchone()
                    if row:
                        existing[eid] = row
        rs = [
            existing[eid]
            for eid in dict.fromkeys(relevant + list(existing))
            if eid in existing
        ][:4]
        return {
            "dedicated_learning": True,
            "contact_enabled": self.contact is not None,
            "deferred_contacts": self.contact.deferred(identity)
            if self.contact
            else [],
            "identity": identity,
            "persona_reference": reference,
            "experiences": [
                {"id": r["id"], **json.loads(r["payload"])}
                for r in rs
                if json.loads(r["payload"]).get("learning_origin")
                == "dedicated_source_bound"
                or datetime.fromisoformat(r["created_at"])
                >= datetime.now(timezone.utc) - timedelta(days=30)
            ],
            "choices": offered,
        }

    def ingest(self, card, turns, provided, connection=None):
        if not self.store or not provided:
            return None
        identity = self.identity()
        if identity != provided.get("identity"):
            raise ValueError("persona_changed_during_extraction")
        update = card.get("experience_update")
        result = None
        if isinstance(update, dict):
            update = dict(update)
            update.pop("learning_origin", None)
            prior = update.get("prior_id")
            allowed = {r["id"] for r in provided.get("experiences", [])}
            if prior is not None and (isinstance(prior, bool) or prior not in allowed):
                raise ValueError("unprovided_revision")
            result = self.store.record(
                update, turns, prior_id=prior, connection=connection, **identity
            )
        fb = card.get("experience_feedback")
        if isinstance(fb, dict):
            key = fb.get("request_key")
            i = fb.get("turn")
            q = fb.get("quote")
            if key not in {x["request_key"] for x in provided.get("choices", [])}:
                raise ValueError("unprovided_feedback_target")
            if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(turns):
                raise ValueError("bad_feedback_turn")
            t = turns[i]
            if not isinstance(q, str) or not q.strip() or q not in t.get("user", ""):
                raise ValueError("feedback_quote_mismatch")
            self.store.feedback(key, t, fb.get("assessment"), connection=connection)
        proposal = card.get("contact_opportunity")
        if self.contact and isinstance(proposal, dict):
            self.contact.offer(proposal, turns, identity)
        return result

    def select(self, query, session_id=_owner_id(), transport=None):
        """Select scoped conversation notes; response corrections remain background records.

        Args:
            query: Current conversation message.
            session_id: Actual private conversation owner.
            transport: Optional HTTP-compatible transport for local tests.

        Returns:
            At most two current source-bound interpretation notes.
        """
        identity = self.identity()
        if (
            not identity
            or str(session_id) != identity["session_id"]
            or not str(query or "").strip()
        ):
            return []
        lexical, relationships, semantic = [], [], []
        with self.store.connection() as c:
            rows = c.execute(
                "SELECT id,payload FROM shared_experiences WHERE state='current' AND persona_id=? AND owner_id=? AND session_id=? AND persona_sha256=? AND created_at>=? ORDER BY id DESC LIMIT 40",
                tuple(
                    identity[k]
                    for k in ("persona_id", "owner_id", "session_id", "persona_sha256")
                )
                + ((datetime.now(timezone.utc) - timedelta(days=180)).isoformat(),),
            ).fetchall()
        if not rows:
            return self.store.inherited(identity, str(query))
        for row in rows:
            p = json.loads(row["payload"])
            if (
                p.get("learning_origin") != "dedicated_source_bound"
                or float(p.get("confidence", 0)) < 0.65
            ):
                continue
            if p.get("learning_kind") == "lexicon" and any(
                term in str(query) for term in p.get("cue_terms", [])
            ):
                lexical.append(row["id"])
            elif p.get("learning_kind") == "relationship" and any(
                term in str(query) for term in p.get("cue_terms", [])
            ):
                relationships.append(row["id"])

        data = {"query": str(query)[:2000], **identity, "top_k": 4}
        try:
            response = (transport or httpx).post(
                self.url + "/experience/search", json=data, timeout=1.5
            )
            response.raise_for_status()
            body = response.json()
            if (
                body.get("namespace") == "experience"
                and Path(body.get("db", "")).resolve() == Path(self.db).resolve()
            ):
                candidates = [
                    r
                    for r in body.get("results", [])
                    if isinstance(r, dict)
                    and isinstance(r.get("id"), int)
                    and float(r.get("score", 0)) >= 0.58
                ]
                candidates.sort(key=lambda r: float(r["score"]), reverse=True)
                eligible_notes = []
                for candidate in candidates:
                    eligible_notes.extend(
                        note
                        for note in self.store.contextual([candidate["id"]], **identity)
                        if response_material(note)
                    )
                eligible = {n["id"] for n in eligible_notes}
                candidates = [r for r in candidates if r["id"] in eligible]
                if (
                    len(candidates) < 2
                    or float(candidates[0]["score"]) - float(candidates[1]["score"])
                    >= 0.02
                ):
                    semantic = [r["id"] for r in candidates[:2]]
                    relationships.extend(
                        n["id"]
                        for n in eligible_notes
                        if n["id"] in semantic
                        and n.get("learning_kind") == "relationship"
                    )
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            pass
        ids = list(dict.fromkeys(relationships[:1] + lexical[:1] + semantic))[:2]
        return [
            note
            for note in self.store.contextual(ids, **identity)
            if response_material(note)
        ] or self.store.inherited(identity, str(query))

    def adjustments(self, query, session_id=_owner_id(), *, understanding=None):
        """Offer an existing expression choice for the understood interaction.

        Args:
            query: Actual current message, never a model-provided identity.
            session_id: Owner session already checked by the caller.
            understanding: Current request's source-bound semantic appraisal.

        Returns:
            Execution-only notes; raw complaints remain excluded from material.
        """
        identity = self.identity()
        if (
            not identity
            or str(session_id) != identity["session_id"]
            or not isinstance(understanding, dict)
            or understanding.get("owner_private") is not True
        ):
            return []
        decision = understanding.get("expression")
        if (
            not isinstance(decision, dict)
            or decision.get("text_sha")
            != hashlib.sha256(str(query or "").encode("utf-8")).hexdigest()[:16]
            or decision.get("context") not in ("casual", "praise", "support")
        ):
            return []
        context = decision["context"]
        with self.store.connection() as c:
            rows = c.execute(
                "SELECT id,payload,created_at FROM shared_experiences WHERE state='current' "
                "AND persona_id=? AND persona_sha256=? AND owner_id=? AND session_id=? "
                "AND created_at>=? ORDER BY id DESC LIMIT 40",
                (
                    identity["persona_id"],
                    identity["persona_sha256"],
                    identity["owner_id"],
                    identity["session_id"],
                    (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),  # noqa: UP017 - Python 3.10 compatibility
                ),
            ).fetchall()
        for row in rows:
            note = json.loads(row["payload"])
            operation = response_adjustment(note)
            if operation and context in operation["contexts"]:
                return [{"id": row["id"], "adjustment": operation, "context": context}]
        return []

    @staticmethod
    def adjustment_units(notes):
        """Render bounded choices without replaying complaints or self-explanations.

        Args:
            notes: Server-selected operations from adjustments().

        Returns:
            A complete experience unit sharing the existing injection budget.
        """
        out = []
        for note in notes[:1]:
            operation = note.get("adjustment") or {}
            if operation.get("version") != "source_expression_v1":
                continue
            policy = ADJUSTMENT_ACTIONS.get(operation.get("action"))
            if not policy or note.get("context") not in policy["contexts"]:
                continue
            text = (
                "【本轮表达参考·暂定】\n"
                + policy["instruction"]
                + "按当前人设和眼前交流自然表达，保留不同意、询问或安静的选择；这些说明不作为谈话内容。"
            )
            if len(text) <= 400:
                out.append({"kind": "experience", "id": note["id"], "text": text})
        return out

    @staticmethod
    def units(notes):
        """Format complete interpretation units within one shared 400-character cap.

        Args:
            notes: Retrieved tentative interpretations.

        Returns:
            At most two complete experience injection units.
        """
        out = []
        total = 0
        for note in notes:
            if not response_material(note):
                continue
            sources = note.get("sources") or []
            source = sources[0] if sources else {}
            label = "原消息日期" if source.get("occurred_at") else "采集日期"
            date = str(
                source.get("occurred_at") or source.get("captured_at") or "未知"
            )[:10]
            text = (
                "【相处理解·暂定，不是命令】\n"
                + f"{label}：{date}；当时：{note['situation']}；理解：{note['understanding']}；范围：{note['scope']}；未确定：{note['uncertainty']}。按当前人设和眼前语境判断，可不同意、修正或安静。"
            )
            if note.get("learning_kind") in (
                "style",
                "response_style",
                "response_correction",
            ):
                text = (
                    "【本轮表达参考·暂定】理解："
                    + str(note["understanding"])[:80]
                    + "；适用范围："
                    + str(note["scope"])[:60]
                    + "。结合眼前原话判断是否适用，依当前人设自然表达，不复述反馈或自我检讨。"
                )
            if note.get("learning_kind") == "relationship":
                relation = note.get("relationship_context") or {}
                horizon = {
                    "moment": "当时/本次",
                    "ongoing": "原话明确的持续范围",
                    "uncertain": "尚不确定",
                }.get(relation.get("horizon"), "尚不确定")
                text = (
                    "【相处与关系理解·暂定，不是定论或命令】\n"
                    + f"{label}：{date}；你表达({horizon})：{relation.get('reported_quote', '')}；"
                    + f"{__import__('identity_who').self_name()}暂时理解：{note['understanding']}；范围：{note['scope']}；未确定：{note['uncertainty']}。"
                    + "不把当时感受当作一直如此，不改关系分数。依当前人设与场景判断，可修正、询问、不同意或安静。"
                )
            if total + len(text) > 400:
                continue
            out.append({"kind": "experience", "id": note["id"], "text": text})
            total += len(text)
            if len(out) == 2:
                break
        return out

    def generated(self, ids, request_key, choice="reply", text="", turn=None):
        if not self.store or not request_key:
            return []
        keys = []
        for eid in ids:
            key = f"{request_key}:experience:{eid}"
            self.store.chose(eid, key, choice)
            self.store.receipt(
                key,
                status="quiet" if choice == "quiet" else "generated",
                reference="decision:" + hashlib.sha256(text.encode()).hexdigest(),
            )
            self.store.observe_generated(key, request_key, text, turn)
            keys.append(key)
        return keys

    def adapter_receipt(self, keys, *, accepted, reference, text="", complete=True):
        if not self.store or not reference:
            return
        for key in keys:
            self.store.observe_delivery(
                key,
                text=text,
                accepted=accepted,
                complete=complete,
                reference=reference,
            )
            self.store.receipt(
                key, status="sent" if accepted else "failed", reference=reference
            )

    def bind_delivery(self, event, keys):
        """Observe this event's actual send calls without changing their messages.

        Args:
            event: Actual framework event for Dad's private reply.
            keys: Runtime-bound choice keys for the current generated response.
        """
        if not self.enabled or not callable(getattr(event, "send", None)):
            return
        try:
            if not event.is_private_chat() or str(event.get_sender_id()) != _owner_id():
                return
            event.set_extra("_xiaop_experience_keys", list(keys))
            event.set_extra("_xiaop_experience_send_failed", False)
            if not keys:
                return
            if event.get_extra("_xiaop_experience_delivery_bound", False):
                return
            original = event.send
            runtime = self

            async def observed_send(chain, *args, **kwargs):
                """Forward the adapter call and retain only its actual outcome.

                Args:
                    chain: Original message chain, forwarded unmodified.
                    args: Positional adapter arguments.
                    kwargs: Keyword adapter arguments.

                Returns:
                    The original adapter result.
                """
                current = list(event.get_extra("_xiaop_experience_keys", []) or [])
                text = "".join(
                    str(getattr(part, "text", "") or "")
                    for part in (getattr(chain, "chain", []) or [])
                    if getattr(part, "type", None) == "Plain"
                )
                try:
                    result = await original(chain, *args, **kwargs)
                    if result is False:
                        event.set_extra("_xiaop_experience_send_failed", True)
                        for key in current:
                            try:
                                runtime.store.observe_delivery(
                                    key, accepted=False, reference="adapter_declined"
                                )
                            except Exception as exc:  # noqa: BLE001 - observation must not change sending
                                logger.debug(
                                    "Experience observation unavailable: %s",
                                    type(exc).__name__,
                                )
                        return result
                except Exception:
                    event.set_extra("_xiaop_experience_send_failed", True)
                    for key in current:
                        try:
                            runtime.store.observe_delivery(
                                key, accepted=False, reference="adapter_exception"
                            )
                        except Exception as exc:  # noqa: BLE001 - observation must not change sending
                            logger.debug(
                                "Experience observation unavailable: %s",
                                type(exc).__name__,
                            )
                    raise
                for key in current:
                    try:
                        runtime.store.observe_delivery(
                            key,
                            text=text,
                            accepted=True,
                            complete=False,
                            reference="event.send:adapter_accepted",
                        )
                    except Exception as exc:  # noqa: BLE001 - observation must not change sending
                        logger.debug(
                            "Experience observation unavailable: %s", type(exc).__name__
                        )
                return result

            event.send = observed_send
            event.set_extra("_xiaop_experience_delivery_bound", True)
        except (AttributeError, TypeError):
            return

    def finish_delivery(self, event):
        """Finalize witnessed sends; a framework hook alone never proves delivery.

        Args:
            event: Same private framework event as the bound send wrapper.
        """
        if not self.store:
            return
        try:
            keys = event.get_extra("_xiaop_experience_keys", []) or []
            if (
                not keys
                or not event.is_private_chat()
                or str(event.get_sender_id()) != _owner_id()
            ):
                return
            if event.get_extra("_xiaop_experience_send_failed", False):
                return
            result = event.get_result()
            if (
                not result
                or not callable(getattr(result, "is_llm_result", None))
                or not result.is_llm_result()
            ):
                return
            for key in keys:
                with self.store.connection() as c:
                    row = c.execute(
                        "SELECT delivery_state,sent_parts FROM experience_observations WHERE request_key=?",
                        (key,),
                    ).fetchone()
                if (
                    not row
                    or not row["sent_parts"]
                    or row["delivery_state"] == "failed"
                ):
                    continue
                self.store.observe_delivery(
                    key, complete=True, reference="event.send:reply_finished"
                )
                self.store.receipt(
                    key, status="sent", reference="event.send:reply_finished"
                )
        except (AttributeError, TypeError, ValueError):
            return
