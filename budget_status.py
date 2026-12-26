"""Read-only budget view; never initializes schema or exposes conversation text."""

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path


def read_budget_status(path, config, now=None):
    """Return safe accounting totals and persistent job blocking reasons.

    Args:
        path: Existing memory database.
        config: Plugin configuration, not provider credentials.
        now: Optional aware clock for deterministic checks.

    Returns:
        Known usage, conservative holds, limits and safe queue metadata.
        Access is read-only even before the first budget initialization.
    """
    day = (
        (now or datetime.now(timezone(timedelta(hours=8))))
        .astimezone(timezone(timedelta(hours=8)))
        .date()
        .isoformat()
    )
    enabled = (
        config.get("enabled", True) is not False
        and config.get("budget_enabled", True) is not False
    )
    result = {
        "scope": "memory_extract_learning_repair_story",
        "enabled": enabled,
        "day": day,
        "initialized": False,
        "limits": {
            "tokens": int(config.get("budget_daily_tokens", 200000)),
            "calls": int(config.get("budget_daily_calls", 60)),
        },
        "known_tokens": 0,
        "unknown_reserved": 0,
        "in_flight_reserved": 0,
        "counted_calls": 0,
        "purposes": [],
        "waiting": [],
        "estimate_method": "full_payload_utf8_bytes_plus_framing",
        "note": "仅含接入本账本后的抽取、学习、修复与故事生成；预留不是实际用量，不代表整个账号消费。",
    }
    result["purpose_limits"] = {
        "extract": int(config.get("budget_extract_calls", 40)),
        "story": int(config.get("budget_story_calls", 4)),
        "learning": min(
            int(config.get("budget_learning_calls", 12)),
            max(0, min(24, int(config.get("dialogue_learning_daily_limit", 12)))),
        ),
        "repair": min(
            int(config.get("budget_repair_calls", 24)),
            max(0, min(24, int(config.get("automatic_repair_daily_limit", 24)))),
        ),
    }
    if not Path(path).is_file():
        return result
    with closing(
        sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    ) as con:
        con.row_factory = sqlite3.Row
        names = {
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if "memory_model_budget" in names:
            result["initialized"] = True
            rows = con.execute(
                """SELECT purpose,
                SUM(CASE WHEN state='settled' THEN actual ELSE 0 END) known_tokens,
                SUM(CASE WHEN state='unknown' THEN reserved ELSE 0 END) unknown_reserved,
                SUM(CASE WHEN state IN ('reserved','sent') THEN reserved ELSE 0 END) in_flight_reserved,
                SUM(CASE WHEN state!='released' THEN 1 ELSE 0 END) counted_calls
                FROM memory_model_budget WHERE day=? GROUP BY purpose""",
                (day,),
            ).fetchall()
            result["purposes"] = [dict(r) for r in rows]
            reviewed = con.execute(
                "SELECT state, actual FROM memory_model_budget WHERE day=? AND request_key=? AND state IN ('sent','settled','unknown')",
                (day, "novira:reflection:" + day)
            ).fetchone()
            if reviewed:
                amount = (str(reviewed["actual"]) + " Token" if reviewed["state"] == "settled"
                          else "用量未确认" if reviewed["state"] == "unknown" else "尚未结算")
                result["note"] += " 今日空闲反思 1 次（" + amount + "），已计入相处学习。"
            for key in (
                "known_tokens",
                "unknown_reserved",
                "in_flight_reserved",
                "counted_calls",
            ):
                result[key] = sum((r[key] or 0) for r in rows)
        for table, kind in [
            ("dialogue_learning_jobs", "learning"),
            ("memory_retry_jobs", "memory_job"),
        ]:
            if table not in names:
                continue
            cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            if "budget_reason" not in cols:
                continue
            fields = "id,state,attempts,budget_reason,budget_next_at,budget_request_key"
            if "budget_purpose" in cols:
                fields += ",budget_purpose"
            for row in con.execute(
                f"SELECT {fields} FROM {table} WHERE state IN ('waiting_budget','unknown_request') ORDER BY id DESC LIMIT 30"
            ):
                result["waiting"].append({"queue": kind, **dict(row)})
    result["conservative_total"] = (
        result["known_tokens"]
        + result["unknown_reserved"]
        + result["in_flight_reserved"]
    )
    result["estimated_remaining"] = max(
        0, result["limits"]["tokens"] - result["conservative_total"]
    )
    return result
