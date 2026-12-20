"""Coordinate contact eligibility, generation and delivery.

Track quotas and cool-downs in local state. The host supplies the delivery callback.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from .config import HERE, load_config
from .runner import _affinity_stage, _kv_json, _promise_warm, _connect, collect
from .scorer import score
from .state import ShadowState

_DATA = Path(__import__("paths").PLUGIN_DATA_DIR)
LIVE_STATE = _DATA / "proactive_live_state.json"
LIVE_LOG = _DATA / "proactive_live_log.jsonl"

Generate = Callable[[dict[str, Any], dict[str, Any]], Awaitable[str]]
Send = Callable[[str, str], Awaitable[bool]]


def _state(config: dict[str, Any]) -> ShadowState:
    path = config.get("live_state_path") or LIVE_STATE
    target = Path(path)
    if not target.is_absolute():
        target = _DATA / target
    st = ShadowState(target)
    st.load()
    return st


def _log(entry: dict[str, Any], config: dict[str, Any]) -> None:
    path = config.get("live_log_path") or LIVE_LOG
    target = Path(path)
    if not target.is_absolute():
        target = _DATA / target
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _import_baseline(st: ShadowState, db: Any, config: dict[str, Any]) -> None:
    """Initialize missing counters once to preserve existing delivery limits.

    Args:
        st: Local state to initialize.
        db: Optional read-only archive.
        config: Active delivery configuration.
    """
    if st.global_state.get("_baseline_imported"):
        return
    sessions = _kv_json(db, "proactive.sessions", {}) or {}
    glob = _kv_json(db, "proactive.global", {}) or {}
    if isinstance(sessions, dict):
        for sid, item in sessions.items():
            if isinstance(item, dict):
                st.sessions.setdefault(str(sid), dict(item))
    if isinstance(glob, dict):
        for key in ("day", "sent_today"):
            if key in glob:
                st.global_state[key] = glob[key]
    st.global_state["_baseline_imported"] = True
    st.save()
    _log({"at": int(time.time()), "event": "baseline_imported"}, config)


def recent_sent(config: dict[str, Any], limit: int = 3) -> list[str]:
    """最近发出去的几句主动消息，拿来让模型避开重复。"""
    path = config.get("live_log_path") or LIVE_LOG
    target = Path(path)
    if not target.is_absolute():
        target = _DATA / target
    out: list[str] = []
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in reversed(lines):
        try:
            data = json.loads(line)
        except (TypeError, ValueError):
            continue
        text = str(data.get("text") or "").strip()
        if data.get("sent") and text:
            out.append(text)
        if len(out) >= limit:
            break
    return list(reversed(out))


def _owner_sleeping(sid: str, now: float, session_key: str = "") -> str:
    """Use the private owner's confirmed pause instead of matching recent words."""
    import contact_context
    from identity_who import owner_id
    owner=str(owner_id() or "")
    if not owner or not any(str(k).rsplit(":",1)[-1]==owner for k in (sid,session_key)):
        return ""
    row=contact_context.read(owner)
    if contact_context.mode_of(owner,now) in ("sleep","quiet"):
        return "quiet"
    if row.get("mode")=="sleep" and 0 <= now-row.get("until",0) < 12*3600:
        return "overdue"
    return ""


