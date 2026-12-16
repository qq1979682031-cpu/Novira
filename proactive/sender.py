"""Record simulated contact decisions without a delivery channel."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
_DATA = Path(__import__("paths").PLUGIN_DATA_DIR)


class ShadowSender:
    def __init__(self, log_path: Path | str | None = None, send_enabled: bool = False) -> None:
        if log_path:
            target = Path(log_path)
            self.log_path = target if target.is_absolute() else _DATA / target
        else:
            self.log_path = _DATA / "proactive_shadow_log.jsonl"
        # Disable delivery regardless of incoming configuration.
        self.send_enabled = bool(send_enabled) and False

    def build(
        self,
        row: dict[str, Any],
        result: dict[str, Any],
        now: float | None = None,
    ) -> dict[str, Any]:
        now = now if now is not None else time.time()
        return {
            "at": int(now),
            "iso": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
            "session_id": str(row.get("session_id") or ""),
            "session_kind": str(row.get("session_kind") or "group"),
            "idle_minutes": round(float(row.get("idle_seconds") or 0) / 60.0, 1),
            "eligible": bool(result.get("eligible")),
            "would_send": bool(result.get("eligible")),
            "reason": str(result.get("reason") or ""),
            "score": result.get("score"),
            "signals": result.get("signals") or [],
            "breakdown": result.get("breakdown") or {},
            "sent": False,
        }

    def record(self, entry: dict[str, Any]) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def send(self, entry: dict[str, Any]) -> dict[str, Any]:
        """Report that delivery is unavailable in simulation mode.

        Args:
            entry: Simulated decision.

        Returns:
            An unsent result associated with the session.
        """
        return {
            "ok": False,
            "sent": False,
            "reason": "shadow-mode: delivery disabled",
            "session_id": entry.get("session_id"),
        }
