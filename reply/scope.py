# -*- coding: utf-8 -*-
"""来源范围：尽量从既有证据结构解析来源，解析不到就标未知。

数据现状（实测）：
- memory_evidence_check.details.matches 有 archive_id / role / message_time（382/450 有）
- source_artifacts.source_key 为空，relation_basis=source_anchor_undetermined
- source_events 有 platform/owner_id/session_id/session_kind，但关联不上
- msg_archive 表不存在

所以这里只用能确定的东西：
- 能从 details 里读到 platform / session_id / sender_id / owner_id 就用
- 读不到就返回 unknown，不自动放行，也不因为未知就一刀切删掉

判定规则：
- 来源 owner 明确不是当前用户 → 拒绝（陌生用户不能继承本人私聊事实）
- 来源是群聊、当前也是群聊 → 保持既有隔离
- 来源未知 → 交给上层按兼容策略处理，这里只报告
"""

import json
try:
    from ..identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import owner_id as _owner_id

_KEYS_PLATFORM = ("platform", "source_platform")
_KEYS_SESSION = ("session_id", "source_session", "session")
# owner 是会话所有者，不是发话人。sender_id 属于说话人，不能当归属。
_KEYS_OWNER = ("owner_id", "session_owner", "source_owner")
_KEYS_KIND = ("session_kind", "source_kind")


def _pick(d: dict, keys) -> str:
    for k in keys:
        v = d.get(k)
        if v not in (None, ""):
            return str(v)
    return ""


class SourceError(Exception):
    """读取来源时发生故障（区别于「确实没有来源信息」）。"""


def _collect(d: dict, out: dict) -> None:
    out["platform"] = out["platform"] or _pick(d, _KEYS_PLATFORM)
    out["session_id"] = out["session_id"] or _pick(d, _KEYS_SESSION)
    out["owner_id"] = out["owner_id"] or _pick(d, _KEYS_OWNER)
    out["session_kind"] = out["session_kind"] or _pick(d, _KEYS_KIND)


def source_of(store, memory_id, *, public_only=False) -> dict:
    """返回 {platform, session_id, owner_id, session_kind, known, error, anchors}

    - known=True 表示确实读到了来源信息
    - known=False 且 error 为空：确认没有来源信息（旧数据）
    - error 非空：读取故障，不能当成「没有来源」
    """
    out = {
        "platform": "",
        "session_id": "",
        "owner_id": "",
        "session_kind": "",
        "known": False,
        "error": "",
        "anchors": [],
    }
    try:
        con = store._conn()
    except Exception as exc:
        out["error"] = type(exc).__name__
        return out
    try:
        sql = "SELECT details FROM memory_evidence_check WHERE memory_id=?"
        if public_only:
            sql = ("SELECT c.details, m.source, m.text, m.visibility FROM memories m "
                   "LEFT JOIN memory_evidence_check c ON c.memory_id=m.id WHERE m.id=?")
        row = con.execute(
            sql,
            (int(memory_id),),
        ).fetchone()
        if not row:
            return out
        if public_only:
            try:
                from ..memory_safety import public_verified
            except ImportError:
                from memory_safety import public_verified
            if row[3] != "public" or not public_verified(row[1], row[2], row[0]):
                out["error"] = "not_public"
                return out
        raw = row["details"] if not isinstance(row, (list, tuple)) else row[0]
        try:
            details = json.loads(raw) if raw else {}
        except (TypeError, ValueError) as exc:
            out["error"] = "details_" + type(exc).__name__
            return out
        if not isinstance(details, dict):
            return out

        _collect(details, out)

        # 多条 matches 分别成为一个来源锚点，不做静默合并
        for m in details.get("matches") or []:
            if not isinstance(m, dict):
                continue
            anchor = {
                "platform": _pick(m, _KEYS_PLATFORM),
                "session_id": _pick(m, _KEYS_SESSION),
                "owner_id": _pick(m, _KEYS_OWNER),
                "session_kind": _pick(m, _KEYS_KIND),
            }
            # Reconstruct ownership only for server-bound private evidence.
            if (not anchor["owner_id"]
                    and details.get("binding") == "server_original_message_v1"
                    and details.get("quote_match") is True and not details.get("issues")
                    and anchor["session_id"] and anchor["session_id"] == _owner_id()
                    and anchor["session_kind"] in ("", "private")
                    and m.get("user_msg_id") and m.get("role") == "user"
                    and str(m.get("sender_id")) == anchor["session_id"]
                    and m.get("origin") == "received_message"):
                anchor.update(owner_id=anchor["session_id"], session_kind="private")
            if any(anchor.values()):
                out["anchors"].append(anchor)
                _collect(m, out)

        # 不同锚点给出不同的会话 → 记冲突，不假装是一个来源
        sessions = {a["session_id"] for a in out["anchors"] if a["session_id"]}
        if len(sessions) > 1:
            out["conflict"] = "multiple_sessions"
        out["known"] = bool(
            out["platform"] or out["session_id"] or out["owner_id"] or out["session_kind"]
        )
    except Exception as exc:
        out["error"] = type(exc).__name__
    finally:
        try:
            con.close()
        except Exception:
            pass
    return out


