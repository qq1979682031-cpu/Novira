"""Persist session counters, cool-downs and daily delivery totals locally."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULT_PATH = Path(__import__("paths").PLUGIN_DATA_DIR) / "proactive_shadow_state.json"


class ShadowState:
    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else DEFAULT_PATH
        self.sessions: dict[str, dict[str, Any]] = {}
        self.global_state: dict[str, Any] = {}
        self._loaded = False

    def load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        sessions = raw.get("sessions") or {}
        if isinstance(sessions, dict):
            self.sessions = {str(k): dict(v) for k, v in sessions.items() if isinstance(v, dict)}
        glob = raw.get("global") or {}
        if isinstance(glob, dict):
            self.global_state = dict(glob)

    def session(self, session_id: str) -> dict[str, Any]:
        self.load()
        return self.sessions.setdefault(str(session_id), {})

    def save(self) -> None:
        payload = {"sessions": self.sessions, "global": self.global_state}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=1)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass


def live_state(config: dict[str, Any] | None = None) -> ShadowState:
    from .config import live_file, load_live_config

    state = ShadowState(live_file(config if config is not None else load_live_config(), "live_state_path"))
    state.load()
    return state


def acknowledge_reply(session_id: str, at: float, config=None) -> int:
    """Clear only a reply to an earlier contact in this exact conversation."""
    state = live_state(config)
    session = state.sessions.get(str(session_id))
    if not session:
        return 0
    missed = int(session.get("unanswered") or 0)
    if missed <= 0 or not at > float(session.get("last_at") or 0):
        return 0
    session["unanswered"] = 0
    state.save()
    return missed


def reconcile_replies(state: ShadowState, now: float) -> None:
    """Repair old split-file counts only with newer user evidence in the same chat."""
    pending = {sid: s for sid, s in state.sessions.items()
               if s.get("unanswered") and s.get("last_at") and not sid.startswith("group:")}
    if not pending:
        return
    from reply.history import History

    history = History()
    history.load()
    changed = False
    for sid, session in pending.items():
        for turn in reversed(history.data.get(sid, [])):
            if turn.get("role") != "user" or turn.get("proactive"):
                continue
            try:
                replied = 0 < float(session["last_at"]) < float(turn.get("at")) <= now
            except (ValueError, TypeError, OverflowError):
                continue
            if replied:
                session["unanswered"] = 0
                changed = True
                break
    if changed:
        state.save()
