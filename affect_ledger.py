"""情绪贡献台账（第二步）。

第一步查清的事实：情绪被四条路径各写一遍 `affect_current`，谁最后写谁说了算，
关键词误判撤不回来，同一件事的暂定和确认会叠加。

这个模块把「写当前值」换成**可撤销的贡献 + 可重放汇总**：

- 每笔写入是一行 `affect_contributions`，带来源、事件、激活量、速率、衰减参数。
- `affect_current` 变成**重放结果**，不再是多路互相覆盖的目标。
- 撤销 = 把那一行置 `revoked`，再重放；只影响这一笔，别人的感受保留。
- 取代 = 置 `superseded`，并记 `superseded_by`，可查是谁顶掉的。

重放规则与两个原写入口**等价**，只是从基线按时间顺序重算，而不是在旧值上叠加：

    for 每笔 active 贡献（按 applied_at, id）:
        对所有维度按各自的 tau 衰减到这一笔的时间
        target = shape(激活量)  或  ceiling(=1.0)
        v = v + (target - v) * rate            （tentative 时 rate ×0.5）
        正向保护：joy/affection/desire 只增不减（shape 模式）
    最后衰减到 now

这样单笔贡献的行为和原来逐次 `_apply` 一样，而多笔之间可以单独撤销。
"""

from __future__ import annotations

import json
import math
import sqlite3
from contextlib import closing

DIMS = ("joy", "anger", "sadness", "fear", "affection", "aversion", "desire")

# 与 immediate_affect 共用同一份基线/半衰期，避免两个模块各写一套。
PROFILE = {
    # (基线, 上限, 半衰期分钟, 权重)
    # 半衰期原来太短（怒 15 分钟、喜 20 分钟），气一下就散了，
    # 面板上有数、人身上看不出来。现在按"能气一阵子"重排。
    "joy": (0.10, 0.90, 90.0, 1.25),
    "anger": (0.03, 0.85, 90, 1.10),
    "sadness": (0.03, 0.90, 180, 1.00),
    "fear": (0.03, 0.95, 60, 1.15),
    "affection": (0.20, 0.95, 480.0, 1.15),
    "aversion": (0.03, 0.80, 120, 1.05),
    "desire": (0.10, 0.85, 60, 0.85),
}

BASELINE = {name: PROFILE[name][0] for name in DIMS}

def _cfg() -> dict:
    """面板「情绪」那几项的当前值（读不到就用 PROFILE 里的默认）。"""
    try:
        import json as _json
        from pathlib import Path as _P

        try:
            from .conf_path import conf_file as _conf_file
        except ImportError:
            from conf_path import conf_file as _conf_file

        path = _conf_file("affect_config.json")
        return _json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def tau_minutes(dim: str) -> float:
    """这一维的半衰期（分钟）：面板改了就用面板的。"""
    default = float(PROFILE[dim][2])
    try:
        value = float(_cfg().get("tau_" + dim, default))
    except (TypeError, ValueError):
        return default
    return max(1.0, value)



SOURCE_KINDS = ("keyword", "appraisal", "batch_card", "waiting")

# 这几个维度只增不减：一次正向事件不该被衰减盖过去。
POSITIVE_ONLY = ("joy", "affection", "desire")


def ensure(path) -> bool:
    """建表。与第一步的观测表一样，只由入口显式调用一次。"""
    try:
        with closing(sqlite3.connect(str(path), timeout=1.0)) as con, con:
            con.executescript(
                """CREATE TABLE IF NOT EXISTS affect_contributions(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scope_key TEXT NOT NULL,
                event_key TEXT NOT NULL,
                source_kind TEXT NOT NULL,
                reading_id INTEGER,
                dims_json TEXT NOT NULL,
                tau_json TEXT NOT NULL,
                rate REAL NOT NULL,
                target_mode TEXT NOT NULL DEFAULT 'shape',
                tentative INTEGER NOT NULL DEFAULT 0,
                state TEXT NOT NULL DEFAULT 'active',
                applied_at REAL NOT NULL,
                origin TEXT NOT NULL DEFAULT '',
                superseded_by INTEGER,
                UNIQUE(scope_key, event_key, source_kind));
                CREATE INDEX IF NOT EXISTS idx_affect_contrib_scope
                ON affect_contributions(scope_key,state,applied_at);
                CREATE TABLE IF NOT EXISTS affect_readings(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scope_key TEXT NOT NULL,
                event_key TEXT NOT NULL,
                source_kind TEXT NOT NULL,
                version INTEGER NOT NULL,
                target TEXT NOT NULL DEFAULT '',
                explanation TEXT NOT NULL DEFAULT '',
                event_vars TEXT NOT NULL DEFAULT '{}',
                confidence REAL,
                supersedes_id INTEGER,
                state TEXT NOT NULL DEFAULT 'active',
                created_at REAL NOT NULL,
                UNIQUE(scope_key,event_key,source_kind,version));
                CREATE TABLE IF NOT EXISTS affect_events(
                event_key TEXT NOT NULL,
                scope_key TEXT NOT NULL,
                session_id TEXT NOT NULL DEFAULT '',
                message_id TEXT NOT NULL DEFAULT '',
                source_kind TEXT NOT NULL DEFAULT 'user_message',
                occurred_at REAL NOT NULL,
                first_seen_at REAL NOT NULL,
                last_seen_at REAL NOT NULL,
                PRIMARY KEY(scope_key,event_key));"""
            )
            _ensure_columns(con)
        return True
    except Exception:
        return False


