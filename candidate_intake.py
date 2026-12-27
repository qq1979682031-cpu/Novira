"""统一自动收录：证据/契约/状态决定入口，类别只是展示分类。零模型调用。"""

import copy
try:
    from .identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import owner_id as _owner_id
import json
import math
from datetime import datetime

from .alias_index import enrich_tags
from .write_runtime import record
from .memory_safety import protect, tighten


def verify_external(store, card, item):
    """外部来源的服务端校验。

    item 是抓取时拿到的原始条目。返回 (ok, issues, detail)。
    ok 只表示「必填身份齐全、且逐项与原始来源一致」，不代表内容为真。
    """
    issues = []
    detail = {
        "quote_verified": False,
        "identity_verified": False,
        "scope_verified": False,
        "matches_checked": 0,
        "identity_checks": 0,      # 实际做过的身份核对次数
    }
    ev = card.get("eval") or {}
    check = ev.get("evidence_check") or {}

    def _s(v):
        return str(v or "").strip()

    def _author(d):
        return _s(d.get("uin") or d.get("author") or d.get("author_uin") or d.get("qq"))

    def _fid(d):
        return _s(
            d.get("tid") or d.get("fid") or d.get("feedid") or d.get("feed_id")
            or d.get("unikey") or d.get("cellId")
        )

    def _alt(d):
        """服务端给定的替代来源标识（无 fid 时用）。"""
        return _s(d.get("source_id") or d.get("alt_source_id"))

    def _body(d):
        return _s(
            d.get("content") or d.get("text") or d.get("summary")
            or d.get("con") or d.get("body")
        )

    def _time(d):
        return _s(
            d.get("create_time") or d.get("createtime") or d.get("created_at")
            or d.get("abstime") or d.get("timestamp") or d.get("time")
        )

    def _account(d):
        return _s(d.get("account") or d.get("login_uin") or d.get("self_id"))

    if not isinstance(item, dict) or not item:
        return False, ["no_source_item"], detail

    # ── 候选侧必填 ──
    quote = _s(check.get("quote") or ev.get("evidence"))
    if not quote:
        issues.append("quote_missing")
    claim_owner = _s(check.get("claim_owner"))
    if not claim_owner:
        issues.append("claim_owner_missing")
    matches = check.get("matches")
    if not isinstance(matches, list) or not matches:
        issues.append("matches_missing")
        matches = []
    role = _s(check.get("declared_role"))
    if not role:
        issues.append("role_missing")
    elif role != "third_party":
        issues.append("role_not_third_party")

    # ── 服务端来源必填（存在性先查，再比对）──
    src_account = _account(item)
    src_author = _author(item)
    src_fid = _fid(item)
    src_alt = _alt(item)
    src_body = _body(item)
    src_time = _time(item)

    if not src_account:
        issues.append("source_account_missing")
    if not src_author:
        issues.append("source_author_missing")
    # 无 fid 时认替代来源标识，两者都缺才算缺
    if not src_fid and not src_alt:
        issues.append("source_fid_missing")
    if not src_body:
        issues.append("source_body_missing")

    if src_author and claim_owner and claim_owner != src_author:
        issues.append("author_mismatch")

    if quote and src_body:
        if quote not in src_body:
            issues.append("quote_not_in_source")
        else:
            detail["quote_verified"] = True

    # ── 多来源：无法逐项核实就拒绝 ──
    if len(matches) > 1:
        issues.append("multi_match_unsupported")

    src_sid = src_fid or src_alt

    for idx, m in enumerate(matches):
        if not isinstance(m, dict):
            issues.append(f"match_{idx}_invalid")
            continue
        detail["matches_checked"] += 1

        m_platform = _s(m.get("platform"))
        m_account = _s(m.get("session_id"))
        m_author = _s(m.get("sender_id"))
        m_sid = _s(m.get("user_msg_id") or m.get("source_id"))
        m_time = _s(m.get("occurred_at"))

        # 存在性：每个身份项都必须有，不能只补时间就绕过
        if not m_platform:
            issues.append(f"match_{idx}_platform_missing")
        if not m_account:
            issues.append(f"match_{idx}_account_missing")
        if not m_author:
            issues.append(f"match_{idx}_author_missing")
        if not m_sid:
            issues.append(f"match_{idx}_source_id_missing")

        # 比对
        checked = 0
        if m_platform:
            checked += 1
            if m_platform != "qzone":
                issues.append(f"match_{idx}_platform_mismatch")
        if m_account and src_account:
            checked += 1
            if m_account != src_account:
                issues.append(f"match_{idx}_account_mismatch")
        if m_author and src_author:
            checked += 1
            if m_author != src_author:
                issues.append(f"match_{idx}_author_mismatch")
        if m_sid and src_sid:
            checked += 1
            if m_sid != src_sid:
                issues.append(f"match_{idx}_source_id_mismatch")
        detail["identity_checks"] += checked

        if src_time and m_time:
            if m_time != src_time:
                issues.append(f"match_{idx}_time_mismatch")
        elif src_time and not m_time:
            issues.append(f"match_{idx}_time_unknown")

    # identity_verified 必须由实际核对推导：每个 match 的四项都核过
    need = 4 * len(matches)
    detail["identity_verified"] = (
        bool(matches)
        and detail["identity_checks"] >= need
        and not any(
            x.endswith(("_missing", "_mismatch")) for x in issues
        )
    )
    detail["scope_verified"] = detail["identity_verified"] and not issues

    return (len(issues) == 0), issues, detail


