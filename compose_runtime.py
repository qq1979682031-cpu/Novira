"""Compose and trace the final memory part for an LLM request."""

from __future__ import annotations

from .injection_trace import annotate_units, trace_request
from .injection_budget import pack_units


def compose_units(req, units, store, session, raw_text, cap, request_key, append):
    """Annotate, pack and bind one request-owned memory part.

    Returns the packing result so callers can log or inspect it.
    """
    annotated = annotate_units(units, store, session)
    packed = pack_units(annotated, cap)
    trace_request(req, packed, request_key, session, raw_text, append)
    return packed