def _ensure_columns(con) -> None:
    """给旧库补列。只为兼容，不改已有语义。"""
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(affect_readings)")}
        for name, ddl in (
            ("occurred_at", "REAL NOT NULL DEFAULT 0"),
            ("request_id", "TEXT NOT NULL DEFAULT ''"),
            ("seq", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in cols:
                con.execute(
                    "ALTER TABLE affect_readings ADD COLUMN %s %s" % (name, ddl)
                )
        cols = {r[1] for r in con.execute("PRAGMA table_info(affect_contributions)")}
        if "episode_id" not in cols:
            con.execute(
                "ALTER TABLE affect_contributions ADD COLUMN episode_id INTEGER"
            )
        # 第二道防线：同一请求只能有一版解释，并发也挡得住。
        con.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_affect_readings_req "
            "ON affect_readings(scope_key,event_key,source_kind,request_id) "
            "WHERE request_id<>''"
        )
    except Exception:
        pass


def event_key_for(session_id, message_id) -> str:
    """单条来源的事件身份。与批次路径共用同一构造，才能对同一件事改同一行。"""
    mid = str(message_id or "").strip()
    if not mid:
        return ""
    return "%s:%s" % (str(session_id or ""), mid)


def event_key_for_sources(sources) -> str:
    """按来源集合构造事件身份。单来源时与 event_key_for 完全一致。"""
    import hashlib as _hashlib

    parts = sorted(
        {
            "%s:%s" % (s.get("session_id") or "", s.get("message_id") or "")
            for s in (sources or [])
            if isinstance(s, dict) and s.get("message_id")
        }
    )
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return "set:" + _hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:32]


def admit(con, *, scope, event_key, source_kind, occurred_at, request_id="", seq=0):
    """准入判断：这条解释能不能生效。

    判顺序用**服务端受理时分配的 seq**，不是来源发生时间：同一来源的两个请求
    发生时间可以相同，只有受理先后能决定谁更新。
    """
    if request_id:
        row = con.execute(
            "SELECT 1 FROM affect_readings WHERE scope_key=? AND event_key=? "
            "AND source_kind=? AND request_id=? LIMIT 1",
            (str(scope), str(event_key), str(source_kind), str(request_id)),
        ).fetchone()
        if row:
            return {"ok": False, "reason": "duplicate_request"}
    # 关键词只是暂定：同事件已经有更权威、且版本更新的确认解释时，
    # 晚到的关键词（含失败回退）不得再改当前解释或投影。
    if str(source_kind) == "keyword":
        row = con.execute(
            "SELECT seq FROM affect_readings WHERE scope_key=? AND event_key=? "
            "AND (source_kind='appraisal' OR source_kind LIKE 'batch_card%') "
            "AND state='active' ORDER BY seq DESC LIMIT 1",
            (str(scope), str(event_key)),
        ).fetchone()
        if row and int(row[0] or 0) > int(seq or 0):
            return {"ok": False, "reason": "superseded_by_confirmed"}
    row = con.execute(
        "SELECT seq,occurred_at FROM affect_readings WHERE scope_key=? AND event_key=? "
        "AND source_kind=? AND state='active' ORDER BY id DESC LIMIT 1",
        (str(scope), str(event_key), str(source_kind)),
    ).fetchone()
    if row:
        prev_seq = int(row[0] or 0)
        if seq and prev_seq and int(seq) < prev_seq:
            return {"ok": False, "reason": "stale_request_version"}
        if not seq and float(row[1] or 0) > float(occurred_at):
            return {"ok": False, "reason": "late_older_than_current"}
    return {"ok": True, "reason": "ok"}