def _external_ok(card, external: bool) -> bool:
    """外部引用资格：来源身份与引文都核实过，才允许成为可用引用。"""
    if not external:
        return False
    if not card.get("_external_qualified"):
        return False
    check = (card.get("eval") or {}).get("evidence_check") or {}
    if not check.get("quote_match"):
        return False
    if not check.get("identity_verified"):
        return False
    if check.get("issues"):
        return False
    # 只能是第三人引文，不能冒充本人
    if str(check.get("declared_role") or "") != "third_party":
        return False
    return True


def prepare_card(store, card, turns):
    card = copy.deepcopy(card)
    ev = card.get("eval") or {}
    # 不信任保存输出里的 quote_match；始终对原对话重新逐字校验。
    # 外部来源（空间动态等）不是你的对话：
    # 不能拿私聊的逐字校验去覆盖它，否则完整作者/fid/原时间/全文都会丢。
    external = bool(turns) and all(
        str(t.get("session_kind") or "") == "qzone_feed" for t in turns
    )
    if not external:
        try:
            from .extractor import verify_evidence
        except ImportError:
            from extractor import verify_evidence
        verify_evidence([card], turns)
    else:
        # 外部来源不能因为跳过私聊校验就不校验：
        # 用抓取时的原始条目重新核对，候选自带的 quote_match 一律不认。
        _item = card.get("_source_item")
        ok_ext, issues, _detail = verify_external(store, card, _item)
        card["eval"]["evidence_check"] = dict(
            card["eval"].get("evidence_check") or {}
        )
        # quote_match 只表示原文逐字成立，不代表身份或语义已确认
        card["eval"]["evidence_check"]["quote_match"] = bool(
            _detail.get("quote_verified")
        )
        card["eval"]["evidence_check"]["identity_verified"] = bool(
            _detail.get("identity_verified")
        )
        card["eval"]["evidence_check"]["scope_verified"] = bool(
            _detail.get("scope_verified")
        )
        card["eval"]["evidence_check"]["issues"] = issues
        card["_external_qualified"] = bool(
            ok_ext and _detail.get("identity_verified")
        )
        if not ok_ext:
            card["eval"]["state"] = "review"
            card["eval"]["reason"] = (
                str(card["eval"].get("reason") or "")
                + "；外部来源未通过核对："
                + ",".join(issues)
            )[:500]
    ev = card["eval"]
    if card.get("decision") == "defer":
        ev["state"] = "review"
    ev["always_inject"] = False  # 自动抽取不得自行扩充每轮常驻。
    trusted = bool(turns) and all(
        t.get("session_kind") == "private"
        and str(t.get("session_id")) == _owner_id()
        and str(t.get("user_sender_id")) == _owner_id()
        and t.get("user_msg_id")
        for t in turns
    )
    if not external:
        protect(card, turns)
    if not trusted and _external_ok(card, external):
        # 外部引用资格：来源核实通过，作为有范围的第三人引用
        ev["state"] = "active"
        ev["declared_role"] = "third_party"
        ev["scope"] = "third_party_quote"
        ev["reason"] = (
            str(ev.get("reason") or "")
            + "；第三方引文，仅表示该作者发表过这些内容"
        )[:500]
    elif not trusted:
        ev["state"] = "review"
        if external:
            # 第三人发表的内容：只支持「该作者说过这些」，
            # 不冒充你或她的亲历、偏好、人格
            ev["declared_role"] = "third_party"
            ev["reason"] = (
                str(ev.get("reason") or "") + "；外部来源，第三方引文不做本人事实"
            )[:500]
        else:
            ev["reason"] = (
                str(ev.get("reason") or "") + "；原消息身份或会话凭证不完整"
            )[:500]
    try:
        confidence = float(ev.get("confidence", 0))
    except (ValueError, TypeError):
        confidence = 0
    # 外部来源经过身份核实后，不按私聊的置信要求卡（它本来就不是本人陈述）
    _floor = 0.4 if _external_ok(card, external) else (0.5 if external else 0.8)
    if not math.isfinite(confidence) or confidence < _floor:
        ev["state"] = "review"
        ev["reason"] = (str(ev.get("reason") or "") + "；置信不足，保留待核")[:500]
    checked = store.validate_eval(ev)
    if checked and checked.get("relation_id"):
        mid = checked["relation_id"]
        if mid not in checked.get("candidate_ids", []) or not store.injectable(mid):
            ev["state"] = "review"
            ev["reason"] = (str(ev.get("reason") or "") + "；关系引用不在有效候选集中")[
                :500
            ]
    checked = store.validate_eval(ev)
    if checked and checked["state"] == "active" and checked.get("valid_until"):
        try:
            expiry = datetime.fromisoformat(checked["valid_until"])
            now = datetime.now(expiry.tzinfo) if expiry.tzinfo else datetime.now()
            if expiry <= now:
                ev["state"] = "archived"
                ev["reason"] = (
                    str(ev.get("reason") or "") + "；明确期限已过，仅保留历史"
                )[:500]
        except ValueError:
            ev["state"] = "review"
    card.pop("_revision_context", None)
    try:
        from .fact_revision import prepare_revision
    except ImportError:
        from fact_revision import prepare_revision
    context = prepare_revision(store, card, turns)
    if context:
        card["_revision_context"] = context
    return card


