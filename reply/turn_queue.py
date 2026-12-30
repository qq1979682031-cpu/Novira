"""Collect nearby private messages and serialize complete reply turns."""

from __future__ import annotations

import asyncio
import copy
import hashlib
from dataclasses import dataclass, field
from typing import Any


@dataclass
class _Session:
    pending: list = field(default_factory=list)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    task: Any = None
    first: float = 0.0
    last: float = 0.0


class ReadingBatch(list):
    """Transfer only queued plain messages, once, before any dispatch."""
    def __init__(self, events, session, waiters, deadline):
        super().__init__(events)
        self.session = session
        self.waiters = waiters
        self.deadline = deadline
        self.extra = []
        self.stage = ""
        self.locked = False
        self.charged = False
        self.appraised = False

    def revise(self, stage, route=None, media=None):
        if self.stage:
            return True
        if self.locked:
            return False
        if (route or {}).get("calls") or any((media or {}).get(k) for k in
                ("outcomes", "delivery_states", "draw_attempted")) or any(
                ((media or {}).get("receipts") or {}).values()) or (
                (media or {}).get("plan") or {}).get("actions"):
            self.locked = True
            return False
        pending = self.session.pending
        if not pending or self.session.last > self.deadline or len(self) + len(pending) > 64:
            return False
        extra = [e for e, _ in pending]
        ids = set()
        for event in list(self) + extra:
            msg = event.message_obj
            mid = str(getattr(msg, "message_id", "") or "")
            if (not mid or mid in ids or not str(event.message_str or "").strip()
                    or any(type(part).__name__ != "Plain" for part in (getattr(msg, "message", None) or []))):
                return False
            ids.add(mid)
        self.extra = extra
        self.waiters.extend(pending)
        self.session.pending = []
        self.stage = stage
        if route is not None:
            route.update(status="superseded", revised_at=stage)
        return True


class ReadingQueue:
    """Keep original event lifetimes open until their one shared turn finishes."""

    def __init__(self, quiet_seconds=8.0, max_seconds=15.0):
        """Initialize one queue per plugin instance.

        Args:
            quiet_seconds: Pause after the latest admitted message.
            max_seconds: Maximum reading window before starting a reply.
        """
        self.quiet_seconds = max(0.0, float(quiet_seconds))
        self.max_seconds = max(self.quiet_seconds, float(max_seconds))
        self.sessions = {}

    async def submit(self, key, event, process):
        """Join this session's next turn without cancelling earlier tool actions.

        Args:
            key: Actual transport/session/sender coordinates.
            event: Original framework event, retained until processing completes.
            process: Async callback receiving ordered original events.

        Returns:
            The processing callback's result for this event's batch.
        """
        loop = asyncio.get_running_loop()
        state = self.sessions.setdefault(key, _Session())
        if not state.pending:
            state.first = loop.time()
        state.last = loop.time()
        future = loop.create_future()
        state.pending.append((event, future))
        state.changed.set()
        if state.task is None:
            state.task = asyncio.create_task(self._run(key, state, process))
        return await asyncio.shield(future)

    async def _run(self, key, state, process):
        """Drain one session in order while other sessions remain independent.

        Args:
            key: Session coordinate.
            state: Pending events and reading timestamps.
            process: Callback covering generation, tools and every send bubble.
        """
        current = []
        try:
            loop = asyncio.get_running_loop()
            while state.pending:
                while True:
                    state.changed.clear()
                    deadline = min(
                        state.first + self.max_seconds, state.last + self.quiet_seconds
                    )
                    wait = deadline - loop.time()
                    if wait <= 0 or len(state.pending) >= 64:
                        break
                    try:
                        await asyncio.wait_for(state.changed.wait(), timeout=wait)
                    except TimeoutError:
                        break
                if self.quiet_seconds == 0:
                    current, state.pending = state.pending[:1], state.pending[1:]
                else:
                    current, state.pending = state.pending, []
                try:
                    events = [event for event, _ in current]
                    events.sort(
                        key=lambda e: float(getattr(e.message_obj, "timestamp", 0) or 0)
                    )
                    if self.quiet_seconds > 0:
                        events = ReadingBatch(events, state, current, state.first + self.max_seconds)
                    result = await process(events)
                except Exception as exc:  # noqa: BLE001 - Release every waiter and continue draining.
                    for _, future in current:
                        if not future.done():
                            future.set_exception(exc)
                else:
                    for _, future in current:
                        if not future.done():
                            future.set_result(result)
                current = []
        finally:
            for _, future in current + state.pending:
                if not future.done():
                    future.cancel()
            if self.sessions.get(key) is state:
                del self.sessions[key]

    async def close(self):
        """Cancel and join pending workers before plugin reload.

        Returns:
            None after all owned workers have released their waiters.
        """
        states = list(self.sessions.values())
        tasks = [
            state.task for state in self.sessions.values() if state.task is not None
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for state in states:
            for _, future in state.pending:
                if not future.done():
                    future.cancel()
        self.sessions.clear()


def combine(events):
    """Make a processing copy while retaining separate original source identities.

    Args:
        events: Admitted original events from the same private conversation.

    Returns:
        The unchanged event for a singleton, or a copy with all text/components.
    """
    if len(events) == 1:
        return events[0]
    merged = copy.copy(events[0])
    merged.message_obj = copy.copy(events[0].message_obj)
    merged.message_obj.message = [
        component
        for event in events
        for component in (getattr(event.message_obj, "message", None) or [])
    ]
    merged.message_str = "\n".join(
        str(event.message_str).strip()
        for event in events
        if str(event.message_str or "").strip()
    )
    coordinates = [
        str(getattr(event.message_obj, "message_id", "") or "") for event in events
    ]
    merged.message_obj.message_id = (
        "batch:" + hashlib.sha256("\0".join(coordinates).encode()).hexdigest()[:24]
    )
    merged._xiaop_batch_events = tuple(events)
    if hasattr(merged, "_extras"):
        merged._extras = dict(merged._extras)
    return merged
