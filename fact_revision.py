"""Bound explicit current-state revisions to actual sources and offered snapshots."""

import re
try:
    from .identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import owner_id as _owner_id
from datetime import datetime, time, timedelta, timezone


_LIMITED = re.compile(
    r"[?？「」“”]|如果|假如|等到|除非|开玩笑|打比方|朋友说|他说|她说|只有|仅限|但是|不过|暂时|临时|这次|今天|今晚|明天|这周|周末|上班|工作日|睡觉|晚上|白天|群里|开会|时候|每天|以后再|还没|不能|不可以"
)
_ALLOW = re.compile(r"可以(?:偶尔|随时|主动|再|来|直接){0,3}(?:找|联系|打扰)(?:我|他|她)")
_STOP = re.compile(r"(?:别|不要|不再|禁止|停止|不许)(?:再|主动|来){0,3}(?:找|联系|打扰)")
_FAVORITE = re.compile(r"最(?:爱|喜欢)")
_DRINK = re.compile(r"咖啡|拿铁|茶|果汁|汽水|饮料|牛奶|可乐|豆浆|啤酒|柠檬水|奶昔")


def _recommendation_change(original, previous, current, offered):
    """A present request explicitly names and declines the previous suggestion."""
    if any(_LIMITED.search(s) or re.search(r"下[次周月年]|过几天|从.+起|等我|将来|到时|之后|以后再|过后", s)
           for s in (original, current)):
        return ""
    # Require both directions from actual owner messages, not just a model summary.
    prior = [str(m.get("quote") or "") for m in offered.get("evidence_check", {}).get("matches", [])
             if m.get("role") == "user"]
    change = re.fullmatch(
        r"(?:以后)?(?:有好的|有好看的|有好听的)?([^，。！？、,]{2,16}?)(?:可以|就)?推荐给我[，,]"
        r"([^，。！？、,]{2,16}?)(?:就)?(?:不用|不要|别再)(?:推荐)?了[。！!]?", original.strip()
    )
    if not change:
        return ""
    new, old = change.groups()
    if (new == old or new not in current or old not in current or old not in previous
            or not any(re.search(re.escape(old) + r"(?:可以|就)?推荐给我", q) for q in prior)
            or not re.search(re.escape(old) + r".{0,3}(?:不用|不要|不再|别再)", current)):
        return ""
    return old


def _specific_change(domain, original, previous, current):
    """Only bridge synonyms for an explicit, unqualified change of one slot."""
    if any(_LIMITED.search(x) for x in (original, previous, current)):
        return ""
    if domain == "interaction_boundary":
        # The summary may restate the former restriction before the new permission.
        if re.search(r"之前|此前|原先|以前", current):
            current = re.sub(r"^.*?(?:现在|如今|[，；])", "", current, count=1)
        if (_STOP.search(previous) and not _ALLOW.search(previous)
                and re.search(r"勿扰(?:模式)?(?:已经|已)?(?:关了|关掉了|关闭|解除)|取消(?:了)?勿扰|解除(?:了)?勿扰", original)
                and _ALLOW.search(original) and _ALLOW.search(original).group().endswith("我")
                and _ALLOW.search(current)
                and not _STOP.search(original) and not _STOP.search(current)):
            return "主动联系"
    if domain == "preference" and all(
        _FAVORITE.search(x) and _DRINK.search(x) and not re.search(r"推荐|也最|还是|仍然|除了|之一|不喝酒", x)
        for x in (previous, original, current)
    ) and re.search(r"现在|如今|改了|改成|之前说错|不再", original):
        return "最爱饮品"
    return ""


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
        previous = offered["memory"]["text"]
        bridge = _specific_change(revision.get("domain"), source["user"], previous, card["text"])
        change = ""
        if revision.get("domain") in ("interaction_boundary", "preference") and "推荐" in quote:
            change = _recommendation_change(source["user"], previous, card["text"], offered)
            if change and change in quote:
                bridge = change
            else:
                change = ""
        # A declined recommendation can be clear even when the entire old
        # agreement cannot be replaced. Preserve both rows for review, and
        # do not suggest the contested item as current in ordinary replies.
        if (revision.get("kind") == "replace_current" and revision.get("scope_relation") == "same"
                and revision.get("domain") in ("preference", "interaction_boundary")
                and revision.get("coverage") == "whole"
                and "推荐" in previous and "推荐" in card["text"]
                and re.search(r"推荐给我|给我推荐", quote)
                and re.search(r"不用了|不用推荐|别再推荐|不再推荐|不要推荐", quote)
                and not _LIMITED.search(source["user"])
                and not re.search(r"下[次周月年]|过几天|从.+起|等我|将来|到时|之后|过后", source["user"])
                and stamp >= datetime.fromisoformat(offered["memory"]["created_at"]).astimezone()):
            check["contested_recommendation"] = offered["fingerprint"]
        if anchor not in quote or anchor not in previous:
            if not bridge or revision.get("kind") != "replace_current":
                raise ValueError("revision_topic_not_grounded")
            anchor = bridge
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
            or (revision.get("effective") != "current" and not (
                change and revision.get("effective") == "future"
            ))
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
        if revision["domain"] == "interaction_boundary" and _STOP.search(previous) and _ALLOW.search(card["text"]):
            if not bridge and (_LIMITED.search(source["user"]) or _LIMITED.search(previous)
                               or not _ALLOW.search(source["user"]) or _STOP.search(source["user"])
                               or not _ALLOW.search(source["user"]).group().endswith("我")):
                raise ValueError("contact_scope_uncertain")
        if revision["domain"] == "preference" and re.search(
            r"临时|仅今天|只在|只限|这次|还是最爱|[?？]|如果|假如|开玩笑", source["user"]
        ):
            raise ValueError("temporary_preference_not_global")
        if not bridge and not any(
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
