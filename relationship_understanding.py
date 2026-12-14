"""Bind tentative relationship meaning to Dad's actual perspective, not a score."""

from __future__ import annotations

try:
    from .identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import owner_id as _owner_id

import math


def bind_relationship(update, sources):
    """Validate a relationship interpretation without confirming its meaning.

    Args:
        update: Dedicated source-bound learning update or saved note payload.
        sources: Server-bound original user messages from this private session.

    Returns:
        Bounded context explicitly identified as Dad's report and a tentative view.

    Raises:
        ValueError: Missing scope, unsupported attribution, or unmatched quote.
    """
    if (
        update.get("learning_kind") != "relationship"
        or update.get("learning_origin") != "dedicated_source_bound"
    ):
        raise ValueError("relationship_requires_dedicated_learning")
    confidence = update.get("confidence")
    if (
        isinstance(confidence, bool)
        or not isinstance(confidence, (int, float))
        or not math.isfinite(confidence)
        or not 0 <= confidence <= 1
    ):
        raise ValueError("relationship_confidence_invalid")
    raw = update.get("relationship_context")
    if not isinstance(raw, dict):
        raise TypeError("relationship_context_required")
    aspect = raw.get("aspect")
    if aspect not in ("trust", "companionship", "boundary", "repair", "communication"):
        raise ValueError("relationship_aspect_invalid")
    horizon = raw.get("horizon")
    if horizon not in ("moment", "ongoing", "uncertain"):
        raise ValueError("relationship_horizon_required")
    meaning = raw.get("meaning")
    if meaning not in ("support", "tension", "repair", "boundary", "uncertain"):
        raise ValueError("relationship_meaning_invalid")
    quote = raw.get("reported_quote")
    if not isinstance(quote, str) or not 4 <= len(quote.strip()) <= 100:
        raise ValueError("relationship_report_quote_required")
    try:
        from .identity_who import persona_name, persona_id
    except ImportError:
        from identity_who import persona_name, persona_id
    names = ("你", persona_name(), persona_id())
    if not any(name and name in quote for name in names):
        raise ValueError("relationship_pair_not_in_report")
    if any(word in quote for word in ("他说", "她说", "听说", "据说", "转述")):
        raise ValueError("relationship_reported_speech_uncertain")
    matches = [
        s
        for s in sources
        if s.get("speaker") == "user"
        and str(s.get("session_id")) == _owner_id()
        and s.get("message_id")
        and (s.get("occurred_at") or s.get("captured_at"))
        and quote in str(s.get("quote") or "")
    ]
    if not matches:
        raise ValueError("relationship_report_not_in_user_source")
    if horizon == "ongoing" and not any(
        word in quote
        for word in (
            "以后",
            "今后",
            "一直",
            "长期",
            "平时",
            "每次",
            "通常",
            "不再",
            "从今",
        )
    ):
        raise ValueError("relationship_ongoing_scope_not_reported")
    if str(update.get("understanding") or "").strip() == quote.strip():
        raise ValueError("relationship_interpretation_is_only_quote")
    return {
        "aspect": aspect,
        "meaning": meaning,
        "horizon": horizon,
        "reported_quote": quote,
        "reporter": _owner_id(),
        "participants": [_owner_id(), persona_id()],
        "source_message_ids": list(
            dict.fromkeys(str(s["message_id"]) for s in matches)
        ),
        "interpretation_status": "tentative",
        "semantic_verified": False,
        "not_a_relationship_score": True,
    }