def ensure_legacy_snapshot(con, *, scope, identity, now) -> bool:
    """接管旧库：已有 affect_current 但没有贡献行时，把现值记成一条历史快照。

    这样第一次重放不会把旧心境静默清成基线。它带 ``legacy_snapshot`` 标记，
    不是伪造的事件来源，也不会显示成新的真实经历。
    """
    if con.execute(
        "SELECT 1 FROM affect_contributions WHERE scope_key=? LIMIT 1", (str(scope),)
    ).fetchone():
        return False
    row = con.execute(
        "SELECT * FROM affect_current WHERE scope_key=?", (str(scope),)
    ).fetchone()
    if not row:
        return False
    data = dict(row) if isinstance(row, sqlite3.Row) else dict(row)
    values = {}
    for dim in DIMS:
        try:
            values[dim] = float(data.get(dim))
        except (TypeError, ValueError):
            values[dim] = BASELINE[dim]
    if all(abs(values[d] - BASELINE[d]) < 1e-6 for d in DIMS):
        return False
    applied = float(data.get("updated_at") or now or 0.0)
    con.execute(
        "INSERT INTO affect_contributions(scope_key,event_key,source_kind,reading_id,"
        "dims_json,tau_json,rate,target_mode,tentative,state,applied_at,origin) "
        "VALUES(?,?,?,?,?,?,?,?,?,'active',?,?)",
        (
            str(scope),
            "legacy:%s" % str(scope)[:16],
            "legacy_snapshot",
            None,
            json.dumps(values, ensure_ascii=False),
            # 用正常时间常数，不用 1e12 绕过旧状态的时间边界。
            json.dumps({d: float(PROFILE[d][2]) * 60.0 for d in DIMS}, ensure_ascii=False),
            1.0,
            "absolute",
            0,
            applied,
            "migrated_from_affect_current",
        ),
    )
    return True


def note_event(
    con,
    *,
    scope,
    event_key,
    session_id="",
    message_id="",
    occurred_at,
    source_kind="user_message",
) -> None:
    """登记事件身份。重复登记只更新 last_seen_at，不改 occurred_at。"""
    if not event_key:
        return
    # 未显式传入时从事件键回拆，保证来源身份不丢。
    if not message_id and ":" in str(event_key):
        parts = str(event_key).split(":", 1)
        if not session_id:
            session_id = parts[0]
        message_id = parts[1]
    con.execute(
        "INSERT INTO affect_events(event_key,scope_key,session_id,message_id,source_kind,"
        "occurred_at,first_seen_at,last_seen_at) VALUES(?,?,?,?,?,?,?,?) "
        "ON CONFLICT(scope_key,event_key) DO UPDATE SET last_seen_at=excluded.last_seen_at",
        (
            str(event_key),
            str(scope),
            str(session_id or ""),
            str(message_id or ""),
            str(source_kind or "user_message"),
            float(occurred_at),
            float(occurred_at),
            float(occurred_at),
        ),
    )


def add_reading(
    con,
    *,
    scope,
    event_key,
    source_kind,
    target="",
    explanation="",
    event_vars=None,
    confidence=None,
    created_at,
    occurred_at=None,
    request_id="",
    seq=0,
) -> int:
    """追加一版解释。物理只增不改，逻辑版本靠 version/supersedes_id 表达。

    ``occurred_at`` 是源事件时间（版本比较用），``created_at`` 是写入时间；
    ``request_id`` 让同一请求重试不生成第二版。
    """
    prev = con.execute(
        "SELECT id,version FROM affect_readings WHERE scope_key=? AND event_key=? "
        "AND source_kind=? ORDER BY version DESC LIMIT 1",
        (str(scope), str(event_key), str(source_kind)),
    ).fetchone()
    version = int(prev[1]) + 1 if prev else 1
    prev_id = int(prev[0]) if prev else None
    if prev:
        con.execute(
            "UPDATE affect_readings SET state='superseded' WHERE id=?", (prev_id,)
        )
    cur = con.execute(
        "INSERT INTO affect_readings(scope_key,event_key,source_kind,version,target,"
        "explanation,event_vars,confidence,supersedes_id,state,created_at,occurred_at,"
        "request_id,seq) VALUES(?,?,?,?,?,?,?,?,?,'active',?,?,?,?)",
        (
            str(scope),
            str(event_key),
            str(source_kind),
            version,
            str(target or ""),
            str(explanation or "")[:400],
            json.dumps(event_vars or {}, ensure_ascii=False, default=str),
            float(confidence) if confidence is not None else None,
            prev_id,
            float(created_at),
            float(occurred_at if occurred_at is not None else created_at),
            str(request_id or ""),
            int(seq or 0),
        ),
    )
    return int(cur.lastrowid)