def usable_in(
    store,
    memory_id,
    *,
    session_id: str = "",
    owner_id: str = "",
    session_kind: str = "private",
) -> tuple[bool, str]:
    """这条记忆能不能在当前会话使用。

    对**全部来源锚点**做统一判定，不任取第一条：
    - 读取故障 → 不放行
    - 旧数据无来源 → 只允许本人私聊
    - 锚点里混入其他 owner → 整条不放行（不能因为有一条匹配就扩权）
    - 锚点都属于同一 owner（你多平台/多私聊）→ 允许
    """
    src = source_of(store, memory_id, public_only=session_kind != "private")
    if src.get("error"):
        return False, "source_error"
    if not src["known"]:
        if session_kind == "private" and is_dad_session(session_id, owner_id):
            return True, "legacy_dad_private"
        return False, "source_unknown"

    anchors = [
        a for a in (src.get("anchors") or []) if any(a.values())
    ]
    if not anchors:
        # 没有分锚点，退回汇总值
        anchors = [
            {
                "platform": src.get("platform", ""),
                "session_id": src.get("session_id", ""),
                "owner_id": src.get("owner_id", ""),
                "session_kind": src.get("session_kind", ""),
            }
        ]

    # 群聊之间保持既有隔离
    if all(a.get("session_kind") == "group" for a in anchors) and session_kind == "group":
        return False, "group_to_group"

    # 收集锚点里出现过的 owner
    owners = {a.get("owner_id") for a in anchors if a.get("owner_id")}
    sessions = {a.get("session_id") for a in anchors if a.get("session_id")}
    cur_owner = str(owner_id or "")
    cur_session = str(session_id or "")

    # 有锚点缺 owner：只能在「单一会话」的前提下当原兼容用，
    # 不能因为另一个锚点有 owner 就把缺的也归给他。
    missing_owner = any(not a.get("owner_id") for a in anchors)

    if len(owners) > 1:
        # 明确混入不同 owner → 整条不放行
        return False, "mixed_owners"

    if owners:
        only = next(iter(owners))
        if cur_owner and only != cur_owner:
            return False, "cross_owner"
        if missing_owner and len(sessions) > 1:
            # 一部分有 owner、一部分来源不明，且跨了会话 → 无法证明可共享
            return False, "unproven_mixed_owner"
        if len(sessions) > 1:
            # 同一 owner 的多个会话（多平台/多私聊）→ 允许
            return True, "same_owner_multi_session"
        if sessions and cur_session in sessions:
            return True, "same_session"
        return True, "same_owner"

    # 完全没有 owner：只有「能被证明是同一个会话」才放行
    if not sessions:
        return False, "source_unknown"
    if len(sessions) > 1:
        # 多个会话 + 无 owner → 无法证明属于同一主人
        return False, "unproven_multi_session"
    if cur_session in sessions:
        return True, "same_session"
    return False, "cross_session"


def is_dad_session(
    session_id: str,
    owner_id: str,
    *,
    dad_ids: tuple[str, ...] = (_owner_id(),),
) -> bool:
    """当前会话是否属于你。"""
    return str(session_id or "") in dad_ids or str(owner_id or "") in dad_ids
