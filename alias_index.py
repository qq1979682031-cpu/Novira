"""Deterministic tag aliases for future recall; no model calls."""

from __future__ import annotations

try:
    from .recall_entry import SYNONYMS
except ImportError:
    from recall_entry import SYNONYMS


def enrich_tags(tags, text):
    """Add curated aliases that already occur in this memory's text or tags.

    Args:
        tags: Existing tag list or comma-separated string.
        text: Memory text.

    Returns:
        A deduplicated tag list; no new facts are invented.
    """
    if isinstance(tags, str):
        values = [x.strip() for x in tags.replace("，", ",").split(",") if x.strip()]
    elif isinstance(tags, (list, tuple)):
        values = [str(x).strip() for x in tags if str(x).strip()]
    else:
        values = []
    haystack = " ".join(values + [str(text or "")])
    for needle, aliases in SYNONYMS.items():
        if needle not in haystack:
            continue
        for alias in aliases:
            if alias not in values:
                values.append(alias)
    return values[:20]
