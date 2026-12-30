"""Track outbound attempts separately from confirmed private contacts."""

from __future__ import annotations

import datetime
import sqlite3
import sys as _sys
from contextlib import closing
from pathlib import Path as _Path

_plugin_dir = str(_Path(__file__).resolve().parent)
if _plugin_dir not in _sys.path:
    _sys.path.insert(0, _plugin_dir)
import paths as _paths

TZ = datetime.timezone(datetime.timedelta(hours=8))

LIVE_CONFIG = str(_Path(_paths.PLUGIN_DATA_DIR) / "live_config.json")


class WaitingAffect:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path, timeout=10)) as c, c:
            c.execute(
                """CREATE TABLE IF NOT EXISTS affect_waiting(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scope_key TEXT NOT NULL,
                target TEXT NOT NULL DEFAULT '',
                text TEXT NOT NULL,
                sent_at REAL NOT NULL,
                due_at REAL NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                intensity REAL NOT NULL DEFAULT 0.2,
                emotion TEXT NOT NULL DEFAULT 'worry',
                status TEXT NOT NULL DEFAULT 'waiting',
                resolution TEXT,
                resolved_at REAL,
                updated_at REAL NOT NULL
                )"""
            )
            c.execute(
                "CREATE INDEX IF NOT EXISTS affect_waiting_pending ON affect_waiting(scope_key,status,due_at)"
            )
            cols = {row[1] for row in c.execute("PRAGMA table_info(affect_waiting)")}
            if "target" not in cols:
                c.execute("ALTER TABLE affect_waiting ADD COLUMN target TEXT NOT NULL DEFAULT ''")

            if "follow_sent" not in cols:
                c.execute("ALTER TABLE affect_waiting ADD COLUMN follow_sent INTEGER NOT NULL DEFAULT 0")

    def _interval(self, now=None):
        """Configured retry interval in seconds."""
        return wait_interval()


    def note(self, scope_key, text, target="", now=None):
        now = float(now or datetime.datetime.now(TZ).timestamp())
        with closing(sqlite3.connect(self.path, timeout=10)) as c, c:
            c.execute(
                "UPDATE affect_waiting SET status='superseded',updated_at=? "
                "WHERE scope_key=? AND status IN ('waiting','paused') AND target=?",
                (now, scope_key, str(target or "")),
            )
            cur = c.execute(
                "INSERT INTO affect_waiting(scope_key,target,text,sent_at,due_at,updated_at) VALUES(?,?,?,?,?,?)",
                (scope_key, str(target or ""), str(text or "")[:500], now, now + self._interval(now), now),
            )
            return cur.lastrowid

    def pause(self, scope_key, now=None, *, row_id=None):
        now = float(now or datetime.datetime.now(TZ).timestamp())
        with closing(sqlite3.connect(self.path, timeout=10)) as c, c:
            c.execute(
                "UPDATE affect_waiting SET status='paused',updated_at=? WHERE scope_key=? AND status='waiting' "
                "AND (? IS NULL OR id=?)",
                (now, scope_key, row_id, row_id),
            )

    def due(self, now=None):
        now = float(now or datetime.datetime.now(TZ).timestamp())
        out = []
        with closing(sqlite3.connect(self.path, timeout=10)) as c, c:
            c.row_factory = sqlite3.Row
            rows = c.execute(
                "SELECT * FROM affect_waiting WHERE status='waiting' AND due_at<=? "
                "AND attempts<? ORDER BY due_at",
                (now, max_attempts()),
            ).fetchall()
            for row in rows:
                attempts = int(row["attempts"]) + 1
                changed = c.execute(
                    "UPDATE affect_waiting SET attempts=?,due_at=?,updated_at=? "
                    "WHERE id=? AND status='waiting' AND attempts=? AND due_at<=?",
                    (attempts, now + self._interval(now), now, row["id"], row["attempts"], now),
                )
                if changed.rowcount:
                    out.append(dict(row, attempts=attempts))
        return out

    def record_follow(self, row, now=None):
        """Only a confirmed delivery still belonging to this episode can add affect."""
        now = float(now or datetime.datetime.now(TZ).timestamp())
        with closing(sqlite3.connect(self.path, timeout=10)) as c, c:
            return bool(c.execute(
                "UPDATE affect_waiting SET follow_sent=follow_sent+1,emotion=?,intensity=?,updated_at=? "
                "WHERE id=? AND status='waiting' AND attempts=? AND follow_sent=?",
                (row["emotion"], row["intensity"], now, row["id"], row["attempts"], row["follow_sent"]),
            ).rowcount)

    def finish(self, scope_key, target="", now=None):
        """End once and return facts for this inbound event only, without old text."""
        now = float(now or datetime.datetime.now(TZ).timestamp())
        with closing(sqlite3.connect(self.path, timeout=10)) as c, c:
            c.row_factory = sqlite3.Row
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT * FROM affect_waiting WHERE scope_key=? AND status IN ('waiting','paused') "
                "AND (target=? OR target='' OR ?='') AND sent_at<=? ORDER BY id DESC LIMIT 1",
                (scope_key, target, target, now),
            ).fetchone()
            if not row:
                return None
            c.execute(
                "UPDATE affect_waiting SET status='resolved',resolved_at=?,updated_at=? "
                "WHERE scope_key=? AND (target=? OR target='') AND id<=? AND status IN ('waiting','paused')",
                (now, now, scope_key, row["target"], row["id"]),
            )
            return dict(minutes=int((now-row["sent_at"])//60), sent=1+row["follow_sent"])

    def resolve(self, scope_key, explanation, now=None):
        snap = self.finish(scope_key, now=now)
        return f"主动联系后约{snap['minutes']}分钟，对方回话了。" if snap else ""

    def current(self, scope_key, target=""):
        with closing(sqlite3.connect(self.path, timeout=10)) as c, c:
            c.row_factory = sqlite3.Row
            return c.execute(
                "SELECT * FROM affect_waiting WHERE scope_key=? "
                "AND COALESCE(status,'') IN ('waiting','paused') AND (?='' OR target=?) "
                "ORDER BY id DESC LIMIT 1",
                (scope_key, target, target),
            ).fetchone()


LIVE_CONFIG = str(_Path(_paths.PLUGIN_DATA_DIR) / "live_config.json")


def _wait_cfg() -> dict:
    try:
        import json as _json
        from pathlib import Path as _Path

        return _json.loads(_Path(LIVE_CONFIG).read_text(encoding="utf-8"))
    except Exception:
        return {}


def max_attempts() -> int:
    try:
        return max(1, min(10, int(_wait_cfg().get("wait_max_attempts", 3))))
    except (TypeError, ValueError):
        return 3


def wait_interval() -> int:
    try:
        base = int(_wait_cfg().get("wait_interval_seconds", 900))
    except (TypeError, ValueError):
        base = 900
    hour = datetime.datetime.now(TZ).hour
    if hour >= 23 or hour < 2:
        base = int(base * 0.7)
    return max(120, min(7200, base))