async def tick(
    config: dict[str, Any] | None = None,
    generate: Generate | None = None,
    send: Send | None = None,
    now: float | None = None,
) -> list[dict[str, Any]]:
    config = config or load_config()
    now = now if now is not None else time.time()
    if not config.get("enabled") or not config.get("send_enabled"):
        return []
    # 他在忙：这轮不发（醒来/睡前那两句走的是另一条路）
    try:
        import sys as _sys
        from pathlib import Path as _P

        _root = str(_P(__file__).resolve().parents[1])
        if _root not in _sys.path:
            _sys.path.insert(0, _root)
        import busy_state as _busy_engine

        if _busy_engine.is_busy(now) and bool(config.get("busy_pause_proactive", True)):
            return []
    except Exception:
        pass
    if generate is None or send is None:
        return []

    db_path = str(config.get("legacy_db") or "")

    persona_id = str(
        config.get("legacy_persona_id") or config.get("persona_id") or "ling"
    )
    allow = config.get("session_allowlist") or []
    allow = {str(x) for x in allow} if isinstance(allow, (list, tuple, set)) else set()
    cooldown = max(5, int(config.get("cooldown_minutes", 30))) * 60

    st = _state(config)
    db = _connect(db_path)
    records: list[dict[str, Any]] = []
    try:
        _import_baseline(st, db, config)
        off = config.get("_novira_off", ())
        night = None
        if "energy" not in off:
            try:
                import energy as _energy

                # 注意：不能叫 _state —— 这个函数里 _state() 是读状态文件的工具函数，
                # 一旦同名赋值，前面那次调用就会变成「局部变量未赋值」
                energy_now = _energy.read()
                night = (
                    {"mode": energy_now["mode"], "energy": energy_now["value"]}
                    if _energy.config()["enabled"]
                    else {"mode": "clear", "energy": 100}
                )
            except Exception:
                night = _kv_json(db, "night.state", None)
        for row in collect(db, config, persona_id, now):
            sid = row["session_id"]
            if allow and sid not in allow:
                continue
            sess = st.session(sid)
            owner_sleep = ""
            try:
                owner_sleep = _owner_sleeping(
                    sid, now, str(row.get("session_key") or "")
                )
            except Exception:
                owner_sleep = ""
            if owner_sleep == "quiet":
                records.append(
                    {
                        "at": int(now),
                        "iso": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                        "session_id": sid,
                        "eligible": False,
                        "reason": "主人说了要去睡，先安静",
                        "score": 0.0,
                        "sent": False,
                    }
                )
                _log(records[-1], config)
                continue
            if owner_sleep == "overdue":
                row = dict(row)
                row["owner_sleep_overdue"] = True
            result = score(
                row=row,
                state=sess,
                global_state=st.global_state,
                cfg=config,
                affinity_stage=_affinity_stage(db, persona_id, sid),
                night=night,
                promise_warm="promises" not in off and _promise_warm(db, persona_id, sid, now),
                now=now,
            )
            record: dict[str, Any] = {
                "at": int(now),
                "iso": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                "session_id": sid,
                "idle_minutes": round(row["idle_seconds"] / 60.0, 1),
                "eligible": result["eligible"],
                "reason": result["reason"],
                "score": result["score"],
                "sent": False,
            }
            if not result["eligible"]:
                records.append(record)
                _log(record, config)
                continue

            umo = str(row.get("umo") or "")
            if not umo:
                record["reason"] = "没有 umo，发不出去"
                records.append(record)
                _log(record, config)
                continue

            try:
                text = await generate(row, result)
            except Exception as exc:  # 生成失败绝不发半句
                record["reason"] = f"生成失败: {type(exc).__name__}"
                records.append(record)
                _log(record, config)
                continue
            text = str(text or "").strip()
            if not text:
                record["reason"] = "生成结果为空"
                records.append(record)
                _log(record, config)
                continue

            try:
                ok = bool(await send(umo, text))
            except Exception as exc:
                ok = False
                record["reason"] = f"发送异常: {type(exc).__name__}"
            record["sent"] = ok
            record["text"] = text[:200]
            if ok:
                sess["sent_today"] = int(sess.get("sent_today") or 0) + 1
                sess["unanswered"] = int(sess.get("unanswered") or 0) + 1
                sess["day"] = time.strftime("%Y-%m-%d", time.localtime(now))
                sess["last_at"] = int(now)
                sess["next_ok_at"] = int(now) + cooldown
                st.global_state["sent_today"] = (
                    int(st.global_state.get("sent_today") or 0) + 1
                )
                st.global_state["day"] = sess["day"]
                record["reason"] = result["reason"] + " | 已发送"
                # 发成功了才写历史：这样下一轮回复能看到自己说过什么
                try:
                    from reply.history import History as _H

                    _h = _H()
                    _h.append(
                        str(row.get("session_id") or sid),
                        "assistant",
                        text,
                        float(now),
                        {
                            "platform": str(row.get("platform") or "aiocqhttp"),
                            "proactive": True,
                            "umo": umo,
                        },
                    )
                    _h.save()
                except Exception:
                    pass
            else:
                record["reason"] = record.get("reason") or "发送未成功"
            records.append(record)
            _log(record, config)
        if any(r.get("sent") for r in records):
            st.save()
        return records
    finally:
        db.close()
