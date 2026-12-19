"""Measure auxiliary model requests without changing their execution or budgets."""

from __future__ import annotations

import json
import threading
import tempfile
from astrbot.api import logger
import time
from datetime import datetime, timedelta, timezone

try:
    from . import paths as _paths
except ImportError:
    import paths as _paths
LOG = _paths.PLUGIN_DATA_DIR / "judge_usage.jsonl"
TZ = timezone(timedelta(hours=8))


def _usage_counts(response):
    """Read returned usage without counting cached input tokens twice.

    Args:
        response: Provider response or raw usage dictionary.

    Returns:
        Valid input/output/total counters, or None when unavailable.
    """
    raw = getattr(response, "raw_completion", None)
    candidates = [
        raw.get("usage") if isinstance(raw, dict) else getattr(raw, "usage", None),
        getattr(response, "usage", None),
        response if isinstance(response, dict) else None,
    ]
    for usage in candidates:
        if usage is None:
            continue
        if isinstance(usage, dict):
            values = [
                usage.get(k)
                for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            ]
        elif hasattr(usage, "prompt_tokens"):
            values = [
                getattr(usage, k, None)
                for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            ]
        else:
            values = [getattr(usage, k, None) for k in ("input", "output", "total")]
        if (
            all(type(v) is int and v >= 0 for v in values)
            and values[2] == values[0] + values[1]
            and (
                values[2] > 0
                or isinstance(usage, dict)
                or hasattr(usage, "prompt_tokens")
            )
        ):
            return dict(
                zip(("prompt_tokens", "completion_tokens", "total_tokens"), values)
            )
    return None


_composition_lock = threading.Lock()


def save_composition(target, sample, response=None):
    """Attach a receipt only to the matching attempt, even for out-of-order replies."""
    import os

    if response is not None:
        counts = _usage_counts(response)
        if counts and counts["prompt_tokens"]:
            sample = dict(sample, reply_usage=counts)
        elif not sample.get("tool_schema_chars"):
            return
    with _composition_lock:
        if target.exists():
            try:
                latest = json.loads(target.read_text(encoding="utf-8"))
            except ValueError:
                latest = {}
            if not isinstance(latest, dict):
                latest = {}
            if response is None:
                if float(latest.get("at") or 0) > sample["at"]:
                    return
            elif latest.get("attempt_id") != sample["attempt_id"]:
                return
        elif response is not None:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            tmp.write(json.dumps(sample).encode("utf-8"))
        try:
            os.replace(tmp.name, target)
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)


def record(
    kind: str,
    prompt_chars: int,
    output_chars: int = 0,
    *,
    response=None,
    outcome="estimated",
) -> None:
    """Append one attempt, separating provider counters from text estimates.

    Args:
        kind: User-facing auxiliary purpose.
        prompt_chars: Full system, context and current prompt character count.
        output_chars: Returned output character count, when available.
        response: Provider response carrying actual usage, if supplied.
        outcome: Completion state, without provider error details or credentials.
    """
    usage = _usage_counts(response)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "version": 2,
            "at": time.time(),
            "kind": str(kind or "")[:30],
            "input_chars": max(0, int(prompt_chars or 0)),
            "output_chars": max(0, int(output_chars or 0)),
            "outcome": outcome,
            "usage": usage,
            "tokens_source": "actual" if usage is not None else "text_estimate",
        }
        row["chars"] = row["input_chars"] + row["output_chars"]
        with LOG.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        logger.warning("Auxiliary request usage could not be recorded")


async def measured_chat(provider, kind, **kwargs):
    """Measure one existing provider call without adding any model request.

    Args:
        provider: Existing configured provider.
        kind: User-facing auxiliary category.
        **kwargs: Original provider arguments, forwarded unchanged.

    Returns:
        The original provider response.

    Raises:
        BaseException: The original provider failure or cancellation, unchanged.
    """
    chars = len(str(kwargs.get("system_prompt") or "")) + len(
        str(kwargs.get("prompt") or "")
    )
    for message in kwargs.get("contexts") or []:
        content = message.get("content", "")
        chars += (
            len(content)
            if isinstance(content, str)
            else len(json.dumps(content, ensure_ascii=False))
        )
    tools = kwargs.get("func_tool")
    if tools is not None and callable(
        getattr(tools, "get_func_desc_openai_style", None)
    ):
        chars += len(json.dumps(tools.get_func_desc_openai_style(), ensure_ascii=False))
    try:
        response = await provider.text_chat(**kwargs)
    except BaseException:
        record(kind, chars, outcome="no_response_counters")
        raise
    output_chars = len(str(getattr(response, "completion_text", "") or ""))
    names = getattr(response, "tools_call_name", None)
    arguments = getattr(response, "tools_call_args", None)
    if names or arguments:
        output_chars += len(
            json.dumps({"names": names, "arguments": arguments}, ensure_ascii=False)
        )
    raw = getattr(response, "raw_completion", None)
    choices = (
        raw.get("choices", []) if isinstance(raw, dict) else getattr(raw, "choices", [])
    )
    if choices:
        first = choices[0]
        message = (
            first.get("message")
            if isinstance(first, dict)
            else getattr(first, "message", None)
        )
        reasoning = (
            message.get("reasoning_content")
            if isinstance(message, dict)
            else getattr(message, "reasoning_content", None)
        )
        output_chars += len(str(reasoning or ""))
    record(
        kind,
        chars,
        output_chars,
        response=_usage_counts(response),
        outcome="returned",
    )
    return response


def today(now: float | None = None) -> dict:
    """Summarize returned counters and estimates separately, preserving old records.

    Args:
        now: Optional epoch clock; accounting dates use Shanghai time.

    Returns:
        Compatible totals and per-purpose rows; old character records remain estimates.
    """
    stamp = time.time() if now is None else float(now)
    day = datetime.fromtimestamp(stamp, TZ).date().isoformat()
    items = {}
    available = True
    try:
        with LOG.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                    if (
                        not isinstance(row, dict)
                        or datetime.fromtimestamp(float(row.get("at") or 0), TZ)
                        .date()
                        .isoformat()
                        != day
                    ):
                        continue
                    count = max(0, int(row.get("chars") or 0))
                except (ValueError, TypeError, OverflowError, OSError):
                    continue
                kind = str(row.get("kind") or "辅助判断")
                item = items.setdefault(
                    kind,
                    {
                        "kind": kind,
                        "calls": 0,
                        "chars": 0,
                        "known_tokens": 0,
                        "estimated_tokens": 0,
                        "known_calls": 0,
                        "estimated_calls": 0,
                    },
                )
                item["calls"] += 1
                item["chars"] += count
                usage = _usage_counts(row.get("usage"))
                if usage is None:
                    item["estimated_calls"] += 1
                    item["estimated_tokens"] += int(count * 0.59)
                else:
                    item["known_calls"] += 1
                    item["known_tokens"] += usage["total_tokens"]
    except FileNotFoundError:
        pass
    except OSError:
        available = False
    values = list(items.values())
    result = {
        key: sum(row[key] for row in values)
        for key in (
            "calls",
            "chars",
            "known_tokens",
            "estimated_tokens",
            "known_calls",
            "estimated_calls",
        )
    }
    result.update(
        {
            "day": day,
            "available": available,
            "items": values,
            "kinds": {row["kind"]: row["calls"] for row in values},
        }
    )
    result["tokens"] = result["known_tokens"] + result["estimated_tokens"]
    result["tokens_source"] = (
        "mixed"
        if result["known_calls"] and result["estimated_calls"]
        else "actual"
        if result["known_calls"]
        else "estimate"
    )
    return result
