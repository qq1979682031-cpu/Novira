"""Shared daily token reservations for memory jobs, not account billing."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
PURPOSES = {"extract", "learning", "repair", "story"}


class ModelBudget:
    """Reserve and reconcile requests without retaining prompts or credentials."""

    def __init__(self, path, daily_tokens, daily_calls, purpose_calls=None):
        self.path = str(path)
        self.daily_tokens = int(daily_tokens)
        self.daily_calls = int(daily_calls)
        self.purpose_calls = purpose_calls or {}
        if self.daily_tokens < 0 or self.daily_calls < 0:
            raise ValueError("negative_budget")
        with closing(sqlite3.connect(self.path)) as con, con:
            con.execute("""CREATE TABLE IF NOT EXISTS memory_model_budget(
                request_key TEXT PRIMARY KEY, day TEXT NOT NULL,
                purpose TEXT NOT NULL, input_estimate INTEGER NOT NULL,
                output_limit INTEGER NOT NULL, reserved INTEGER NOT NULL,
                state TEXT NOT NULL, actual INTEGER, usage_json TEXT,
                reason TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")

    def reserve(self, key, purpose, input_estimate, output_limit, now=None):
        """Atomically reserve a complete request before network activity.

        Args:
            key: Stable server task/version/attempt key, not a model supplied ID.
            purpose: extract, learning, repair or explicit story generation.
            input_estimate: Complete request input token estimate from caller.
            output_limit: Enforced provider output limit.
            now: Optional aware clock for deterministic tests.

        Returns:
            Allowed, blocked or existing receipt. An existing key never authorizes
            another send, including after unknown usage or a day boundary.
        """
        with closing(sqlite3.connect(self.path, timeout=10)) as con, con:
            con.execute("BEGIN IMMEDIATE")
            return self.reserve_in_transaction(
                con, key, purpose, input_estimate, output_limit, now
            )

    def mark_sent(self, key):
        """Mark possible transmission immediately before calling transport.

        Args:
            key: Granted reservation key.

        Raises:
            ValueError: Missing, repeated or otherwise ineligible transition.
        """
        with closing(sqlite3.connect(self.path)) as con, con:
            changed = con.execute(
                "UPDATE memory_model_budget SET state='sent',updated_at=? WHERE request_key=? AND state='reserved'",
                (datetime.now(TZ).isoformat(), key),
            ).rowcount
            if changed != 1:
                raise ValueError("request_not_reserved")

    def release_unsent(self, key, reason):
        """Release only a reservation known not to have reached transport.

        Args:
            key: Reservation still in reserved state.
            reason: Server evidence of cancellation before transmission.

        Raises:
            ValueError: Empty reason or request may already have been sent.
        """
        if not reason:
            raise ValueError("unsent_reason_required")
        with closing(sqlite3.connect(self.path)) as con, con:
            changed = con.execute(
                "UPDATE memory_model_budget SET state='released',reason=?,updated_at=? WHERE request_key=? AND state='reserved'",
                (reason, datetime.now(TZ).isoformat(), key),
            ).rowcount
            if changed != 1:
                raise ValueError("cannot_release_possible_transmission")

    def settle(self, key, usage=None, reason=""):
        """Settle actual usage or retain unknown reservation on its original day.

        Args:
            key: Possibly transmitted request.
            usage: Provider token counters; cached prompt counts are subsets.
            reason: Transport or usage parsing outcome, without secrets.

        Returns:
            Settled or unknown status. Late usage updates the original row once.
        """
        valid = isinstance(usage, dict) and all(
            type(usage.get(k)) is int and usage[k] >= 0
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        )
        valid = (
            valid
            and usage["total_tokens"]
            == usage["prompt_tokens"] + usage["completion_tokens"]
        )
        with closing(sqlite3.connect(self.path)) as con, con:
            con.row_factory = sqlite3.Row
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                "SELECT * FROM memory_model_budget WHERE request_key=?", (key,)
            ).fetchone()
            if not row or row["state"] not in ("sent", "unknown", "settled"):
                raise ValueError("request_not_transmitted")
            if row["state"] == "settled":
                if valid and usage["total_tokens"] != row["actual"]:
                    raise ValueError("conflicting_usage")
                return "settled"
            state = "settled" if valid else "unknown"
            counters = (
                {
                    k: usage[k]
                    for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                }
                if valid
                else None
            )
            con.execute(
                "UPDATE memory_model_budget SET state=?,actual=?,usage_json=?,reason=?,updated_at=? WHERE request_key=?",
                (
                    state,
                    usage["total_tokens"] if valid else None,
                    json.dumps(counters) if valid else None,
                    reason or ("" if valid else "usage_unknown"),
                    datetime.now(TZ).isoformat(),
                    key,
                ),
            )
            return state

    def summary(self, day=None):
        """Read per-purpose known usage and conservative unknown/held amounts.

        Args:
            day: Shanghai accounting date; defaults to today.

        Returns:
            Purpose rows; actual usage is never conflated with estimates.
        """
        day = day or datetime.now(TZ).date().isoformat()
        with closing(sqlite3.connect(self.path)) as con, con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                """SELECT purpose,COUNT(*) records,
                SUM(CASE WHEN state='settled' THEN actual ELSE 0 END) known_tokens,
                SUM(CASE WHEN state='unknown' THEN reserved ELSE 0 END) unknown_reserved,
                SUM(CASE WHEN state IN ('reserved','sent') THEN reserved ELSE 0 END) in_flight_reserved,
                SUM(CASE WHEN state!='released' THEN 1 ELSE 0 END) counted_calls
                FROM memory_model_budget WHERE day=? GROUP BY purpose""",
                (day,),
            ).fetchall()
        return {
            "day": day,
            "daily_token_limit": self.daily_tokens,
            "daily_call_limit": self.daily_calls,
            "purposes": [dict(row) for row in rows],
        }

    def reserve_in_transaction(
        self, con, key, purpose, input_estimate, output_limit, now=None
    ):
        """Reserve using an already locked caller transaction; never commits it."""
        if not con.in_transaction:
            raise ValueError("caller_transaction_required")
        if not isinstance(key, str) or not key or purpose not in PURPOSES:
            raise ValueError("invalid_request_identity")
        if any(type(v) is not int or v < 0 for v in (input_estimate, output_limit)):
            raise ValueError("invalid_token_estimate")
        now = (now or datetime.now(TZ)).astimezone(TZ)
        stamp, day = now.isoformat(), now.date().isoformat()
        amount = input_estimate + output_limit
        con.row_factory = sqlite3.Row
        old = con.execute(
            "SELECT * FROM memory_model_budget WHERE request_key=?", (key,)
        ).fetchone()
        if old:
            if (old["purpose"], old["input_estimate"], old["output_limit"]) != (
                purpose,
                input_estimate,
                output_limit,
            ):
                raise ValueError("request_key_payload_changed")
            return {
                "allowed": False,
                "reason": "existing_request",
                "state": old["state"],
                "day": old["day"],
            }
        total = con.execute(
            """SELECT COALESCE(SUM(CASE WHEN state='settled' THEN actual
            WHEN state='released' THEN 0 ELSE reserved END),0),
            SUM(CASE WHEN state!='released' THEN 1 ELSE 0 END)
            FROM memory_model_budget WHERE day=?""",
            (day,),
        ).fetchone()
        count = con.execute(
            "SELECT COUNT(*) FROM memory_model_budget WHERE day=? AND purpose=? AND state!='released'",
            (day, purpose),
        ).fetchone()[0]
        reason = ""
        if self.daily_tokens == 0 or self.daily_calls == 0:
            reason = "budget_configured_zero"
        elif amount > self.daily_tokens:
            reason = "request_exceeds_daily_limit"
        elif total[0] + amount > self.daily_tokens:
            reason = "token_budget_exhausted"
        elif int(total[1] or 0) >= self.daily_calls:
            reason = "call_budget_exhausted"
        elif count >= self.purpose_calls.get(purpose, self.daily_calls):
            reason = "purpose_call_budget_exhausted"
        if reason:
            midnight = datetime.combine(
                now.date() + timedelta(days=1), datetime.min.time(), TZ
            )
            return {
                "allowed": False,
                "state": "waiting_budget",
                "reason": reason,
                "next_eligible_at": None
                if reason in ("budget_configured_zero", "request_exceeds_daily_limit")
                else midnight.isoformat(),
            }
        con.execute(
            "INSERT INTO memory_model_budget VALUES(?,?,?,?,?,?,'reserved',NULL,NULL,NULL,?,?)",
            (key, day, purpose, input_estimate, output_limit, amount, stamp, stamp),
        )
        return {
            "allowed": True,
            "state": "reserved",
            "reserved": amount,
            "day": day,
        }

    def existing_reservation(self, key, purpose, input_estimate, output_limit):
        """Check a caller-held grant without charging a second reservation.

        Args:
            key: Persisted request identity returned by atomic job admission.
            purpose: Server selected billing purpose.
            input_estimate: Prepared request's original estimate.
            output_limit: Prepared request's original output limit.

        Returns:
            Allowed only while the matching reservation has not been sent.
        """
        with closing(sqlite3.connect(self.path)) as con:
            con.row_factory = sqlite3.Row
            row = con.execute(
                "SELECT * FROM memory_model_budget WHERE request_key=?", (key,)
            ).fetchone()
            if (
                row
                and row["state"] == "reserved"
                and (row["purpose"], row["input_estimate"], row["output_limit"])
                == (purpose, input_estimate, output_limit)
            ):
                return {
                    "allowed": True,
                    "state": "reserved",
                    "day": row["day"],
                    "reserved": row["reserved"],
                }
            return {
                "allowed": False,
                "reason": "held_reservation_not_available",
                "state": row["state"] if row else "missing",
            }
