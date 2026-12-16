"""Plan message boundaries and inter-message delays without performing I/O."""

from __future__ import annotations

import random
import re

_EMOJI_RE = re.compile(
    "["
    "\U0001f300-\U0001faff"
    "\U0001f000-\U0001f2ff"
    "\U00002600-\U000027bf"
    "\U0001f1e6-\U0001f1ff"
    "\U0000fe0f"
    "\U0000200d"
    "\U00002b00-\U00002bff"
    "\U0000fe00-\U0000fe0f"
    "]+",
    flags=re.UNICODE,
)
_KAOMOJI_RE = re.compile(r"[（(][^（）()]{0,12}[ω・∀▽｀´°￣][^（）()]{0,12}[)）]")
_EMPTY_LINES_RE = re.compile(r"\n{2,}")
_MULTI_SPACE_RE = re.compile(r"[ \t\u3000]{2,}")

_SENTENCE_RE = re.compile(r"(?<=[。！？!?…～~])")
_CLAUSE_RE = re.compile(r"(?<=[，,])")
_BLOCK_RE = re.compile(r"(?:\r?\n)+|[;；]")

def _cfg() -> dict:
    import json

    try:
        try:
            from .. import paths as _paths
        except ImportError:
            import paths as _paths
        p = _paths.PLUGIN_DATA_DIR / "reply_config.json"
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


MAX_BUBBLE_CHARS = 60
THINK_BASE = 1.2
THINK_PER_CHAR = 0.02
BUBBLE_BASE = 0.6
BUBBLE_PER_CHAR = 0.09


def _clean_flags():
    """面板「聊天偏好」里那两开关：去 emoji / 去括号颜文字。"""
    try:
        import json

        try:
            from .. import paths as _paths
        except ImportError:
            import paths as _paths

        data = json.loads(
            (_paths.PLUGIN_DATA_DIR / "prompt_config.json").read_text(encoding="utf-8-sig")
        )
        emoji = data.get("clean_emoji", True)
        kaomoji = data.get("clean_kaomoji", False)
        return bool(emoji), bool(kaomoji)
    except Exception:
        return True, False


def clean(text: str) -> str:
    if not text:
        return ""
    _strip_emoji, _strip_kaomoji = _clean_flags()
    result = _EMOJI_RE.sub("", text) if _strip_emoji else text
    if _strip_kaomoji:
        result = _KAOMOJI_RE.sub("", result)
    result = result.replace("\r\n", "\n").replace("\r", "\n")
    result = _EMPTY_LINES_RE.sub("\n", result)
    result = result.replace("\n", " ")
    result = _MULTI_SPACE_RE.sub(" ", result).strip()
    while result and result[-1] in "。｡":
        result = result[:-1].rstrip()
    return result


END_PUNCT = "。！？!?…～~，,、；;：:"


def _glue(left: str, right: str) -> str:
    """合并两句时补个句号，别让「蔫蔫的你呢」这种粘连出来。"""
    if left and left[-1] not in END_PUNCT:
        return left + "。" + right
    return left + right


def _is_exclaim_burst(parts: list[str]) -> bool:
    """Preserve deliberate short exclamation chains like 现在！/去！/睡！/觉！."""
    bare = [_EMOJI_RE.sub("", item).strip() for item in parts]
    return len(bare) >= 3 and all(
        item and len(item) <= 4 and item[-1] in "！!？?…" for item in bare
    )


def _merge_short(parts: list[str]) -> list[str]:
    result: list[str] = []
    for part in parts:
        if result and len(part) < 6:
            result[-1] = _glue(result[-1], part)
        else:
            result.append(part)
    if len(result) > 1 and len(result[0]) < 6:
        result[1] = _glue(result[0], result[1])
        result.pop(0)
    return result


def _split_long(parts: list[str], limit: int = 32) -> list[str]:
    result: list[str] = []
    for part in parts:
        if len(part) <= limit:
            result.append(part)
            continue
        clauses = [item for item in _CLAUSE_RE.split(part) if item.strip()]
        if len(clauses) <= 1:
            result.append(part)
            continue
        buffer = ""
        for clause in clauses:
            if buffer and len(buffer) + len(clause) > limit:
                result.append(buffer.strip())
                buffer = clause
            else:
                buffer += clause
        if buffer.strip():
            result.append(buffer.strip())
    return result


