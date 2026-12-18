"""Serve private archive counts without blocking the status endpoint on a full scan."""

import datetime
import logging
import threading
import time


class ArchiveCounts:
    """One in-flight scan. Never reuse a result across accounts, databases or days."""

    def __init__(self, read, ttl=30, wait=0.15):
        self.read = read
        self.ttl = ttl
        self.wait = wait
        self._lock = threading.Lock()
        self._pending = None
        self._last = None

    def _refresh(self, key, ready):
        result = None
        try:
            result = self.read(*key[:3])
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Archive counts unavailable: %s", type(exc).__name__
            )
        finally:
            with self._lock:
                self._last = (key, time.monotonic(), result)
                self._pending = None
                ready.set()

    def get(self, db, owner, bot):
        if not (db and owner and bot):
            return None
        key = (db, owner, bot, datetime.date.today())
        with self._lock:
            last = self._last
            same = last is not None and last[0] == key
            if same and time.monotonic() - last[1] < self.ttl:
                return last[2]
            if self._pending is None:
                ready = threading.Event()
                worker = threading.Thread(
                    target=self._refresh, args=(key, ready), daemon=True
                )
                worker.start()
                self._pending = ready
            ready = self._pending
            if same and last[2] is not None:
                return last[2]
        ready.wait(self.wait)
        with self._lock:
            last = self._last
            return last[2] if last is not None and last[0] == key else None
