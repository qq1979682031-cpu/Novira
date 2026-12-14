"""Read-only persona-load observation; stores hashes, never prompt text."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


_WRITE_LOCK = threading.Lock()


def expected_persona(db_path, persona_id):
    """Read the expected persona text from the actual persona database."""
    if not persona_id or not Path(db_path).is_file():
        return {"status": "unknown", "reason": "persona_source_unavailable"}
    try:
        with closing(
            sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
        ) as con:
            row = con.execute(
                "SELECT system_prompt FROM personas WHERE persona_id=?",
                (str(persona_id),),
            ).fetchone()
    except (sqlite3.Error, OSError) as exc:
        return {
            "status": "unknown",
            "persona_id": str(persona_id),
            "reason": "persona_source_read_error",
            "error_type": type(exc).__name__,
        }
    if not row or not str(row[0] or "").strip():
        return {"status": "unknown", "reason": "persona_not_found"}
    text = str(row[0])
    return {
        "status": "known",
        "persona_id": str(persona_id),
        "chars": len(text),
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "text": text,
    }


def observe_persona(system_prompt, expected, stage="on_llm_request"):
    """Compare loaded system prompt to expected persona without storing text."""
    actual = str(system_prompt or "")
    result = {
        "stage": stage,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "persona_id": expected.get("persona_id") if expected else None,
        "expected_chars": expected.get("chars") if expected else None,
        "expected_sha256": expected.get("sha256") if expected else None,
        "actual_chars": len(actual),
        "actual_sha256": hashlib.sha256(actual.encode("utf-8")).hexdigest(),
        "normalization": "strip_outer_whitespace_only",
        "contains_expected": None,
        "status": "unknown",
    }
    if not expected or expected.get("status") != "known":
        result["reason"] = (expected or {}).get("reason") or "expected_persona_unknown"
        return result
    expected_text = str(expected.get("text") or "").strip()
    # Only a presence check; this does not prove the framework used it.
    result["contains_expected"] = bool(
        expected_text and expected_text in actual.strip()
    )
    result["status"] = "observed"
    return result


def append_probe(path, result):
    """Append one bounded safe record; caller handles OSError."""
    with _WRITE_LOCK:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(result, ensure_ascii=False) + "\n"
        if (
            target.exists()
            and target.stat().st_size + len(line.encode()) > 2 * 1024 * 1024
        ):
            target.replace(target.with_suffix(target.suffix + ".1"))
        with target.open("a", encoding="utf-8") as stream:
            stream.write(line)


def read_probes(path, limit=20):
    target = Path(path)
    items = []
    if target.is_file():
        with target.open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 256 * 1024))
            for line in reversed(stream.read().decode("utf-8", "replace").splitlines()):
                try:
                    item = json.loads(line)
                except (TypeError, ValueError):
                    continue
                if isinstance(item, dict):
                    items.append(item)
                if len(items) >= max(1, min(20, int(limit))):
                    break
    return {
        "scope": "persona_load_hook_not_provider_capture",
        "read_only": True,
        "items": items,
    }