def _join_parts(parts: list[str]) -> str:
    buffer = ""
    for part in parts:
        part = (part or "").strip()
        if not part:
            continue
        if buffer and buffer[-1] not in "。！？!?…～~，,、；;：:":
            buffer += "。"
        buffer += part
    return buffer


def _bucket(groups: list[list[str]], limit: int) -> list[list[str]]:
    limit = max(1, limit)
    if len(groups) <= limit:
        return [list(group) for group in groups]
    total = sum(sum(len(item) for item in group) for group in groups)
    target = total / limit
    buckets: list[list[str]] = []
    current: list[str] = []
    current_len = 0
    remaining = limit
    for group in groups:
        group_len = sum(len(item) for item in group)
        if current and remaining > 1 and current_len + group_len / 2 > target:
            buckets.append(current)
            current = []
            current_len = 0
            remaining -= 1
        current.extend(group)
        current_len += group_len
    if current:
        buckets.append(current)
    return buckets


def _random_regroup(parts: list[str], rng) -> list[str]:
    if len(parts) <= 1:
        return parts
    if rng.random() < 0.2:
        index = rng.randrange(len(parts) - 1)
        merged = parts[index] + parts[index + 1]
        if len(merged) <= 90:
            parts = parts[:index] + [merged] + parts[index + 2 :]
    return parts


def split(text: str, max_bubbles: int = 3, rng=None) -> list[str]:
    rng = rng or random
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= 14 and not _is_exclaim_burst(
        [item.strip() for item in _SENTENCE_RE.split(text) if item.strip()]
    ):
        return [clean(text)]

    groups: list[list[str]] = []
    has_burst = False
    for block in _BLOCK_RE.split(text):
        block = block.strip()
        if not block:
            continue
        pieces = [item.strip() for item in _SENTENCE_RE.split(block) if item.strip()]
        burst = _is_exclaim_burst(pieces)
        has_burst = has_burst or burst
        if not burst:
            pieces = _merge_short(pieces)
        pieces = _split_long(pieces)
        if not burst:
            pieces = _merge_short(pieces)
        if pieces:
            if burst:
                groups.extend([piece] for piece in pieces)
            else:
                groups.append(pieces)
    if not groups:
        return [clean(text)]

    parts = [_join_parts(bucket) for bucket in _bucket(groups, max_bubbles)]
    if not has_burst:
        parts = _random_regroup(parts, rng)
    if len(parts) > max_bubbles:
        parts = parts[: max_bubbles - 1] + [_join_parts(parts[max_bubbles - 1 :])]

    cleaned = [clean(part) for part in parts]
    cleaned = [item for item in cleaned if item]
    # 单条别太长：超过 60 字，按句末标点再切一次（允许超过条数上限，宁可多发一条）
    final: list[str] = []
    for item in cleaned:
        if len(item) <= MAX_BUBBLE_CHARS:
            final.append(item)
            continue
        chunks = [x for x in _SENTENCE_RE.split(item) if x]
        buffer = ""
        for chunk in chunks:
            if buffer and len(buffer) + len(chunk) > MAX_BUBBLE_CHARS:
                final.append(buffer)
                buffer = chunk
            else:
                buffer += chunk
        if buffer:
            final.append(buffer)
    cleaned = [clean(x) for x in final if clean(x)]
    return cleaned or [clean(text)]


def delays(bubbles: list[str], input_chars: int = 0, rng=None) -> list[float]:
    rng = rng or random
    out: list[float] = []
    for index, bubble in enumerate(bubbles):
        if index == 0:
            value = THINK_BASE + THINK_PER_CHAR * max(0, input_chars)
            value = min(max(value, 1.0), 4.5)
        else:
            value = BUBBLE_BASE + BUBBLE_PER_CHAR * len(bubble)
        value *= rng.uniform(0.7, 1.3)
        out.append(round(max(value, 0.35), 2))
    return out


def plan(
    text: str,
    input_chars: int = 0,
    max_bubbles: int = 3,
    rng=None,
) -> list[dict]:
    """一整句 → [{"text": 气泡, "delay": 发它之前等几秒}]。"""
    bubbles = split(text, max_bubbles=max_bubbles, rng=rng)
    waits = delays(bubbles, input_chars=input_chars, rng=rng)
    return [{"text": b, "delay": d} for b, d in zip(bubbles, waits)]