def put(
    con,
    *,
    scope,
    event_key,
    source_kind,
    dims,
    rate,
    tau,
    target_mode="shape",
    tentative=False,
    applied_at,
    reading_id=None,
    episode_id=None,
    origin="",
    allow_same_time=False,
) -> dict:
    """写入或更新一笔贡献。同一 (scope,event,kind) 只有一行，天然幂等。

    Returns:
        ``{action, id, replaced}``。``action`` 是 inserted / updated / ignored。
    """
    dims = {k: float(v) for k, v in (dims or {}).items() if k in DIMS}
    if not dims:
        return {"action": "ignored", "id": None, "replaced": False}
    # tau 必须覆盖全部七维：重放时无关维度要靠自己的时间常数衰减，
    # 缺省退成 1 秒会把别的感受直接抹掉。
    taus = {}
    for name in DIMS:
        value = (tau or {}).get(name)
        if value is None:
            value = float(PROFILE[name][2]) * 60.0
        taus[name] = float(value)
    payload_dims = json.dumps(dims, ensure_ascii=False)
    payload_tau = json.dumps(taus, ensure_ascii=False)
    existing = con.execute(
        "SELECT id,applied_at,state FROM affect_contributions "
        "WHERE scope_key=? AND event_key=? AND source_kind=?",
        (str(scope), str(event_key), str(source_kind)),
    ).fetchone()
    if existing:
        row_id = int(existing[0])
        # 只有更新的时间点才允许覆盖；迟到结果不许把旧贡献续期。
        # allow_same_time 用于同一事件同一时刻的多个分量合并。
        if float(applied_at) < float(existing[1]) or (
            float(applied_at) == float(existing[1]) and not allow_same_time
        ):
            return {"action": "ignored", "id": row_id, "replaced": True}
        con.execute(
            "UPDATE affect_contributions SET dims_json=?,tau_json=?,rate=?,"
            "target_mode=?,tentative=?,state='active',applied_at=?,reading_id=?,"
            "episode_id=?,origin=?,superseded_by=NULL WHERE id=?",
            (
                payload_dims,
                payload_tau,
                float(rate),
                str(target_mode),
                1 if tentative else 0,
                float(applied_at),
                reading_id,
                episode_id,
                str(origin or "")[:80],
                row_id,
            ),
        )
        return {"action": "updated", "id": row_id, "replaced": True}
    cur = con.execute(
        "INSERT INTO affect_contributions(scope_key,event_key,source_kind,reading_id,"
        "dims_json,tau_json,rate,target_mode,tentative,state,applied_at,origin,episode_id) "
        "VALUES(?,?,?,?,?,?,?,?,?,'active',?,?,?)",
        (
            str(scope),
            str(event_key),
            str(source_kind),
            reading_id,
            payload_dims,
            payload_tau,
            float(rate),
            str(target_mode),
            1 if tentative else 0,
            float(applied_at),
            str(origin or "")[:80],
            episode_id,
        ),
    )
    return {"action": "inserted", "id": int(cur.lastrowid), "replaced": False}


def supersede(
    con, *, scope, event_key, source_kind, by_id=None, keep_id=None, prefix=False
) -> int:
    """把某事件某来源的贡献置 superseded（被取代），保留行以便追溯。"""
    sql = (
        "UPDATE affect_contributions SET state='superseded',superseded_by=? "
        "WHERE scope_key=? AND event_key=? AND "
    )
    sql += "source_kind LIKE ?" if prefix else "source_kind=?"
    args = [by_id, str(scope), str(event_key)]
    args.append(str(source_kind) + "%" if prefix else str(source_kind))
    if keep_id is not None:
        sql += " AND id<>?"
        args.append(int(keep_id))
    sql += " AND state='active'"
    return int(con.execute(sql, tuple(args)).rowcount)


