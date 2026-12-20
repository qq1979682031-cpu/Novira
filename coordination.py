"""Coordinate autonomous work with the real clock, private conversation and receipts."""
from contextlib import closing, contextmanager
import sqlite3
import time

if __package__:
    from . import contact_context as contact, sleep_cycle as cycle, understanding_route as route
else:
    import contact_context as contact
    import sleep_cycle as cycle
    import understanding_route as route


def log(action, outcome, cause="", *, key=None, now=None, epoch=None):
    """Only categorical facts. Diagnostics must never turn a successful send into a retry."""
    try:
        key = key or route.scope()
        now = time.time() if now is None else now
        with closing(route._open(timeout=.05)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prefs, current = route._prefs(db, key)
            if not prefs["record"] or (epoch is not None and current != epoch):
                return
            if outcome in ("skipped", "deferred"):
                prev = db.execute("SELECT outcome,cause,at FROM actions WHERE scope=? AND action=? "
                                  "ORDER BY at DESC,rowid DESC LIMIT 1", (key, action)).fetchone()
                if prev and prev[:2] == (outcome, cause) and now - prev[2] < 3600:
                    return
            db.execute("INSERT INTO actions VALUES(?,?,?,?,?)", (key, now, action, outcome, cause))
            db.execute("DELETE FROM actions WHERE rowid IN (SELECT rowid FROM actions WHERE scope=? "
                       "ORDER BY at DESC,rowid DESC LIMIT -1 OFFSET 120)", (key,))
    except (OSError, sqlite3.Error, ValueError, TypeError):
        pass


def heartbeat(plugin, proactive=None):
    """Panel-only lease. Never restore an interrupted in-flight request as active."""
    if proactive is not None:
        plugin._auto_contact = bool(proactive)
    try:
        with closing(route._open(timeout=.05)) as db, db:
            db.execute("INSERT OR REPLACE INTO activity VALUES(?,?,?,?,?)",
                       (route.scope(), time.time(), bool(getattr(plugin, "_dialogues", 0)),
                        plugin._energy_layer_enabled(), getattr(plugin, "_auto_contact", None)))
    except (OSError, sqlite3.Error, ValueError, TypeError):
        pass


@contextmanager
def dialogue(plugin, owner):
    if not owner:
        yield
        return
    plugin._incoming_at = time.time()
    plugin._dialogues = getattr(plugin, "_dialogues", 0) + 1
    try:
        heartbeat(plugin)
        yield
    finally:
        plugin._dialogues -= 1
        heartbeat(plugin)


def body(enabled, now):
    return (cycle._now_mode(now) or "unknown") if enabled else "disabled"


def wake(db, owner, now, last_input=0):
    if not cycle.settings().get("wake_greeting_enabled", True):
        return "disabled"
    row = contact.read(owner)
    return cycle.wake_status(db, now, owner, last_input=max(last_input, row.get("seen", 0)),
                             last_out=row.get("last_out", 0))


def conflict(mode, active, last_input, started=None):
    if mode in ("asleep", "unknown"):
        return mode
    if active:
        return "dialogue"
    if started is not None and last_input > started:
        return "incoming"
    return ""


def contact_block(plugin, owner, action, now, started=None):
    enabled = plugin._energy_layer_enabled()
    latest = plugin._last_owner_input()
    block = conflict(body(enabled, now), getattr(plugin, "_dialogues", 0)
                     or getattr(plugin, "_contact_pending", 0), latest, started)
    if block:
        return block
    db = plugin.store.db_path
    if action in ("sleep", "wake") and not enabled:
        return "disabled"
    if action == "sleep" and (not cycle.settings().get("sleep_greeting_enabled", True)
                              or not cycle.want_sleep_greeting(db, now)):
        return "expired"
    if enabled and action != "sleep":
        state = wake(db, owner, now, latest)
        if action == "wake" and state != "ready":
            return state
        if action != "wake":
            reserved = opening_block(db, state, now)
            if reserved:
                return reserved
    return pause(owner, action, now, latest, started)


def opening_block(db, state, now):
    if state in ("waiting", "ready"):
        return "reserved"
    if state == "declined":
        decision = cycle._last(db, "wake_declined")
        if decision and now - decision["at"] < cycle.WAKE_WINDOW:
            return "declined"
    return ""


def pause(owner, action, now, latest=0, started=None):
    gap = max(60, float(cycle.settings().get("poke_min_gap_minutes") or 60) * 60)
    if not contact.permits(owner, action, now, latest, False, gap, started=started):
        return contact.mode_of(owner, now) or "cooldown"
    return ""


class Automatic:
    """Per scheduler run. Manual tool calls never enter this context."""
    def __init__(self, plugin):
        self.plugin = plugin
        self.started = time.time()
        self.key = route.scope()

    def allowed(self, action):
        p = self.plugin
        reason = conflict(body(p._energy_layer_enabled(), time.time()),
                          getattr(p, "_dialogues", 0), getattr(p, "_incoming_at", 0), self.started)
        if not p._bool("enabled", True) or self.key != route.scope():
            reason = "changed"
        if reason:
            self.note(action, "deferred", reason)
        return not reason

    def note(self, action, outcome, cause=""):
        log(action, outcome, cause, key=self.key)


def snapshot(key, owner, db_path, now):
    with closing(route._open()) as db:
        db.row_factory = sqlite3.Row
        recording = route._prefs(db, key)[0]["record"]
        events = [dict(r) for r in db.execute(
            "SELECT at,action,outcome,cause FROM actions WHERE scope=? ORDER BY at DESC,rowid DESC LIMIT 120",
            (key,))] if recording else []
        lease = db.execute("SELECT * FROM activity WHERE scope=?", (key,)).fetchone()
    fresh = bool(lease and 0 <= now - lease["at"] <= 180)
    active = bool(fresh and lease["active"])
    mode = body(lease["energy"], now) if fresh else "unknown"
    latest = cycle._last(db_path, cycle.SLEEP if mode == "asleep" else cycle.WAKE) if db_path.is_file() else None
    since = latest["at"] if latest and latest["note"] != "baseline" and mode not in ("disabled", "unknown") else None
    row = contact.read(owner)
    state = wake(db_path, owner, now) if mode not in ("disabled", "unknown", "asleep") else mode
    action = "wake" if state in ("ready", "waiting") else "ordinary"
    block = conflict(mode, active, 0)
    if not block:
        if not lease["proactive"]:
            block = "disabled" if lease["proactive"] is not None else "unknown"
        elif state == "waiting":
            block = "waiting"
        else:
            block = (opening_block(db_path, state, now) if action != "wake" else "") or pause(owner, action, now)
    return dict(scope=key, at=now, recording=recording, actions=events, mode=mode, since=since,
                active=active, wake=state, pause=contact.mode_of(owner, now), block=block,
                last_in=row.get("seen"), last_out=row.get("last_out"), kind=row.get("last_kind"))
