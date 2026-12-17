"""Collect candidate sessions from local history and optional read-only archives.

Simulation records decisions without sending messages.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from .config import load_config
from .scorer import score
from .sender import ShadowSender


def _connect(path: str) -> sqlite3.Connection:
    return (
        sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        if path and Path(path).exists()
        else sqlite3.connect(":memory:")
    )


def _kv_json(db: sqlite3.Connection, key: str, default: Any) -> Any:
    try:
        row = db.execute("select v from kv where k=?", (key,)).fetchone()
    except sqlite3.Error:
        return default
    if not row or row[0] is None:
        return default
    try:
        return json.loads(row[0])
    except (TypeError, ValueError):
        return default


def _own_affinity_stage(session_id: str = "") -> int:
    """这个人的熟悉度，按他自己的记忆算，不借别人的表。"""
    try:
        from profile import familiarity

        import paths

        sid = str(session_id or "").strip()
        keys = [sid] if ":" in sid else (["qq:" + sid] if sid else [])
        best = 0
        for key in keys:
            got = familiarity(str(paths.MEMORY_DB), key)
            best = max(best, int(got.get("stage") or 0))
        if best > 0:
            return best
    except Exception:  # noqa: BLE001 - 算不出来再走老路
        pass
    return _legacy_affinity_stage()


def _legacy_affinity_stage() -> int:
    """Estimate the current relationship stage from local evidence.

    Returns:
        Familiarity level, or zero when no usable evidence is available.
    """
    try:
        import paths

        con = sqlite3.connect(
            "file:%s?mode=ro" % str(paths.MEMORY_DB).replace("\\", "/"), uri=True
        )
        con.row_factory = sqlite3.Row
        row = con.execute(
            "SELECT stage, evidence_count FROM relationship_state "
            "ORDER BY evidence_count DESC, updated_at DESC LIMIT 1"
        ).fetchone()
        days = con.execute(
            "SELECT COUNT(DISTINCT substr(created_at,1,10)) FROM memories "
            "WHERE created_at >= date('now','localtime','-30 day')"
        ).fetchone()[0]
        con.close()
    except (sqlite3.Error, OSError):
        return 0
    if not row:
        return 0
    stage = str(row["stage"] or "").lower()
    base = {"early": 1, "building": 2, "stable": 4}.get(stage, 0)
    if int(row["evidence_count"] or 0) >= 50 or int(days or 0) >= 10:
        base += 1
    return max(0, min(5, base))


def _affinity_stage(db: sqlite3.Connection, persona_id: str, session_id: str) -> int:
    try:
        row = db.execute(
            "select stage from affinity where persona_id=? and subject_key=?",
            (persona_id, session_id),
        ).fetchone()
    except sqlite3.Error:
        return 0
    try:
        base = int(row[0]) if row else 0
    except (TypeError, ValueError):
        base = 0
    # Prefer local evidence when available.
    own = _own_affinity_stage(session_id)
    if own > 0:
        return own
    try:
        from reply.affinity import merged_stage

        return merged_stage(base, session_id)
    except Exception:
        return base


def _promise_warm(
    db: sqlite3.Connection, persona_id: str, session_id: str, now: float
) -> bool:
    """Check the archive for pending commitments and open questions.

    Args:
        db: Read-only archive.
        persona_id: Archive persona key.
        session_id: Conversation key.
        now: Evaluation timestamp.

    Returns:
        Whether the conversation contains an open thread.
    """
    try:
        row = db.execute(
            "SELECT COUNT(*) FROM mem_atom WHERE status='active' AND kind='event' "
            "AND (unread IS NULL OR unread=0) AND (text LIKE '%答应%' OR text LIKE '%说好%' "
            "OR text LIKE '%下次%' OR text LIKE '%回头%') AND persona_id=? AND session_id=? AND created_at >= ?",
            (persona_id, session_id, int(now - 7 * 86400)),
        ).fetchone()
        if row and int(row[0] or 0) > 0:
            return True
    except sqlite3.Error:
        pass
    try:
        row = db.execute(
            "SELECT text FROM msg_archive WHERE session_id=? AND ts >= ? ORDER BY ts DESC LIMIT 1",
            (session_id, int(now - 6 * 3600)),
        ).fetchone()
    except sqlite3.Error:
        return False
    text = str(row[0] or "") if row else ""
    return text.rstrip().endswith(("?", "？", "吗", "呢"))


def _history_last_ts(session_id: str) -> float:
    """Read the most recent local message timestamp."""
    import json as _json
    from pathlib import Path as _Path

    try:
        from .. import paths as _paths
    except ImportError:
        import paths as _paths

    p = _Path(_paths.PLUGIN_DATA_DIR) / "history.json"
    try:
        data = _json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0.0
    turns = data.get(str(session_id)) or []
    if not isinstance(turns, list):
        return 0.0
    best = 0.0
    for t in turns:
        try:
            best = max(best, float(t.get("at") or 0))
        except (TypeError, ValueError):
            continue
    return best


def collect(
    db: sqlite3.Connection,
    cfg: dict[str, Any],
    persona_id: str,
    now: float,
) -> list[dict[str, Any]]:
    """Merge archived sessions with recent local activity before filtering by idle time.

    Args:
        db: Optional archive connection.
        cfg: Session filters and timing limits.
        persona_id: Archive persona key.
        now: Evaluation timestamp.

    Returns:
        Candidate sessions for the contact scorer.
    """
    idle_min = max(5, int(cfg.get("idle_min_minutes", 90))) * 60
    idle_max = max(1, int(cfg.get("idle_max_hours", 48))) * 3600
    try:
        # Merge local timestamps before filtering archived sessions by age.
        rows = db.execute(
            "SELECT session_id, session_kind, MAX(ts) AS last_ts, MAX(umo) AS umo "
            "FROM msg_archive GROUP BY session_id, session_kind "
            "ORDER BY last_ts DESC LIMIT 120"
        ).fetchall()
    except sqlite3.Error:
        rows = []
    candidates = {str(r[0]): tuple(r) for r in rows}
    import paths
    from identity_who import owner_id
    from reply.history import History

    history = History()
    history.load()
    try:
        last_address = json.loads(
            (paths.PLUGIN_DATA_DIR / "last_umo.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        last_address = {}
    for sid, turns in history.data.items():
        if not turns:
            continue
        latest = max(float(t.get("at") or 0) for t in turns)
        addresses = [str(t.get("umo") or "") for t in turns if t.get("umo")]
        address = addresses[-1] if addresses else ""
        if not address and sid == owner_id():
            address = str(last_address.get("umo") or "")
            parts = address.split(":")
            if not (
                len(parts) >= 3 and parts[-1] == sid and parts[-2] == "FriendMessage"
            ):
                address = ""
        prior = candidates.get(sid)
        if prior:
            candidates[sid] = (
                sid,
                prior[1],
                max(latest, float(prior[2] or 0)),
                address or prior[3],
            )
        elif address:
            kind = "private" if ":FriendMessage:" in address else "group"
            candidates[sid] = (sid, kind, latest, address)
    rows = sorted(candidates.values(), key=lambda r: float(r[2] or 0), reverse=True)[
        :120
    ]
    out: list[dict[str, Any]] = []
    for session_id, kind, last_ts, umo in rows:
        try:
            last_ts = int(last_ts or 0)
        except (TypeError, ValueError):
            continue
        # Prefer newer local activity when computing the idle duration.
        hist_ts = _history_last_ts(str(session_id))
        if hist_ts > last_ts:
            last_ts = hist_ts
        idle = now - last_ts
        if idle < idle_min:
            continue
        if idle > idle_max:
            continue
        if last_ts <= 0:
            continue
        out.append(
            {
                "session_id": str(session_id),
                "session_kind": str(kind or "group"),
                "idle_seconds": int(idle),
                "umo": str(umo or ""),
            }
        )
    return out


def run_once(
    cfg: dict[str, Any] | None = None, now: float | None = None
) -> list[dict[str, Any]]:
    cfg = cfg or load_config()
    now = now if now is not None else time.time()
    db_path = str(cfg.get("legacy_db") or "")

    persona_id = str(cfg.get("legacy_persona_id") or cfg.get("persona_id") or "ling")
    db = _connect(db_path)
    try:
        night = _kv_json(db, "night.state", None)
        # Simulations use detached copies of quota and session data.
        sessions_kv = _kv_json(db, "proactive.sessions", {}) or {}
        global_kv = _kv_json(db, "proactive.global", {}) or {}
        if not isinstance(sessions_kv, dict):
            sessions_kv = {}
        if not isinstance(global_kv, dict):
            global_kv = {}
        targets = collect(db, cfg, persona_id, now)
        sender = ShadowSender(
            log_path=cfg.get("log_path"),
            send_enabled=bool(cfg.get("send_enabled")),
        )
        entries: list[dict[str, Any]] = []
        for row in targets:
            sid = row["session_id"]
            stag = _affinity_stage(db, persona_id, sid)
            warm = _promise_warm(db, persona_id, sid, now)
            state = dict(sessions_kv.get(sid) or {})
            result = score(
                row=row,
                state=state,
                global_state=dict(global_kv),
                cfg=cfg,
                affinity_stage=stag,
                night=night,
                promise_warm=warm,
                now=now,
            )
            entry = sender.build(row, result, now=now)
            sender.record(entry)
            entries.append(entry)
        return entries
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="主动打分影子运行（只记录不发送）")
    parser.add_argument("--loop", action="store_true", help="按 tick_seconds 循环")
    args = parser.parse_args()

    cfg = load_config()
    if not cfg.get("enabled", False):
        print("shadow disabled: set enabled=true in proactive/shadow_config.json")
        return
    while True:
        try:
            entries = run_once(cfg)
            print(f"[shadow] {time.strftime('%H:%M:%S')} checked={len(entries)}")
        except Exception as exc:  # 影子失败不该影响任何人
            print(f"[shadow] error: {exc!r}")
        if not args.loop:
            return
        time.sleep(max(15, int(cfg.get("tick_seconds", 60))))


if __name__ == "__main__":
    main()
