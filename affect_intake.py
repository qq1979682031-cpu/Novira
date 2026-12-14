"""Pure affect source binding for the V1 emotion contract.

This module never writes emotion state, never calls a model and never trusts
assistant self-report as evidence. Source identity, source version and proposal
identity are deliberately separate.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime
from typing import Any

from . import time_facts

CONTRACT_VERSION = "affect_v1"
EMOTIONS = {"joy", "anger", "sadness", "fear", "affection", "aversion", "desire"}
INTENSITIES = {"mild", "moderate", "strong"}
CONTEXTS = {"actual", "joke", "hypothetical", "quoted", "uncertain"}
TRANSITIONS = {"arise", "ease", "resolve", "reappraise"}
WISH_KINDS = {"share", "ask", "explore", "quiet"}
EVENT_KINDS = {"tool_result", "send_receipt", "external_event"}
EVENT_STATUSES = {"success", "failed", "pending", "unknown", "declined"}
MAX_ITEMS = 2
MAX_REFS = 3


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _time(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.isoformat()


def _iso_ts(value: Any) -> float | None:
    """把来源里的 ISO 时刻换成时间戳；拿不准就 None（相对日期锚定用）。"""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return None


def _event_time_json(raw: Any, *, anchor_iso: Any = None, origin: str = "source") -> dict:
    """把一个来源/模型给的事件时间校验成可落库的形态；不可信就返回空。"""
    if raw in (None, ""):
        return {}
    fact = time_facts.parse(raw, anchor_ts=_iso_ts(anchor_iso), origin=origin)
    return time_facts.to_json(fact)


def _support_json(text_time) -> dict:
    """原话时间表达的出处：哪一段字、支不支持钟点。"""
    if not isinstance(text_time, dict):
        return {}
    fact = text_time.get("fact") or {}
    return {
        "span": str(text_time.get("span") or "")[:40],
        "start": int(text_time.get("start") or 0),
        "end": int(text_time.get("end") or 0),
        "has_clock": bool(text_time.get("has_clock")),
        "period": str(text_time.get("period") or "")[:8],
        "kind": str(fact.get("kind") or "unknown"),
    }


def _verify_model_time(raw, anchor_source: dict) -> tuple[dict, str]:
    """核对模型提议的事件时间是否被这条来源的原话支持。

    Returns:
        ``(可落库的时间事实, 说明码)``。核不过就返回 ``({}, 原因)``：
        宁可未知，也不给原话补一个它没说的钟点。
    """
    anchor_ts = _iso_ts(anchor_source.get("occurred_at"))
    proposed = time_facts.parse(raw, anchor_ts=anchor_ts, origin="model")
    if not time_facts.usable(proposed):
        return {}, "model_time_unparsable"

    text_time = time_facts.extract_from_text(
        str(anchor_source.get("text") or ""), anchor_ts=anchor_ts, origin="source"
    )
    if text_time is None:
        # 原话里没有任何时间表达：不能接受模型凭空给的日期。
        return {}, "no_text_support"
    text_fact = text_time.get("fact") or {}
    if not time_facts.usable(text_fact):
        return {}, "text_time_unusable"
    if not time_facts.same_instant(text_fact, proposed):
        return {}, "model_time_contradicts_source"

    support = {
        "span": str(text_time.get("span") or "")[:40],
        "start": int(text_time.get("start") or 0),
        "end": int(text_time.get("end") or 0),
        "has_clock": bool(text_time.get("has_clock")),
    }
    if proposed.get("precision") == time_facts.PRECISION_MINUTE and not support["has_clock"]:
        # 原话只有日期，模型补的钟点没有出处：收窄到日期精度，钟点丢掉。
        narrowed = time_facts.parse(text_fact.get("date"), anchor_ts=anchor_ts, origin="model")
        out = time_facts.to_json(narrowed)
        out["support"] = support
        out["note"] = "clock_dropped"
        return out, "clock_dropped"
    out = time_facts.to_json(proposed)
    out["support"] = support
    return out, ""


def _event_time_of(source: dict) -> dict:
    """读回已经校验过的结构；旧记录没有这个字段就当未知。"""
    raw = source.get("event_time")
    if not isinstance(raw, dict) or not raw:
        return {}
    # 读回不许把 origin 升级：旧记录没有标记就给明确的兼容值 legacy。
    fact = time_facts.parse(raw, origin=str(raw.get("origin") or "legacy"))
    out = time_facts.to_json(fact)
    if raw.get("support") and isinstance(raw.get("support"), dict):
        out["support"] = dict(raw["support"])
    if raw.get("note"):
        out["note"] = str(raw["note"])[:32]
    return out


def _identity(identity: Any) -> dict[str, str] | None:
    if not isinstance(identity, dict):
        return None
    keys = ("persona_id", "persona_sha256", "owner_id", "session_id")
    if any(
        not isinstance(identity.get(key), str) or not identity[key]
        for key in keys
    ):
        return None
    return {key: identity[key] for key in keys}


def _prior_public(episode: dict) -> dict | None:
    raw_id = episode.get("id")
    if isinstance(raw_id, bool) or not isinstance(raw_id, (int, str)):
        return None
    prior_id = str(raw_id).strip()
    emotion = episode.get("emotion")
    target = _text(episode.get("target")).strip()
    if not prior_id or emotion not in EMOTIONS or not target or len(target) > 60:
        return None
    occurred = _time(episode.get("occurred_at"))
    summary = _text(episode.get("summary") or episode.get("appraisal")).strip()
    if len(summary) > 120:
        summary = summary[:120]
    state = _text(episode.get("state") or "unknown")[:32]
    return {
        "id": prior_id,
        "emotion": emotion,
        "target": target,
        "state": state,
        "occurred_at": occurred,
        "summary": summary,
    }


def prepare_affect_context(
    turns: Any,
    identity: Any,
    observed_events: Any = (),
    provided_episodes: Any = (),
) -> dict:
    """Build the only source map a model may reference for one batch.

    Args:
        turns: Actual private turns; user text, ids, session and time are checked.
        identity: Server-owned persona/owner/session identity.
        observed_events: Already captured tool/event receipts with bounded content.
        provided_episodes: Already scoped prior episodes for transition binding.

    Returns:
        A bounded context with ``sources``, a model-public view, and prior ids.
        Invalid inputs are omitted; this is not an emotion judgment.
    """
    owner = _identity(identity)
    errors: list[dict] = []
    sources: dict[str, dict] = {}
    public_sources: list[dict] = []
    public_prior: list[dict] = []
    prior_ids: list[str] = []
    if owner is None:
        return {
            "contract_version": CONTRACT_VERSION,
            "identity": None,
            "sources": {},
            "public": {"sources": [], "prior": [], "prior_ids": []},
            "prior_ids": [],
            "errors": [{"code": "invalid_identity"}],
        }

    if not isinstance(turns, (list, tuple)):
        turns = []
    for index, turn in enumerate(turns):
        if not isinstance(turn, dict):
            errors.append({"turn": index, "code": "invalid_turn"})
            continue
        text = _text(turn.get("user"))
        message_id = str(turn.get("user_msg_id") or "")
        occurred = _time(turn.get("occurred_at")) or _time(turn.get("captured_at"))
        if (
            not text.strip()
            or not message_id
            or not occurred
            or str(turn.get("session_id") or "") != owner["session_id"]
            or str(turn.get("user_sender_id") or "") != owner["owner_id"]
            or turn.get("session_kind") != "private"
        ):
            errors.append({"turn": index, "code": "not_private_owner_source"})
            continue
        ref = f"u:{index}"
        content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        source_identity = _digest(
            {
                "contract": CONTRACT_VERSION,
                "persona_id": owner["persona_id"],
                "owner_id": owner["owner_id"],
                "session_id": owner["session_id"],
                "kind": "user",
                "message_id": message_id,
            }
        )
        # 原话里的时间表达：这是事件时间的生产入口，不靠外部注入字段。
        # "昨天吃火锅" 这种普通聊天就能得到日期精度的事实，并留下原文出处。
        text_time = time_facts.extract_from_text(
            text, anchor_ts=_iso_ts(occurred), origin="source"
        )
        text_fact = (text_time or {}).get("fact")
        supplied_time = (
            turn.get("event_time")
            if turn.get("event_time") not in (None, "")
            else turn.get("event_occurred_at")
        )
        supplied_fact = (
            _event_time_json(supplied_time, anchor_iso=occurred, origin="source")
            if supplied_time not in (None, "")
            else {}
        )
        sources[ref] = {
            "ref": ref,
            "kind": "user",
            "speaker": "user",
            "turn": index,
            "message_id": message_id,
            "text": text,
            "content_sha256": content_hash,
            "occurred_at": occurred,
            # 事情本身发生的时刻由服务端校验后随来源保存；原话里的"昨天"
            # 以这条消息的时刻锚定，保留日期精度。
            # 调用方明确给的时间优先（那是平台侧证据），否则用原话里的表达。
            "event_time": supplied_fact
            or (time_facts.to_json(text_fact) if time_facts.usable(text_fact) else None),
            # 这份时间是从哪来的：调用方给的 / 原话里读出来的。
            "event_time_from": "caller" if supplied_fact else (
                "text" if time_facts.usable(text_fact) else ""
            ),
            # 原话到底支持到什么精度：上层据此决定模型能不能升到分钟。
            "event_time_support": _support_json(text_time),
            "owner_id": owner["owner_id"],
            "session_id": owner["session_id"],
            "source_identity": source_identity,
        }
        public_sources.append(
            {
                "ref": ref,
                "kind": "user",
                "turn": index,
                "message_id": message_id,
                "occurred_at": occurred,
                "event_time": sources[ref]["event_time"],
            }
        )

    if isinstance(observed_events, (list, tuple)):
        for event in observed_events:
            if not isinstance(event, dict):
                errors.append({"code": "invalid_event"})
                continue
            event_id = str(event.get("event_id") or "")
            kind = event.get("kind")
            status = event.get("status")
            occurred = _time(event.get("occurred_at"))
            description = _text(
                event.get("description") or event.get("result_summary")
            ).strip()
            raw_content = event.get("content")
            if raw_content is None:
                errors.append({"event_id": event_id or None, "code": "event_content_unverified"})
                continue
            if not isinstance(raw_content, str):
                raw_content = json.dumps(
                    raw_content, ensure_ascii=False, sort_keys=True, default=str
                )
            if len(raw_content) > 20000:
                errors.append({"event_id": event_id or None, "code": "event_content_too_large"})
                continue
            computed_hash = hashlib.sha256(raw_content.encode("utf-8")).hexdigest()
            supplied_hash = str(event.get("content_sha256") or "").casefold()
            if (
                not event_id
                or kind not in EVENT_KINDS
                or status not in EVENT_STATUSES
                or not occurred
                or not description
                or len(description) > 160
                or not raw_content
                or (supplied_hash and supplied_hash != computed_hash)
                or str(event.get("owner_id") or "") != owner["owner_id"]
                or str(event.get("session_id") or "") != owner["session_id"]
            ):
                errors.append({"event_id": event_id or None, "code": "invalid_event_source"})
                continue
            ref = f"e:{event_id}"
            if ref in sources:
                errors.append({"event_id": event_id, "code": "duplicate_event_source"})
                continue
            source_identity = _digest(
                {
                    "contract": CONTRACT_VERSION,
                    "persona_id": owner["persona_id"],
                    "owner_id": owner["owner_id"],
                    "session_id": owner["session_id"],
                    "kind": "event",
                    "event_id": event_id,
                }
            )
            sources[ref] = {
                "ref": ref,
                "kind": "event",
                "event_id": event_id,
                "event_kind": kind,
                "status": status,
                "description": description,
                "content_sha256": computed_hash,
                "occurred_at": occurred,
                "event_time": _event_time_json(
                    event.get("event_time")
                    if event.get("event_time") not in (None, "")
                    else event.get("event_occurred_at"),
                    anchor_iso=occurred,
                    origin="source",
                )
                or None,
                "owner_id": owner["owner_id"],
                "session_id": owner["session_id"],
                "source_identity": source_identity,
            }
            public_sources.append(
                {
                    "ref": ref,
                    "kind": "event",
                    "event_id": event_id,
                    "event_kind": kind,
                    "status": status,
                    "description": description,
                    "occurred_at": occurred,
                    "event_time": sources[ref]["event_time"],
                    "content_sha256": computed_hash,
                }
            )

    if isinstance(provided_episodes, (list, tuple)):
        for episode in provided_episodes:
            public = _prior_public(episode) if isinstance(episode, dict) else None
            if (
                public is None
                or str(episode.get("owner_id") or "") != owner["owner_id"]
                or str(episode.get("session_id") or "") != owner["session_id"]
                or str(episode.get("persona_sha256") or "") != owner["persona_sha256"]
                or str(episode.get("persona_id") or "") != owner["persona_id"]
            ):
                errors.append({"prior_id": public and public.get("id"), "code": "prior_out_of_scope"})
                continue
            if public["id"] in prior_ids:
                errors.append({"prior_id": public["id"], "code": "duplicate_prior"})
                continue
            prior_ids.append(public["id"])
            public_prior.append(public)

    return {
        "contract_version": CONTRACT_VERSION,
        "identity": owner,
        "sources": sources,
        "public": {"sources": public_sources, "prior": public_prior, "prior_ids": prior_ids},
        "prior_ids": prior_ids,
        "errors": errors,
    }


def _valid_number(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        number = float(value)
    except (OverflowError, ValueError, TypeError):
        return False
    return math.isfinite(number) and 0.0 <= number <= 1.0


def _validate_item(
    item: Any, prepared: dict, seen: set[tuple]
) -> tuple[dict | None, str | None]:
    if not isinstance(item, dict):
        return None, "invalid_item"
    emotion = item.get("emotion")
    intensity = item.get("intensity")
    context = item.get("context")
    transition = item.get("transition")
    appraisal = _text(item.get("appraisal"))
    target = _text(item.get("target"))
    confidence = item.get("confidence")
    refs = item.get("source_refs")
    prior = item.get("prior_id")
    if not isinstance(emotion, str) or emotion not in EMOTIONS:
        return None, "invalid_enum"
    if not isinstance(intensity, str) or intensity not in INTENSITIES:
        return None, "invalid_enum"
    if not isinstance(context, str) or context not in CONTEXTS:
        return None, "invalid_enum"
    if not isinstance(transition, str) or transition not in TRANSITIONS:
        return None, "invalid_transition"
    if not appraisal.strip() or len(appraisal) > 120:
        return None, "invalid_appraisal"
    if not target.strip() or len(target) > 60:
        return None, "invalid_target"
    if not _valid_number(confidence):
        return None, "invalid_confidence"
    if not isinstance(refs, list) or not 1 <= len(refs) <= MAX_REFS:
        return None, "invalid_source_refs"
    if any(not isinstance(ref, str) or not ref for ref in refs) or len(set(refs)) != len(refs):
        return None, "invalid_source_refs"
    sources = []
    for ref in refs:
        source = prepared.get("sources", {}).get(ref)
        if not isinstance(source, dict):
            return None, "unknown_source_ref"
        sources.append(source)
    if prior is not None and not isinstance(prior, str):
        return None, "prior_out_of_scope"
    if prior is not None and prior not in prepared.get("prior_ids", []):
        return None, "prior_out_of_scope"
    if transition == "arise" and prior is not None:
        return None, "arise_prior_not_allowed"
    if transition in {"ease", "resolve", "reappraise"} and prior is None:
        return None, "transition_prior_required"
    wish = item.get("wish")
    if wish is not None:
        if not isinstance(wish, dict):
            return None, "invalid_wish"
        if "reason_episode_id" in wish or "id" in wish:
            return None, "wish_id_not_allowed"
        if wish.get("kind") not in WISH_KINDS or not _text(wish.get("target")).strip():
            return None, "invalid_wish"
        wish_target = _text(wish.get("target")).strip()
        if len(wish_target) > 60:
            return None, "invalid_wish"
        wish = {"kind": wish["kind"], "target": wish_target}
    ordered = sorted(
        sources, key=lambda source: source["source_identity"]
    )
    source_identities = tuple(source["source_identity"] for source in ordered)
    signature = (emotion, source_identities)
    if signature in seen:
        return None, "duplicate_item"
    seen.add(signature)

    # 模型可以提议"事情什么时候发生"，但只能提议它自己引用的那条来源、
    # 而且必须和那条来源**原话里的时间表达**对得上。来源 ID 有效只证明消息存在，
    # 不证明这条消息说过 20:15；原话没有钟点就不许升成分钟精度。
    model_event_time = {}
    model_event_ref = ""
    model_event_note = ""
    raw_model_time = item.get("event_time")
    if raw_model_time not in (None, ""):
        model_event_ref = str(item.get("event_source_ref") or "")
        if not model_event_ref and len(refs) == 1:
            model_event_ref = refs[0]
        anchor_source = (
            prepared.get("sources", {}).get(model_event_ref) if model_event_ref else None
        )
        if not isinstance(anchor_source, dict):
            # 指到没引用的来源：不接受这个时间，也不影响感受本身。
            model_event_ref = ""
            model_event_note = "event_source_ref_unknown"
        else:
            verified, model_event_note = _verify_model_time(
                raw_model_time, anchor_source
            )
            if verified:
                model_event_time = verified
            else:
                model_event_note = model_event_note or "model_time_unverified"

    resolved_event_times = []
    resolved_event_from = []
    for source in ordered:
        own = _event_time_of(source)
        own_from = str(source.get("event_time_from") or "")
        # 调用方（平台侧）给的时间优先；原话读出来的那份可以被"核过账"的
        # 模型提议替换（模型提议必须与同一段原话相符，见 _verify_model_time）。
        if model_event_time and source["ref"] == model_event_ref:
            if not own or own_from == "text":
                own = dict(model_event_time)
                own_from = "model"
        resolved_event_times.append(own or None)
        resolved_event_from.append(own_from if own else "")

    source_key = _digest(
        {
            "contract": CONTRACT_VERSION,
            "source_identities": list(source_identities),
        }
    )
    source_version = _digest(
        {
            "source_identities": list(source_identities),
            "versions": [
                {
                    "content_sha256": source["content_sha256"],
                    "occurred_at": source["occurred_at"],
                    "status": source.get("status"),
                    # 事情时间变了就算来源版本变了，否则旧的"感受"会按新时间继续生效。
                    "event_time": resolved_event_times[pos],
                }
                for pos, source in enumerate(ordered)
            ],
        }
    )
    proposal_key = _digest(
        {
            "contract": CONTRACT_VERSION,
            "source_key": source_key,
            "emotion": emotion,
            "target": target.strip(),
        }
    )
    return {
        "emotion": emotion,
        "intensity": intensity,
        "confidence": float(confidence),
        "appraisal": appraisal.strip(),
        "target": target.strip(),
        "context": context,
        "transition": transition,
        "prior_id": prior,
        "wish": wish,
        "source_key": source_key,
        "source_identity": source_key,
        "source_version": source_version,
        "proposal_key": proposal_key,
        "source_refs": [source["ref"] for source in ordered],
        "sources": [
            {
                "ref": source["ref"],
                "kind": source["kind"],
                "message_id": source.get("message_id"),
                "event_id": source.get("event_id"),
                "event_kind": source.get("event_kind"),
                "status": source.get("status"),
                "description": source.get("description"),
                "content_sha256": source["content_sha256"],
                "occurred_at": source["occurred_at"],
                # 每个来源只带自己那件事的时间，不把第一条的时间套给全部事件。
                "event_time": resolved_event_times[pos],
                "event_time_from": resolved_event_from[pos],
                "event_time_support": source.get("event_time_support") or {},
                "owner_id": source["owner_id"],
                "session_id": source["session_id"],
                "source_identity": source["source_identity"],
            }
            for pos, source in enumerate(ordered)
        ],
        "identity": prepared.get("identity"),
        "tentative": True,
        "semantic_verified": False,
    }, None


def bind_affect_update(update: Any, prepared_context: dict) -> dict:
    """Bind one model proposal to real, server-prepared sources.

    Args:
        update: Raw ``affect_update`` object from the model.
        prepared_context: Result of :func:`prepare_affect_context`.

    Returns:
        ``{decision, items, errors, contract_version}``. Bad items are skipped;
        no database or model state is written.
    """
    errors: list[dict] = []
    prepared = prepared_context if isinstance(prepared_context, dict) else {}
    if not prepared.get("sources") and not prepared.get("prior_ids"):
        return {
            "decision": "no_change",
            "items": [],
            "errors": [{"code": "prepared_context_missing"}],
            "contract_version": CONTRACT_VERSION,
        }
    if not isinstance(update, dict):
        return {
            "decision": "no_change",
            "items": [],
            "errors": [{"code": "invalid_update"}],
            "contract_version": CONTRACT_VERSION,
        }
    decision = update.get("decision")
    if not isinstance(decision, str) or decision not in {"observe", "no_change"}:
        return {
            "decision": "no_change",
            "items": [],
            "errors": [{"code": "invalid_decision"}],
            "contract_version": CONTRACT_VERSION,
        }
    items_raw = update.get("items")
    if decision == "no_change":
        if items_raw not in (None, []):
            errors.append({"code": "no_change_with_items"})
        return {
            "decision": "no_change",
            "items": [],
            "errors": errors,
            "contract_version": CONTRACT_VERSION,
        }
    if not isinstance(items_raw, list) or len(items_raw) > MAX_ITEMS:
        return {
            "decision": "observe",
            "items": [],
            "errors": [{"code": "invalid_items"}],
            "contract_version": CONTRACT_VERSION,
        }
    seen: set[tuple] = set()
    items = []
    for index, item in enumerate(items_raw):
        try:
            bound, code = _validate_item(item, prepared, seen)
        except Exception:
            bound, code = None, "item_exception"
        if code:
            errors.append({"index": index, "code": code})
            continue
        items.append(bound)
    return {
        "decision": "observe" if items else "no_change",
        "items": items,
        "errors": errors,
        "contract_version": CONTRACT_VERSION,
    }