def revoke(con, *, scope, event_key, source_kind, prefix=False) -> int:
    """撤回一笔贡献，行保留。用于关键词被完整评估否定。

    ``prefix=True`` 时按 ``source_kind LIKE 'xxx%'`` 匹配，用于一次撤回某事件下
    所有感受分量（batch_card:sadness 等）。
    """
    if prefix:
        sql = (
            "UPDATE affect_contributions SET state='revoked' "
            "WHERE scope_key=? AND event_key=? AND source_kind LIKE ? AND state='active'"
        )
        args = (str(scope), str(event_key), str(source_kind) + "%")
    else:
        sql = (
            "UPDATE affect_contributions SET state='revoked' "
            "WHERE scope_key=? AND event_key=? AND source_kind=? AND state='active'"
        )
        args = (str(scope), str(event_key), str(source_kind))
    return int(con.execute(sql, args).rowcount)


def _shape_target(dim, amount):
    base, ceiling, _, scale = PROFILE[dim]
    activation = max(0.0, float(amount))
    return base + (ceiling - base) * (1.0 - math.exp(-activation * scale))


def _inverse_shape(dim, value):
    """把一个绝对情绪值反推成对应的积累量。"""
    base, ceiling = BASELINE[dim], PROFILE[dim][1]
    ratio = max(1e-6, PROFILE[dim][3])
    frac = (float(value) - base) / max(1e-6, ceiling - base)
    frac = max(0.0, min(0.999, frac))
    return -math.log(1.0 - frac) / ratio


