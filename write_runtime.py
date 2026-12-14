"""Single write entry for automatic, explicit and imported memories."""

from __future__ import annotations


def record(store, text, **kwargs):
    """Persist one memory through the same storage contract.

    The caller still owns extraction and evidence; this boundary only makes
    every path use the same ``MemoryStore.add`` entry.
    """
    return store.add(text, **kwargs)
