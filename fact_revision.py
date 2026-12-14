"""Bound explicit current-state revisions to actual sources and offered snapshots."""

import re
try:
    from .identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import owner_id as _owner_id
from datetime import datetime, time, timedelta, timezone


def prepare_revision(store, card, turns):
    """Validate a model's revision interpretation without guessing missing scope.

    Args:
        store: Canonical memory store.
        card: Source-verified extraction candidate, updated in place.
        turns: Actual user/assistant turns supplied to extraction.

    Returns:
        Transaction context for a whole current-state replacement, or None for a
        scoped supplement or a conservatively isolated candidate.
    """
    ev = card["eval"]
    revision = ev.get("fact_revision")
    if ev.get("relation_type") != "revision":
        return None
    try:
        if not isinstance(revision, dict):
            raise TypeError("revision_contract_missing")
        if (
            ev.get("state") != "active"
            or ev.get("source_type") != "explicit"
            or float(ev.get("confidence", 0)) < 0.8
        ):
            raise ValueError("revision_not_approved")
        check = ev.get("evidence_check") or {}
        if (
            check.get("binding") != "server_original_message_v1"
            or not check.get("quote_match")
            or check.get("issues")
            or check.get("claim_owner") != "user"
        ):
            raise ValueError("revision_user_evidence_required")
        ref = revision.get("turn")
        if (
            type(ref) is not int
            or not 0 <= ref < len(turns)
            or not any(
                m.get("turn") == ref and m.get("role") == "user"
                for m in check.get("matches", [])
            )
        ):
            raise ValueError("revision_turn_not_bound")
        source = turns[ref]
        if (
            source.get("session_kind") != "private"
            or str(source.get("session_id")) != _owner_id()
            or str(source.get("user_sender_id")) != _owner_id()
            or not source.get("user_msg_id")
        ):
            raise ValueError("revision_wrong_source")
        stamp = datetime.fromisoformat(
            source.get("occurred_at") or source["captured_at"]
        )
        if stamp.tzinfo is None or stamp > datetime.now(timezone.utc) + timedelta(
            minutes=5
        ):
            raise ValueError("revision_source_time_unknown")
        quote = revision.get("change_quote")
        if (
            not isinstance(quote, str)
            or not quote.strip()
            or quote not in source["user"]
        ):
            raise ValueError("revision_quote_mismatch")
        anchor = revision.get("topic_anchor")
        if (
            not isinstance(anchor, str)
            or not 1 <= len(anchor) <= 24
            or anchor
            in (
                "我",
                "你",
                "他",
                "她",
                "不",
                "好",
                "的",
                "你",
                "现在",
                "以前",
                "今天",
                "这个",
                "那个",
                "喜欢",
                "不喜欢",
            )
        ):
            raise ValueError("revision_topic_too_broad")
        old_id = ev.get("relation_id")
        snapshots = card.get("_provided_snapshots") or {}
        offered = snapshots.get(str(old_id)) or snapshots.get(old_id)
        if not offered or old_id not in (ev.get("candidate_ids") or []):
            raise ValueError("revision_target_not_provided")
        if anchor not in quote or anchor not in offered["memory"]["text"]:
            raise ValueError("revision_topic_not_grounded")
        kind = revision.get("kind")
        if kind not in ("replace_current", "exception", "temporary", "uncertain"):
            raise ValueError("revision_kind_unknown")
        if kind in ("exception", "temporary"):
            if revision.get("effective") != "current":
                raise ValueError("scoped_revision_not_current")
            condition = revision.get("condition_quote")
            if (
                not isinstance(condition, str)
                or not condition.strip()
                or condition not in source["user"]
                or condition not in card["text"]
            ):
                raise ValueError("revision_condition_not_preserved")
            if (
                ev.get("retention") == "core"
                or revision.get("scope_relation") != "narrower"
            ):
                raise ValueError("scoped_revision_not_global")
            ev["relation_type"] = "supplement"
            ev["always_inject"] = False
            ev["relation_detail"] = (
                "有范围补充，不覆盖原来的总体认识："
                + str(revision.get("scope") or "")[:150]
            )
            if kind == "temporary":
                if ev.get("retention") not in ("fast", "short"):
                    raise ValueError("temporary_revision_requires_bounded_retention")
                if condition == "今天":
                    ev.update(
                        retention="short",
                        window_days=None,
                        valid_until=datetime.combine(
                            stamp.date(), time(23, 59, 59), stamp.tzinfo
                        ).isoformat(),
                    )
            if not re.search(r"\d{4}-\d{2}-\d{2}", card["text"]):
                card["text"] = f"原话日期{stamp.date().isoformat()}：" + card["text"]
            return None
        if (
            kind != "replace_current"
            or revision.get("effective") != "current"
            or revision.get("scope_relation") != "same"
            or revision.get("coverage") != "whole"
        ):
            raise ValueError("revision_not_same_current_whole_claim")
        if revision.get("domain") not in (
            "preference",
            "interaction_boundary",
            "current_status",
        ):
            raise ValueError("revision_domain_requires_separate_review")
        scope = revision.get("scope")
        if not isinstance(scope, str) or not 2 <= len(scope) <= 160:
            raise ValueError("revision_scope_required")
        if not any(
            word in quote
            for word in (
                "现在",
                "如今",
                "不再",
                "改成",
                "改口",
                "改了",
                "以后",
                "从今",
                "之前",
                "以前",
                "原来",
            )
        ):
            raise ValueError("explicit_change_missing")
        old = store.revision_snapshot(old_id)
        if not old or old["fingerprint"] != offered["fingerprint"]:
            raise ValueError("revision_target_changed")
        memory, old_ev = old["memory"], old["eval"]
        old_check = old.get("evidence_check") or {}
        if (
            memory["status"] != "active"
            or old_ev.get("state") != "active"
            or old_ev.get("always_inject")
            or not store.injectable(old_id)
        ):
            raise ValueError("revision_target_not_current_or_is_root")
        if memory["category"] in ("身份", "关系", "自我", "事件", "里程碑") or any(
            c in memory["text"] for c in ("；", ";", "\n", "、", "而且", "同时")
        ):
            raise ValueError("revision_target_not_atomic_owner_state")
        if (
            old_check.get("claim_owner") != "user"
            or not old_check.get("quote_match")
            or old_check.get("issues")
        ):
            raise ValueError("revision_old_owner_unverified")
        created = datetime.fromisoformat(memory["created_at"]).astimezone()
        if stamp < created:
            raise ValueError("revision_source_older_than_current_record")
        if (
            ev.get("valid_until")
            and datetime.fromisoformat(ev["valid_until"]).astimezone()
            <= datetime.now().astimezone()
        ):
            raise ValueError("revision_already_expired")
        return {
            "old_id": old_id,
            "expected": offered["fingerprint"],
            "kind": kind,
            "domain": revision["domain"],
            "scope": scope,
            "topic_anchor": anchor,
            "effective_at": stamp.isoformat(),
            "source": {
                "platform": "qq",
                "session_id": str(source["session_id"]),
                "sender_id": str(source["user_sender_id"]),
                "message_id": str(source["user_msg_id"]),
                "occurred_at": source.get("occurred_at"),
                "captured_at": source["captured_at"],
                "quote": quote,
            },
        }
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        ev["state"] = "review"
        ev["always_inject"] = False
        ev["reason"] = (
            str(ev.get("reason") or "") + "；明确改口尚不能覆盖：" + str(exc)
        )[:500]
        return None