def rebuild(con, *, scope, identity, now, basis_episode_id=None, write=True) -> dict:
    """按 active 贡献重放，写回 affect_current。返回汇总明细。"""
    # 旧库接管：已有心境但没有贡献行时，先把现值记成一条历史快照，
    # 否则第一次重放会把它静默清成基线。
    if write:
        ensure_legacy_snapshot(
            con, scope=str(scope), identity=identity, now=now
        )
    # 投影时刻必须单调：后台延迟处理旧事件时不许把 updated_at 写回过去。
    if write and now is not None:
        prev = con.execute(
            "SELECT updated_at FROM affect_current WHERE scope_key=?", (str(scope),)
        ).fetchone()
        if prev and prev[0] is not None:
            now = max(float(now), float(prev[0]))
    if not identity:
        # 调用方没带 identity 时沿用库里那一份，别把身份覆盖成空对象。
        row0 = con.execute(
            "SELECT identity_json FROM affect_current WHERE scope_key=?",
            (str(scope),),
        ).fetchone()
        if row0:
            try:
                identity = json.loads(row0[0] or "{}")
            except (TypeError, ValueError):
                identity = {}
        else:
            identity = {}
    sql = "SELECT * FROM affect_contributions WHERE scope_key=? AND state='active'"
    args = [str(scope)]
    if not write and now is not None:
        sql += " AND applied_at<=?"
        args.append(float(now))
    cur0 = con.execute(sql + " ORDER BY applied_at,id", args)
    cols = [d[0] for d in cur0.description]
    rows = cur0.fetchall()
    values = dict(BASELINE)
    acts = {dim: 0.0 for dim in DIMS}
    cursor = None
    last_tau = None
    used = []
    for row in rows:
        if isinstance(row, sqlite3.Row):
            data = dict(row)
        else:
            data = dict(zip(cols, row))
        t = float(data["applied_at"])
        try:
            taus = json.loads(data["tau_json"] or "{}")
        except ValueError:
            taus = {}
        if cursor is not None:
            gap = max(0.0, t - cursor)
            for dim in DIMS:
                tau = float(taus.get(dim) or (tau_minutes(dim) * 60.0))
                # 积累量跟着时间退，不是把"当前值"直接拽回基线
                acts[dim] = acts[dim] * math.exp(-gap / max(1.0, tau))
        try:
            dims = json.loads(data["dims_json"] or "{}")
        except ValueError:
            dims = {}
        rate = float(data["rate"])
        if int(data["tentative"]):
            rate *= 0.5
        mode = str(data["target_mode"] or "shape")
        for dim, amount in dims.items():
            if dim not in DIMS:
                continue
            if mode == "ceiling":
                # 直接把这一维顶到封顶
                acts[dim] = 1e6
            elif mode == "absolute":
                # 历史快照：保存的是绝对状态，反推回积累量
                value = max(0.0, min(1.0, float(amount)))
                values[dim] = value
                acts[dim] = _inverse_shape(dim, value)
                continue
            else:
                # 关键：往积累量里加，而不是把值往"单句目标"上靠
                acts[dim] += max(0.0, float(amount)) * max(0.0, min(1.0, rate)) * 0.55
        cursor = t
        last_tau = taus
        used.append(
            {
                "id": int(data["id"]),
                "event_key": data["event_key"],
                "source_kind": data["source_kind"],
                "tentative": bool(int(data["tentative"])),
                "applied_at": t,
            }
        )
    # 先让积累量退到"现在"（该退的是积累量，不是换好的值）
    if cursor is not None and now is not None and float(now) > cursor:
        gap = float(now) - cursor
        for dim in DIMS:
            tau = float((last_tau or {}).get(dim) or (tau_minutes(dim) * 60.0))
            acts[dim] = max(0.0, acts[dim]) * math.exp(-gap / max(1.0, tau))

    # 再一次性换算成情绪值
    for dim in DIMS:
        base, ceiling = BASELINE[dim], PROFILE[dim][1]
        ratio = max(1e-6, PROFILE[dim][3])
        frac = 1.0 - math.exp(-max(0.0, acts[dim]) * ratio)
        values[dim] = min(ceiling, base + (ceiling - base) * frac)
    for dim in DIMS:
        values[dim] = max(0.0, min(1.0, float(values[dim])))
    primary = max(values, key=values.get)
    positive = values["joy"] + values["affection"] + values["desire"]
    negative = (
        values["anger"]
        + values["sadness"]
        + values["fear"]
        + values["aversion"]
    )
    valence = max(-1.0, min(1.0, positive - negative))
    arousal = max(0.0, min(1.0, sum(values.values()) / len(values)))
    intensity = max(0.2, values[primary])
    if write:
        con.execute(
            "INSERT INTO affect_current(scope_key,identity_json,primary_emotion,intensity,"
            "valence,arousal,joy,anger,sadness,fear,affection,aversion,desire,updated_at,"
            "basis_episode_id,version) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1) "
            "ON CONFLICT(scope_key) DO UPDATE SET "
            "identity_json=excluded.identity_json,primary_emotion=excluded.primary_emotion,"
            "intensity=excluded.intensity,valence=excluded.valence,arousal=excluded.arousal,"
            "joy=excluded.joy,anger=excluded.anger,sadness=excluded.sadness,fear=excluded.fear,"
            "affection=excluded.affection,aversion=excluded.aversion,desire=excluded.desire,"
            "updated_at=excluded.updated_at,basis_episode_id=excluded.basis_episode_id,"
            "version=affect_current.version+1",
            (
                str(scope),
                json.dumps(identity or {}, ensure_ascii=False),
                primary,
                intensity,
                valence,
                arousal,
                values["joy"],
                values["anger"],
                values["sadness"],
                values["fear"],
                values["affection"],
                values["aversion"],
                values["desire"],
                float(now if now is not None else cursor or 0.0),
                basis_episode_id,
            ),
        )
    return {
        "values": {k: round(v, 4) for k, v in values.items()},
        "primary": primary,
        "intensity": round(intensity, 4),
        "contributions": used,
    }


def project(con, *, scope, now) -> dict:
    """只读投影：按 active 贡献和本轮 now 算出当前状态，不写库。"""
    return rebuild(con, scope=scope, identity=None, now=now, write=False)


def active_count(con, scope) -> int:
    return int(
        con.execute(
            "SELECT COUNT(*) FROM affect_contributions WHERE scope_key=? AND state='active'",
            (str(scope),),
        ).fetchone()[0]
    )


def dump(con, scope) -> list[dict]:
    cur0 = con.execute(
        "SELECT * FROM affect_contributions WHERE scope_key=? ORDER BY applied_at,id",
        (str(scope),),
    )
    cols = [d[0] for d in cur0.description]
    out = []
    for row in cur0.fetchall():
        data = dict(row) if isinstance(row, sqlite3.Row) else dict(zip(cols, row))
        out.append(
            {
                "id": data["id"],
                "event_key": data["event_key"],
                "source_kind": data["source_kind"],
                "dims": json.loads(data["dims_json"] or "{}"),
                "rate": data["rate"],
                "tentative": bool(data["tentative"]),
                "state": data["state"],
                "applied_at": data["applied_at"],
                "superseded_by": data["superseded_by"],
            }
        )
    return out

