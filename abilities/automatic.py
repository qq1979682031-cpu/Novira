"""Scope state checks to scheduled jobs, including retries inside the QQ adapter."""
from contextvars import ContextVar

current = ContextVar("novira_automatic", default=None)


def allowed(action):
    guard = current.get()
    return guard is None or guard.allowed(action)


def note(action, outcome, cause=""):
    guard = current.get()
    if guard is not None:
        guard.note(action, outcome, cause)
