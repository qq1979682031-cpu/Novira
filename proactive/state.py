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
            raw = json.loads(self.path.read_text(encoding="utf-8"))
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
