"""带感受的回忆：当时那份感受和出处留着，回想时的当前感受另存。

规矩：

- 回想一条记忆时，能查到它当时依据的事件，就带上**当时的**情绪、对象、
  原因和事件版本，并给出处（消息 ID）；
- 查不到依据的旧记录，宁可返回未知，也不拿现在的状态冒充当时；
- 回想这件事本身产生了什么感受，另存一条（`recall_feeling`），
  绝不覆盖事件里原来那份。

这个模块只读事件表、只往审计表追加，不改投影，也不发消息。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

try:  # 包内导入（插件正常加载方式）
    from . import affect_ledger as ledger
except (ImportError, ValueError, SystemError):  # 顶层加载（面板等外部脚本）
    import affect_ledger as ledger

# 一条记忆可能牵到的历史事件上限：只在这个窗口里找依据，不扫全库。
SCAN_LIMIT = 200


def _message_ids(sources_json):
    try:
        rows = json.loads(sources_json or "[]")
    except (TypeError, ValueError):
        return []
    out = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("message_id"):
            out.append(str(row["message_id"]))
    return out


# 这一层感受只记录私聊 QQ 会话；其它平台的坐标不是本层证据。
AFFECT_PLATFORM = "qq"

# 有依据的历史感受可以回忆；这些状态拦的是"冒充现在仍认可的认识"。
RECALLABLE_STATES = ("current", "eased", "resolved", "reappraised")


def _coords_of(raw):
    """把入参统一成坐标列表：既接受坐标字典，也接受旧调用给的裸消息 ID。"""
    out = []
    for item in raw or []:
        if isinstance(item, dict):
            out.append(
                {
                    "platform": str(item.get("platform") or ""),
                    "session_id": str(item.get("session_id") or ""),
                    "sender_id": str(item.get("sender_id") or ""),
                    "message_id": str(item.get("message_id") or ""),
                }
            )
        else:
            out.append(
                {
                    "platform": "",
                    "session_id": "",
                    "sender_id": "",
                    "message_id": str(item or ""),
                }
            )
    return out


def _source_matches(coord, source):
    """坐标与来源是否指同一条消息：平台/会话/人物/消息 ID 一起对。"""
    if not isinstance(source, dict):
        return False
    if str(source.get("message_id") or "") != coord["message_id"]:
        return False
    if coord["platform"] and coord["platform"] != AFFECT_PLATFORM:
        return False
    src_session = str(source.get("session_id") or "")
    if coord["session_id"] and src_session and coord["session_id"] != src_session:
        return False
    src_owner = str(source.get("owner_id") or "")
    if coord["sender_id"] and src_owner and coord["sender_id"] != src_owner:
        return False
    return True


def feelings_for(db_path, scope, coords, *, now=None):
    """找出与这些来源坐标相关、当时有依据的感受。

    Args:
        db_path: 事件库路径（与 affect_state 同一个库）。
        scope: 服务端绑定的身份范围，不接受模型给的范围。
        coords: 来源坐标列表（``platform/session_id/sender_id/message_id``）。
            也兼容旧调用给的裸消息 ID 列表。
        now: 可选回放时钟，只用于判断是否还在关注窗口内。

    Returns:
        列表，每项带情绪、对象、原因、状态、事件版本与出处。
        坐标对不上（平台/会话/人物不同）就不匹配——不靠同一个 message_id 猜。
    """
    wanted = [c for c in _coords_of(coords) if c["message_id"]]
    if not str(scope or "").strip() or not wanted:
        return []
    clock = time.time() if now is None else float(now)
    try:
        with closing(
            sqlite3.connect(Path(db_path).as_uri() + "?mode=ro", uri=True)
        ) as c:
            c.row_factory = sqlite3.Row
            rows = c.execute(
                "SELECT id,emotion,target,appraisal,state,occurred_at,"
                "attention_until,version,sources_json "
                "FROM affect_episodes WHERE scope_key=? "
                "ORDER BY occurred_at DESC,id DESC LIMIT ?",
                (str(scope), SCAN_LIMIT),
            ).fetchall()
    except (sqlite3.Error, OSError):
        return []

    out = []
    for row in rows:
        try:
            sources = json.loads(row["sources_json"] or "[]")
        except (TypeError, ValueError):
            sources = []
        if not isinstance(sources, list):
            sources = []
        hit = []
        for coord in wanted:
            for source in sources:
                if _source_matches(coord, source):
                    hit.append(coord["message_id"])
                    break
        if not hit:
            continue
        # 同一个 now：未来的事件不能出现在"回想过去"里。
        if float(row["occurred_at"] or 0) > clock + 60:
            continue
        emotion = str(row["emotion"] or "").strip()
        target = str(row["target"] or "").strip()
        evidence = sorted(hit)
        unknown = ""
        if not emotion or not target:
            # 旧记录缺依据：明确未知，不用当前心境顶替。
            unknown = "missing_original_evidence"
        out.append(
            {
                "episode_id": int(row["id"]),
                "version": int(row["version"] or 1),
                "emotion": emotion or None,
                "target": target or None,
                "appraisal": str(row["appraisal"] or "")[:120],
                "state": str(row["state"] or ""),
                "occurred_at": float(row["occurred_at"] or 0),
                "in_attention": float(row["attention_until"] or 0) > clock,
                "evidence": evidence if not unknown else [],
                "unknown_reason": unknown,
            }
        )
    return out


# 解释状态怎么说：历史可以留，但不能把已经被替代的旧判断说成现在仍然认可的认识。
STATE_WORD = {
    "current": "这件事现在还按这个理解",
    "eased": "这个感受已经缓和，当时的解释没被推翻",
    "reappraised": "这条旧解释后来被重新理解过，当时的判断已被替代，不要当成现在仍然认可",
    "resolved": "这件事已经结束，当时那个解释不再作数",
}


def render_feelings(items, *, limit=2):
    """把当时的感受写成材料行；带解释状态，证据不足时明说未知。"""
    lines = []
    for item in (items or [])[:limit]:
        if item.get("unknown_reason"):
            lines.append(
                "回想起来的那件事，当时的感受没有可靠依据，保持未知，不要补。"
            )
            continue
        state = str(item.get("state") or "")
        boundary = STATE_WORD.get(state, "这条记录的当前状态不明，别当成现在仍然成立")
        version = int(item.get("version") or 1)
        version_note = "第 %d 版" % version
        if version > 1:
            version_note += "，更早的解释已被替代"
        lines.append(
            "回想起来的那件事：当时对%s是%s（%s），因为%s；%s。出处 %s。"
            % (
                item.get("target") or "未知",
                item.get("emotion") or "未知",
                version_note,
                item.get("appraisal") or "依据不足",
                boundary,
                ",".join(item.get("evidence") or []) or "无",
            )
        )
    return "\n".join(lines)


def _ensure_table(c):
    """回想记录表：同一个请求只能有一条记录，靠数据库约束兜住。"""
    c.execute(
        "CREATE TABLE IF NOT EXISTS recall_feelings("
        "id INTEGER PRIMARY KEY, scope_key TEXT NOT NULL, episode_id INTEGER NOT NULL, "
        "episode_version INTEGER NOT NULL, request_key TEXT NOT NULL, "
        "snapshot_json TEXT NOT NULL, at REAL NOT NULL, "
        "UNIQUE(scope_key,episode_id,episode_version,request_key))"
    )


def _request_key(scope, episode_id, episode_version, triggered_by, request_key=None):
    """可信请求键：优先用运行时给的请求身份。

    时钟**不参与**身份构造——同一个请求跨秒重入仍是同一个请求；
    真正不同的请求由运行时传不同的 request_key。
    """
    if isinstance(request_key, str) and request_key.strip():
        return hashlib.sha256(
            ("%s|%s|%s|%s" % (scope, int(episode_id), int(episode_version),
                              request_key.strip())).encode("utf-8")
        ).hexdigest()
    raw = "|".join(
        [
            str(scope),
            str(int(episode_id)),
            str(int(episode_version)),
            str(triggered_by or ""),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def record_recall_feeling(db_path, scope, episode_id, *, now=None, triggered_by="",
                          request_key=None):
    """把"回想这件事时的心境"另存一条快照，不动原来那份。

    这是**当时心境快照**，不是"这次回想引起了某种感受"的证据；
    因果要另有一次有出处的评估才能说。

    Returns:
        ``{episode_id, episode_version, original_emotion, current_intensity,
        current_values, recorded_at, delivery_verified, request_key}``；
        事件不存在时返回 None。同一请求重复调用只写一条。
    """
    clock = time.time() if now is None else float(now)
    try:
        with closing(sqlite3.connect(db_path, timeout=10)) as c, c:
            c.row_factory = sqlite3.Row
            _ensure_table(c)
            row = c.execute(
                "SELECT id,emotion,target,version FROM affect_episodes "
                "WHERE id=? AND scope_key=?",
                (int(episode_id), str(scope)),
            ).fetchone()
            if not row:
                return None
            version = int(row["version"] or 1)
            proj = ledger.project(c, scope=str(scope), now=clock)
            request_key_value = _request_key(
                scope, row["id"], version, triggered_by, request_key
            )
            snapshot = {
                "episode_id": int(row["id"]),
                "episode_version": version,
                "original_emotion": str(row["emotion"] or ""),
                "original_target": str(row["target"] or ""),
                "current_values": dict((proj or {}).get("values") or {}),
                "current_intensity": (proj or {}).get("intensity"),
                "current_primary": (proj or {}).get("primary"),
                "triggered_by": str(triggered_by or "")[:120],
                # 回想是本地动作，不代表消息送达、也不代表对方知道。
                "delivery_verified": False,
                # 这条只是想回时的心境快照，不声称是这次回想造成的。
                "causation": "unknown_snapshot_only",
            }
            cur = c.execute(
                "INSERT OR IGNORE INTO recall_feelings(scope_key,episode_id,"
                "episode_version,request_key,snapshot_json,at) VALUES(?,?,?,?,?,?)",
                (
                    str(scope),
                    int(row["id"]),
                    version,
                    request_key_value,
                    json.dumps(snapshot, ensure_ascii=False),
                    clock,
                ),
            )
            if cur.rowcount != 1:
                # 同一请求已经记过，不重复写审计。
                return dict(
                    snapshot,
                    recorded_at=clock,
                    request_key=request_key_value,
                    duplicate=True,
                )
            c.execute(
                "INSERT INTO affect_audit(episode_id,action,source_key,detail,at) "
                "VALUES(?,?,?,?,?)",
                (
                    int(row["id"]),
                    "recall_feeling",
                    "recall:" + request_key_value[:32],
                    json.dumps(snapshot, ensure_ascii=False),
                    clock,
                ),
            )
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return None
    return dict(snapshot, recorded_at=clock, request_key=request_key_value, duplicate=False)


def source_coordinates(store_db, memory_id):
    """读一条记忆的**真实来源坐标**，只用既有台账，不新建映射。

    三个既有来源，按可信度依次读取：

    1. ``memory_evidence_check.details``：只在 ``quote_match`` 为真、无 issues、
       且 ``matches[].exact_match_verified`` 为真时才算已核实来源；
    2. ``source_artifacts``（kind=memory）→ ``source_events`` 的完整坐标；
    3. ``memory_repeat_evidence``（``canonical_id`` 就是 ``memories.id``），
       只取仍有效（eligible=1）的证据。

    Returns:
        ``{"coordinates": [...], "missing_reason": ""}``；坐标为
        ``{platform, session_id, sender_id, message_id, origin}``。
        拿不到时坐标为空并给出原因（未知，不猜）。
    """
    out = []
    missing = ""
    try:
        with closing(
            sqlite3.connect(Path(store_db).as_uri() + "?mode=ro", uri=True)
        ) as c:
            c.row_factory = sqlite3.Row
            tables = {
                r[0]
                for r in c.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }

            def add(platform, session_id, sender_id, message_id, origin):
                mid = str(message_id or "").strip()
                plat = str(platform or "").strip()
                sid = str(session_id or "").strip()
                # 缺坐标就保持未知：不拿 message_id 顶全区块，也不补默认平台。
                if not mid or not plat or not sid:
                    return
                out.append(
                    {
                        "platform": plat,
                        "session_id": sid,
                        "sender_id": str(sender_id or ""),
                        "message_id": mid,
                        "origin": origin,
                    }
                )

            if "memory_evidence_check" in tables:
                row = c.execute(
                    "SELECT details FROM memory_evidence_check WHERE memory_id=?",
                    (int(memory_id),),
                ).fetchone()
                if row:
                    try:
                        details = json.loads(row[0])
                    except (TypeError, ValueError):
                        details = None
                    if (
                        isinstance(details, dict)
                        and details.get("quote_match") is True
                        and not details.get("issues")
                    ):
                        for match in details.get("matches") or []:
                            if not isinstance(match, dict):
                                continue
                            if match.get("exact_match_verified") is not True:
                                continue
                            add(
                                match.get("platform"),
                                match.get("session_id"),
                                match.get("sender_id"),
                                match.get("message_id"),
                                "evidence_check",
                            )
                    elif details is not None:
                        missing = "evidence_not_verified"

            if "source_artifacts" in tables and "source_events" in tables:
                keys = [
                    r[0]
                    for r in c.execute(
                        "SELECT source_key FROM source_artifacts "
                        "WHERE kind='memory' AND artifact_id=? AND source_key!=''",
                        (str(memory_id),),
                    )
                ]
                for key in keys:
                    for ev in c.execute(
                        "SELECT * FROM source_events WHERE source_key=?", (key,)
                    ):
                        data = dict(ev)
                        add(
                            data.get("platform"),
                            data.get("session_id"),
                            data.get("sender_id"),
                            data.get("message_id"),
                            "source_ledger",
                        )

            if "memory_repeat_evidence" in tables:
                for ev in c.execute(
                    "SELECT platform,session_id,sender_id,message_id "
                    "FROM memory_repeat_evidence WHERE canonical_id=? AND eligible=1",
                    (int(memory_id),),
                ):
                    add(
                        ev["platform"],
                        ev["session_id"],
                        ev["sender_id"],
                        ev["message_id"],
                        "repeat_evidence",
                    )
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return {"coordinates": [], "missing_reason": "store_unavailable"}

    seen = set()
    unique = []
    for item in out:
        key = (item["platform"], item["session_id"], item["message_id"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return {
        "coordinates": unique,
        "missing_reason": "" if unique else (missing or "no_source_coordinates"),
    }


def message_ids_for(store_db, memory_id):
    """这条记忆对应的原消息 ID（只返回真实核对到的）。"""
    return [
        x["message_id"]
        for x in source_coordinates(store_db, memory_id)["coordinates"]
    ]


def episode_versions(db_path, scope, episode_ids):
    """按事件 id 读当前版本与状态，供最终重查用。

    Returns:
        ``{episode_id: {"version": int, "state": str}}``；读不到的 id 不出现。
    """
    wanted = [int(x) for x in (episode_ids or []) if str(x).strip()]
    if not wanted:
        return {}
    out = {}
    try:
        with closing(
            sqlite3.connect(Path(db_path).as_uri() + "?mode=ro", uri=True)
        ) as c:
            c.row_factory = sqlite3.Row
            marks = ",".join("?" for _ in wanted)
            for row in c.execute(
                "SELECT id,version,state FROM affect_episodes "
                "WHERE scope_key=? AND id IN (%s)" % marks,
                (str(scope), *wanted),
            ):
                out[int(row["id"])] = {
                    "version": int(row["version"] or 1),
                    "state": str(row["state"] or ""),
                }
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return {}
    return out


def signature_of(coords):
    """来源坐标的稳定摘要：用于发现"来源被改过"。"""
    rows = [
        [
            str(c.get("platform") or ""),
            str(c.get("session_id") or ""),
            str(c.get("sender_id") or ""),
            str(c.get("message_id") or ""),
        ]
        for c in _coords_of(coords)
        if str(c.get("message_id") or "")
    ]
    rows.sort()
    return hashlib.sha256(
        json.dumps(rows, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def recheck_unit(unit, *, db_path, scope, store=None, now=None):
    """最终装配前的复查：事件版本/状态、父记忆资格、来源坐标是否还在。

    Returns:
        ``(kept, reason)``。``kept`` 为 True 时保留；否则 ``reason`` 写明淘汰原因。
        有依据的历史状态（resolved/reappraised）可以保留，但要能被渲染层标出边界；
        ``observed`` 这类未获接受的记录不放行。
    """
    if not isinstance(unit, dict):
        return False, "invalid_unit"
    versions = unit.get("versions") or {}
    if not versions:
        return False, "no_episode_binding"
    wide = episode_versions(db_path, unit.get("scope_key") or scope, list(versions))
    for eid, version in versions.items():
        row = wide.get(int(eid))
        if not row:
            return False, "episode_missing"
        if int(row["version"]) != int(version):
            return False, "episode_version_changed"
        if row["state"] not in RECALLABLE_STATES:
            return False, "episode_state_not_recallable"
    # 父记忆还在不在：预算淘汰或归档后，派生项不能自己活着。
    parent = unit.get("parent_memory_id")
    if parent is not None and store is not None:
        try:
            row = store.get(parent)
        except Exception:
            row = None
        if not isinstance(row, dict) or row.get("status") != "active":
            return False, "parent_memory_unavailable"
        try:
            if not store.injectable(parent):
                return False, "parent_memory_unavailable"
        except Exception:
            return False, "parent_memory_unavailable"
        fresh = signature_of(
            source_coordinates(store.db_path, parent)["coordinates"]
        )
        if unit.get("parent_signature") and fresh != unit["parent_signature"]:
            return False, "parent_source_changed"
    return True, ""


def recall_units(db_path, scope, coords, *, now=None, parent_memory_id=None,
                 parent_signature=""):
    """把"带感受的回忆"做成一个可进预算的注入单元。

    Args:
        db_path: 事件库路径。
        scope: 服务端身份范围。
        coords: 来源坐标列表（平台/会话/人物/消息 ID）。
        now: 回放时钟。
        parent_memory_id: 由普通检索派生的回忆要绑上父记忆；引用回复派生则为 None。
        parent_signature: 父项来源坐标的摘要，用于最终复查时发现来源变化。

    Returns:
        ``{kind, id, text, episode_ids, versions, source_coordinates,
        parent_memory_id, parent_signature}``；没有依据时返回 None。
    """
    items = feelings_for(db_path, scope, coords, now=now)
    text = render_feelings(items)
    if not text:
        return None
    picked = items[:2]
    return {
        "kind": "recall_feeling",
        "id": "recall:%s" % ",".join(str(i["episode_id"]) for i in picked),
        "text": "【带感受的回忆】\n" + text,
        # 保留核对用的坐标：事件 id 与读取版本，供最终重查和审计。
        "episode_ids": [int(i["episode_id"]) for i in picked],
        "versions": {int(i["episode_id"]): int(i["version"]) for i in picked},
        "states": {int(i["episode_id"]): str(i["state"] or "") for i in picked},
        "scope_key": str(scope),
        # 完整坐标要跟着单元走，后面复查不能只剩 message_id。
        "source_coordinates": [
            dict(c) for c in _coords_of(coords) if c["message_id"]
        ],
        "parent_memory_id": None if parent_memory_id is None else int(parent_memory_id),
        "parent_signature": str(parent_signature or ""),
    }
