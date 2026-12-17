"""Time-aware waiting emotion for 你.

A proactive message starts an unresolved episode. While the user is silent the
emotion escalates; a reply resolves it by appraisal (busy vs. distraction).
This module stores state only; message sending stays with the contact plugin.
"""

from __future__ import annotations

import datetime
import json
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

    def _interval(self, now=None):
        """等待间隔（秒）。必须带 self。

        这里原来写成 `def _interval(now)`，调用处却是 `self._interval(now)`，
        每次都抛 TypeError: takes 1 positional argument but 2 were given，
        「她发完消息我没回的追问」整条路就断在这儿，日志里只有一行 WARN。
        """
        return wait_interval()


    def note(self, scope_key, text, target="", now=None):
        now = float(now or datetime.datetime.now(TZ).timestamp())
        with closing(sqlite3.connect(self.path, timeout=10)) as c, c:
            c.execute(
                "UPDATE affect_waiting SET status='superseded',updated_at=? "
                "WHERE scope_key=? AND status='waiting'",
                (now, scope_key),
            )
            cur = c.execute(
                "INSERT INTO affect_waiting(scope_key,target,text,sent_at,due_at,updated_at) VALUES(?,?,?,?,?,?)",
                (scope_key, str(target or ""), str(text or "")[:500], now, now + self._interval(now), now),
            )
            return cur.lastrowid

    def pause(self, scope_key, now=None):
        now = float(now or datetime.datetime.now(TZ).timestamp())
        with closing(sqlite3.connect(self.path, timeout=10)) as c, c:
            c.execute(
                "UPDATE affect_waiting SET status='paused',updated_at=? WHERE scope_key=? AND status='waiting'",
                (now, scope_key),
            )

    def tick(self, scope_key, now=None):
        now = float(now or datetime.datetime.now(TZ).timestamp())
        with closing(sqlite3.connect(self.path, timeout=10)) as c, c:
            c.row_factory = sqlite3.Row
            row = c.execute(
                "SELECT * FROM affect_waiting WHERE scope_key=? AND status='waiting' ORDER BY id DESC LIMIT 1",
                (scope_key,),
            ).fetchone()
        if not row or now < float(row["due_at"]):
            return ""
        return (
            f"你主动发过消息，到现在还没回。你已经等了 {int((now-float(row['sent_at']))//60)} 分钟，"
            f"心里是{row['emotion']}，强度{float(row['intensity']):.2f}。不要编原因；最多再追问一次、总共不超过3条追问（不含第一条）。"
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
                intensity = min(1.0, 0.2 + attempts * 0.08)
                if attempts <= 2:
                    emotion = {1: "worry", 2: "anxiety"}[attempts]
                elif attempts <= 6:
                    emotion = "anger"
                else:
                    emotion = "complicated"
                due = now + self._interval(now)
                c.execute(
                    "UPDATE affect_waiting SET attempts=?,intensity=?,emotion=?,due_at=?,updated_at=? WHERE id=?",
                    (attempts, intensity, emotion, due, now, row["id"]),
                )
                item = dict(row)
                item.update({"attempts": attempts, "intensity": intensity, "emotion": emotion})
                out.append(item)
        return out

    def resolve(self, scope_key, explanation, now=None):
        now = float(now or datetime.datetime.now(TZ).timestamp())
        text = str(explanation or "")
        busy = any(w in text for w in ("忙", "开会", "加班", "工作", "没看手机", "手机没电", "睡着了"))
        game = any(w in text for w in ("游戏", "打游戏", "忘了", "刷视频", "没注意"))
        with closing(sqlite3.connect(self.path, timeout=10)) as c, c:
            c.row_factory = sqlite3.Row
            row = c.execute(
                "SELECT * FROM affect_waiting WHERE scope_key=? AND status IN ('waiting','paused') ORDER BY id DESC LIMIT 1",
                (scope_key,),
            ).fetchone()
            if not row:
                return ""
            intensity = float(row["intensity"])
            if busy:
                intensity = max(0.05, intensity * 0.5)
                feeling = "担心降了一半，还留一点委屈"
            elif game:
                intensity = max(0.15, intensity * 0.75)
                feeling = "有点生气，觉得被排在后面，不会马上没事"
            else:
                intensity = max(0.1, intensity * 0.8)
                feeling = "先听着，没有完全放下"
            c.execute(
                "UPDATE affect_waiting SET status='resolved',intensity=?,emotion=?,resolution=?,resolved_at=?,updated_at=? WHERE id=?",
                (intensity, "relief" if busy else "anger" if game else "complicated", text[:500], now, now, row["id"]),
            )
            return f"刚才你一直没回，现在回了。你的判断：{feeling}。先接他的话，不要立刻归零，也不要审讯。"

    def current(self, scope_key):
        with closing(sqlite3.connect(self.path, timeout=10)) as c, c:
            c.row_factory = sqlite3.Row
            return c.execute(
                "SELECT * FROM affect_waiting WHERE scope_key=? "
                "AND COALESCE(status,'') IN ('waiting','paused') "
                "ORDER BY id DESC LIMIT 1",
                (scope_key,),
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