def ingest_card(store, card, turns, payload, pending_source=None, pre_commit=None):
    if not store.eval_enabled:
        raise ValueError("automatic_intake_requires_eval_enabled")
    from .memory_scene import route_card

    scoped = route_card(store, card, turns)
    if scoped is not None:
        return scoped
    card = prepare_card(store, card, turns)
    card["tags"] = enrich_tags(card.get("tags"), card.get("text"))
    if not str(card.get("text") or "").strip():
        raise ValueError("empty_memory")
    ev = card["eval"]
    checked = store.validate_eval(ev)
    # 只复用完全相同、当前可注入的非事件文本；不丢补充细节、不跨事件合并。
    reuse = None
    if (
        pending_source is None
        and checked
        and checked["state"] == "active"
        and not ev.get("fact_revision")
        and ev.get("retention") != "short"
    ):
        con = store._conn()
        try:
            rows = con.execute(
                "SELECT m.id,c.details FROM memories m LEFT JOIN memory_evidence_check c ON c.memory_id=m.id WHERE m.text=? AND m.status='active' ORDER BY m.id",
                (card["text"],),
            ).fetchall()
            for row in rows:
                if not store.injectable(row["id"]):
                    continue
                if card.get("category") in ("事件", "里程碑"):
                    prior = json.loads(row["details"] or "{}")
                    current = ev.get("evidence_check") or {}

                    def sources(check):
                        return {
                            (
                                str(m.get("session_id")),
                                str(m.get("user_msg_id")),
                                m.get("role"),
                            )
                            for m in check.get("matches", [])
                            if m.get("session_id") and m.get("user_msg_id")
                        }

                    if (
                        not sources(current)
                        or sources(current) != sources(prior)
                        or current.get("quote") != prior.get("quote")
                    ):
                        continue
                reuse = row["id"]
                break
        finally:
            con.close()
    if pending_source is None and reuse is None and not ev.get("fact_revision"):
        reuse = store.review_duplicate_of(card)
    if reuse is not None:
        store.record_review_repeat(reuse, ev.get("evidence_check"))
        # 同一文字的新证据仍完整留痕，不能只留下旧 quote。
        con = store._conn()
        try:
            from datetime import datetime

            tighten(con, reuse, ev.get("visibility"))
            con.execute(
                "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                (
                    reuse,
                    "intake_reused",
                    datetime.now().astimezone().isoformat(),
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
            con.commit()
        finally:
            con.close()
        return {
            "memory_id": reuse,
            "state": (store.eval_of(reuse) or {}).get("state"),
            "reused": True,
            "card": card,
        }
    snapshot = copy.deepcopy(payload)
    snapshot["eval"] = ev
    snapshot["evidence_check"] = ev.get("evidence_check")
    try:
        mid = record(store, card["text"],
            category=card.get("category") or "其他",
            tags=card.get("tags"),
            importance=float(card.get("importance") or 0.6),
            source="auto",
            protected=0,
            eval_result=ev,
            intake_payload=snapshot,
            pending_source=pending_source,
            revision_context=card.get("_revision_context"),
            pre_commit=pre_commit,
        )
    except ValueError as exc:
        if not str(exc).startswith("revision_"):
            raise
        ev.update(
            state="review",
            always_inject=False,
            reason="改口提交时旧事实或证据发生变化：" + str(exc),
        )
        snapshot["eval"] = ev
        mid = record(store, card["text"],
            category=card.get("category") or "其他",
            tags=card.get("tags"),
            importance=float(card.get("importance") or 0.6),
            source="auto",
            protected=0,
            eval_result=ev,
            intake_payload=snapshot,
            pending_source=pending_source,
        )
    return {
        "memory_id": mid,
        "state": (store.eval_of(mid) or {}).get("state"),
        "reused": False,
        "card": card,
    }
