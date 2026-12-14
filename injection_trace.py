"""Source-aware request tracing without storing conversation or prompt text."""

import hashlib
import json
import threading
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

_WRITE_LOCK = threading.Lock()


def _part_text(part):
    """Read supported text-part representations without changing their content.

    Args:
        part: Framework object or legacy dictionary text part.

    Returns:
        Original text or an empty string for non-text content.
    """
    return str(
        (part.get("text") if isinstance(part, dict) else getattr(part, "text", ""))
        or ""
    )


def annotate_units(units, store, session):
    """Attach server-derived identities and exact-claim comparison boundaries.

    Args:
        units: Complete candidate context units.
        store: Existing memory store, used read-only here.
        session: Current private session identity.

    Returns:
        Copies with namespaced references, source anchors and comparison metadata.
    """
    out = []
    with closing(
        sqlite3.connect(Path(store.db_path).as_uri() + "?mode=ro", uri=True)
    ) as con:
        con.row_factory = sqlite3.Row
        tables = {
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        for index, unit in enumerate(units):
            item = dict(unit)
            kind, mid = item["kind"], item.get("id")
            domain = "memory" if kind in ("core", "memory") else kind
            item["ref"] = (
                f"{domain}:{mid}"
                if mid is not None
                else f"{domain}:unidentified:{index}"
            )
            item["source_refs"] = []
            item["comparison"] = None
            item["origin_ids"] = []
            if "source_artifacts" in tables:
                item["source_refs"] = sorted(
                    {
                        r[0]
                        for r in con.execute(
                            "SELECT source_key FROM source_artifacts WHERE kind=? AND artifact_id=? AND source_key!=?",
                            (domain, str(mid), ""),
                        )
                    }
                )
            origins = []
            evidence = {}
            if domain == "memory" and "memory_evidence_check" in tables:
                evidence_row = con.execute(
                    "SELECT details FROM memory_evidence_check WHERE memory_id=?",
                    (mid,),
                ).fetchone()
                if evidence_row:
                    try:
                        evidence = json.loads(evidence_row[0])
                        if not isinstance(evidence, dict):
                            evidence = {}
                    except (ValueError, TypeError):
                        item["source_error"] = "invalid_evidence_json"
                    if evidence.get("quote_match") is True and not evidence.get(
                        "issues"
                    ):
                        origins = [
                            o
                            for o in (evidence.get("matches") or [])
                            if isinstance(o, dict)
                            and o.get("exact_match_verified") is True
                        ]
            elif domain == "affect" and "affect_episodes" in tables:
                # Sources explain a tentative reaction; never compare it as a fact claim.
                for episode_id in unit.get("affect_episode_ids", []):
                    row = con.execute(
                        "SELECT sources_json FROM affect_episodes WHERE id=?",
                        (episode_id,),
                    ).fetchone()
                    if row:
                        try:
                            origins.extend(json.loads(row[0]))
                        except (ValueError, TypeError):
                            item["source_error"] = "invalid_affect_sources"
            elif domain in ("experience", "behavior"):
                table = (
                    "shared_experiences"
                    if domain == "experience"
                    else "behavior_corrections"
                )
                if table in tables:
                    payload_row = con.execute(
                        f"SELECT payload FROM {table} WHERE id=?", (mid,)
                    ).fetchone()
                    if payload_row:
                        try:
                            payload = json.loads(payload_row[0])
                            if isinstance(payload, dict):
                                origins = (
                                    payload.get("sources", [])
                                    if domain == "experience"
                                    else [payload.get("source")]
                                )
                        except (ValueError, TypeError):
                            item["source_error"] = "invalid_payload_json"
            for origin in origins if isinstance(origins, list) else []:
                if not isinstance(origin, dict):
                    continue
                message = origin.get("message_id", origin.get("seq"))
                if message is None:
                    continue
                anchor = {
                    k: origin.get(k)
                    for k in (
                        "platform",
                        "source_db",
                        "session_id",
                        "sender_id",
                        "role",
                        "speaker",
                        "occurred_at",
                    )
                }
                anchor["message_id"] = str(message)
                item["origin_ids"].append(
                    {
                        "message_id": str(message),
                        "platform": origin.get("platform") or "unspecified",
                        "role": origin.get("role")
                        or origin.get("speaker")
                        or "unknown",
                        "occurred_at": origin.get("occurred_at"),
                        "source_db_hash": hashlib.sha256(
                            str(origin.get("source_db") or "").encode()
                        ).hexdigest(),
                        "session_hash": hashlib.sha256(
                            str(origin.get("session_id") or "").encode()
                        ).hexdigest(),
                    }
                )
                # Hash the complete coordinate, never a quote or a semantic claim.
                item["source_refs"].append(
                    "origin:"
                    + hashlib.sha256(
                        json.dumps(anchor, sort_keys=True, ensure_ascii=False).encode()
                    ).hexdigest()
                )
            item["source_refs"] = sorted(set(item["source_refs"]))
            if domain == "memory":
                row = con.execute(
                    "SELECT * FROM memories WHERE id=?", (mid,)
                ).fetchone()
                if row:
                    ev = store.eval_of(mid) or {}
                    claim_owner = ev.get("claim_owner") or evidence.get("claim_owner")
                    # Same source alone never equates two conclusions. Every boundary
                    # must agree before identical full claims can share a context slot.
                    item["comparison"] = {
                        "claim": str(row["text"]).strip(),
                        "scope": json.dumps(
                            {
                                "session": session,
                                "recorded_at": row["created_at"],
                                "state": ev.get("state"),
                                "historical": ev.get("state") == "recovered",
                                "expires_at": ev.get("expires_at"),
                                "basis": ev.get("basis"),
                                "window_days": ev.get("window_days"),
                                "source_type": ev.get("source_type"),
                                "owner": claim_owner,
                                "direction": [
                                    ev.get(k)
                                    for k in ("dir_subject", "dir_object", "dir_action")
                                ],
                                "role": "fact",
                            },
                            sort_keys=True,
                            ensure_ascii=False,
                        ),
                    }
            if domain == "memory" and item["comparison"] is not None:
                if ev.get("source_type") != "explicit" or claim_owner not in (
                    "user",
                    "assistant",
                    "shared",
                ):
                    item["comparison"] = None
            item["source_status"] = (
                "source_linked_not_semantic_confirmation"
                if item["source_refs"]
                else "legacy_or_unlinked"
            )
            out.append(item)
    return out


def trace_request(req, packed, request_key, session, query, append):
    """Replace only this request's managed part and bind an ephemeral manifest.

    Args:
        req: Framework request being assembled.
        packed: Actual packing result, including rejected units.
        request_key: Server-bound current message identity.
        session: Current session, hashed before persistence.
        query: Current input, hashed before persistence.
        append: Existing temporary-part append function.

    Returns:
        In-memory request manifest; it is not evidence of provider delivery.
    """
    previous = getattr(req, "_xiaop_injection_trace", None)
    parts = getattr(req, "extra_user_content_parts", []) or []
    old_part = previous.get("_part") if previous else None
    if old_part is not None and any(p is old_part for p in parts):
        if (
            hashlib.sha256(_part_text(old_part).encode()).hexdigest()
            != previous["payload_sha256"]
        ):
            previous["reentry_skipped"] = "managed_part_modified"
            return previous
    if old_part is not None:
        # Identity, not text/marker matching: never remove another plugin's part.
        parts[:] = [p for p in parts if p is not old_part]
    before = list(parts)
    if packed["text"]:
        append(req, packed["text"])
    current = getattr(req, "extra_user_content_parts", []) or []
    added = [p for p in current if not any(p is old for old in before)]
    owned = added[0] if len(added) == 1 else None
    accepted = []
    for unit in packed["accepted"]:
        accepted.append(
            {
                "kind": unit["kind"],
                "id": unit.get("id"),
                "ref": unit.get("ref", f"{unit['kind']}:{unit.get('id')}"),
                "group_ids": unit.get("group_ids", []),
                "source_refs": unit.get("source_refs", []),
                "source_status": unit.get("source_status", "unavailable"),
                "source_error": unit.get("source_error"),
                "origin_ids": unit.get("origin_ids", []),
                "aliases": unit.get("aliases", []),
                "text_sha256": hashlib.sha256(unit["text"].encode()).hexdigest(),
                "chars": len(unit["text"]),
            }
        )
    trace = {
        "trace_id": previous["trace_id"] if previous else uuid.uuid4().hex,
        "request_hash": hashlib.sha256(str(request_key).encode()).hexdigest(),
        "session_hash": hashlib.sha256(str(session).encode()).hexdigest(),
        "query_hash": hashlib.sha256(query.encode()).hexdigest(),
        "accepted": accepted,
        "dropped": packed["dropped"],
        "candidate_count": len(packed["accepted"]) + len(packed["dropped"]),
        "chars": packed["chars"],
        "max_chars": packed["max_chars"],
        "critical_overflow": packed["critical_overflow"],
        "payload_sha256": hashlib.sha256(packed["text"].encode()).hexdigest(),
        "_part": owned,
    }
    setattr(req, "_xiaop_injection_trace", trace)
    return trace


def observe_request(req, path=None):
    """Observe actual managed-part bytes at the caller's framework-hook stage.

    Args:
        req: Same request, possibly changed by later plugins.
        path: Optional bounded JSONL output, outside conversation databases.

    Returns:
        Safe manifest with observed IDs only when the full owned part is intact.
        Modified parts remain unknown; substring presence cannot prove acceptance.
    """
    trace = getattr(req, "_xiaop_injection_trace", None)
    if not trace:
        return None
    parts = getattr(req, "extra_user_content_parts", []) or []
    owned = trace["_part"]
    present = owned is not None and any(p is owned for p in parts)
    text = _part_text(owned) if present else ""
    intact = (
        present and hashlib.sha256(text.encode()).hexdigest() == trace["payload_sha256"]
    )
    status = "intact" if intact else "modified" if present else "missing"
    if not trace["accepted"] and owned is None:
        status = "empty"
    safe = {k: v for k, v in trace.items() if not k.startswith("_")}
    safe.update(
        stage="framework_final_hook_not_provider_capture",
        observed_at=datetime.now(timezone.utc).isoformat(),
        managed_status=status,
        observed_chars=len(text) if intact else 0,
        observed=trace["accepted"] if intact else [],
        untracked_parts=[
            {
                "chars": len(_part_text(p)),
                "sha256": hashlib.sha256(_part_text(p).encode()).hexdigest(),
            }
            for p in parts
            if p is not owned
        ],
    )
    if path:
        target = Path(path)
        line = json.dumps(safe, ensure_ascii=False) + "\n"
        with _WRITE_LOCK:
            target.parent.mkdir(parents=True, exist_ok=True)
            if (
                target.exists()
                and target.stat().st_size + len(line.encode()) > 2 * 1024 * 1024
            ):
                target.replace(target.with_suffix(target.suffix + ".1"))
            with target.open("a", encoding="utf8") as stream:
                stream.write(line)
    return safe


def read_traces(path, limit=10):
    """Read bounded safe trace records without initializing files or databases.

    Args:
        path: Runtime JSONL path, not chosen from client input.
        limit: Number of latest observations, clamped to twenty.

    Returns:
        Recent observations in reverse order and their observation scope.
    """
    target = Path(path)
    records = []
    if target.is_file():
        with target.open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 256 * 1024))
            lines = stream.read().decode("utf8", errors="replace").splitlines()
        for line in reversed(lines):
            try:
                record = json.loads(line)
            except (ValueError, TypeError):
                continue
            if (
                isinstance(record, dict)
                and record.get("stage") == "framework_final_hook_not_provider_capture"
            ):
                records.append(record)
            if len(records) >= max(1, min(20, int(limit))):
                break
    return {
        "scope": "memory_managed_context_framework_hook_only",
        "read_only": True,
        "items": records,
    }
