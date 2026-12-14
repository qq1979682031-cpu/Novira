"""他说"下一句别回"时，下一条消息不接——只这一次。

他原话："我会跟她说下一句不要回"。
所以这不是写死的作息规则，是当场交代、当场执行。
"""

from __future__ import annotations

import json

import paths

STATE = paths.PLUGIN_DATA_DIR / "skip_next.json"


def is_no_reply_next(text: str, decision=None) -> bool:
    """Validate a next-turn silence command already understood for this message.

    Args:
        text: Current original user message.
        decision: Semantic decision with its exact current source quotation.

    Returns:
        Whether a verified one-shot silence request may be executed.
    """
    decision = decision or {}
    quote = decision.get("command_evidence")
    return (
        decision.get("skip_next") is True
        and isinstance(quote, str)
        and bool(quote.strip())
        and quote in str(text)
    )


def _load() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def mark(db: str, uid: str) -> None:
    data = _load()
    data[str(uid)] = True
    _save(data)


def should_skip(db: str, uid: str) -> bool:
    return bool(_load().get(str(uid)))


def clear(db: str, uid: str) -> None:
    data = _load()
    if str(uid) in data:
        data.pop(str(uid), None)
        _save(data)
