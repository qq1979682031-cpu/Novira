"""Understand interaction requests while composing replies, without user scorekeeping."""

import hashlib
import json
import sqlite3
from contextlib import closing


def identity_key(account, persona_id, persona_text):
    """Return the account and exact persona namespace for interaction learning.

    Args:
        account: Verified current owner account.
        persona_id: Current persona identifier.
        persona_text: Full current persona, so edits invalidate old understanding.

    Returns:
        A stable digest without storing persona text in the identity column.
    """
    return hashlib.sha256(
        json.dumps([account, persona_id, persona_text], ensure_ascii=False).encode()
    ).hexdigest()


def context(db, *, owner, scope, identity, selected_ids=None):
    """Read all active requests and their current, persona-scoped understanding.

    Args:
        db: This installation's memory database.
        owner: Existing rule-owner namespace.
        scope: Verified conversation scope.
        identity: Current account and full-persona fingerprint.

    Returns:
        Immutable request snapshots and a generation prompt, without writing data.
    """
    with closing(sqlite3.connect(db, timeout=5)) as con:
        con.row_factory = sqlite3.Row
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE name='behavior_corrections'"
        ).fetchone():
            return {
                "rules": [],
                "prompt": "",
                "identity": identity,
                "owner": owner,
                "scope": scope,
            }
        rows = con.execute(
            "SELECT id,payload FROM behavior_corrections WHERE owner=? AND scope=? AND state='active' ORDER BY id",
            (owner, scope),
        ).fetchall()
        notes = {}
        if con.execute(
            "SELECT 1 FROM sqlite_master WHERE name='behavior_understandings'"
        ).fetchone():
            notes = {
                r["correction_id"]: dict(r)
                for r in con.execute(
                    "SELECT * FROM behavior_understandings WHERE identity=?",
                    (identity,),
                )
            }
    rules = []
    for row in rows:
        payload = json.loads(row["payload"])
        fingerprint = hashlib.sha256(row["payload"].encode()).hexdigest()
        note = notes.get(row["id"], {})
        rules.append(
            {
                "id": row["id"],
                "payload": payload,
                "fingerprint": fingerprint,
                "understanding": note.get("guidance", "")
                if note.get("fingerprint") == fingerprint
                else "",
            }
        )
    selected = [r for r in rules if selected_ids is None or r["id"] in selected_ids][:2]
    prompt = ""
    if selected:
        prompt = "【相处要求】\n" + "\n".join(
            "要求："
            + str(r["payload"].get("desired_change") or "").replace("\n", " ")[:60]
            + "；适用："
            + str(r["payload"].get("applies_when") or "").replace("\n", " ")[:40]
            for r in selected
        )
    return {
        "rules": rules,
        "prompt": prompt,
        "identity": identity,
        "owner": owner,
        "scope": scope,
    }
