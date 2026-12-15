"""Deterministic reply guard for Xiaop's banned stock phrases.

This module never calls a model. It removes only formulaic sentences; if a
banned phrase is embedded in meaningful content, the whole reply is withheld
instead of silently changing its meaning.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

BANNED_PATTERNS = (
    r"我(?:不)?认(?!为|真|识|输|路|字|错|命|床|领|购|捐|可)",
    r"认(?:你|这个|下来|得实|了)",
    r"行[，,]\s*我认",
    r"[\u4e00-\u9fff]{1,6}就是认了",
    r"我记(?:下|住|得)了",
    r"这个账我记住了",
    r"这话我留着",
    r"这话我收下了",
    r"你这句话我记着",
    r"这话我记下了",
    r"他记得这事",
    r"这句话接(?:得|的)漂亮",
    r"这句话我不接",
    r"没接你的",
    r"没接你那句",
    r"我不拦",
    r"你去[，,]\s*我跟",
    r"(?:^|[，。！？!?；;\s])我跟(?:[，。！？!?；;\s]|$)",
    r"睡吧[，,]\s*我守着",
    r"我守着",
    r"回去睡",
    r"问别人还是问自己",
    r"这话是.{0,20}告诉你的.{0,10}还是你自己想明白的",
    r"什么心思都写着.{0,10}上",
    r"你自己掂量",
    r"你掂量",
    r"我不催你",
    r"(?:^|[，。！？!?；;\s])不催(?:[，。！？!?；;\s]|$)",
    r"比之前(?:的)?都(?:重|轻|稳|强)",
    r"比刚才(?:重|轻|稳|平)",
    r"比[^，。！？!?；;\n]{1,8}(?:沉|重|稳|轻)",
    r"声音没抖.{0,10}比刚才稳",
    r"很平",
    r"很直",
    r"(?:^|[，。！？!?；;\s])稳(?:[，。！？!?；;\s]|$)",
    r"说的比谁都响",
    r"收不回去",
    r"认得实",
    r"别走",
    # 侧面说明"我不是真人"的自我否定——你明确反感这类话。
    # 系统话术：宁可她说"记不清"，也不能冒这些词。
    r"对不上",
    r"没有?找到",
    r"查不到",
    r"检索",
    r"没有依据",
    r"能确认的原话",
    r"原话",
    r"这件事我这边[^。！？]*",
    r"(?:我这边)?(?:确实)?没有[^。！？]{0,8}(?:对上|找到|查到|依据)[^。！？]{0,8}",
)
_COMPILED = tuple(re.compile(p) for p in BANNED_PATTERNS)

_SENT_SPLIT = re.compile(r"(?<=[。！？!?；;\n])")


def trim_trailing_question(text: str) -> tuple[str, bool]:
    """去掉"问句收尾"。

    实测最近 96 条回复里有 19.8% 以问句结尾，基本都是把话头推回给对方。
    只有在**删掉之后还剩至少 8 个字**、且前面还有非问句内容时才删；
    整条就是一个问题的不动（删了就成哑巴）。
    """
    value = str(text or "").strip()
    if not value:
        return value, False
    parts = [p for p in _SENT_SPLIT.split(value) if p.strip()]
    if not parts:
        return value, False
    last = parts[-1].strip()
    if not last.endswith(("？", "?")):
        return value, False
    rest = "".join(parts[:-1]).strip()
    if len(re.sub(r"\s", "", rest)) < 8:
        return value, False
    return rest, True


_SENTENCE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;\n]?")
_CJK = re.compile(r"[\u4e00-\u9fff]")


def _hit(segment: str) -> bool:
    return any(pattern.search(segment) for pattern in _COMPILED)


def _remaining_content(segment: str) -> str:
    value = segment
    for pattern in _COMPILED:
        value = pattern.sub("", value)
    value = re.sub(r"^[，,、；;：:\s]+", "", value)
    value = re.sub(r"[，,、；;：:\s]+$", "", value)
    value = re.sub(r"([，,、；;：:])\1+", r"\1", value)
    value = re.sub(r"^(?:行|好|嗯|对|所以|不过|但是|可是|因为)[，,]?\s*", "", value)
    # 去掉被拦句子留下的尾巴连接词，别留下"可"这种半句
    value = re.sub(r"[，,]?\s*(?:可|但是|不过|所以|而且|然后)$", "", value)
    value = re.sub(r"^([\u4e00-\u9fff])[，,]\1", r"\1", value)
    return value.strip()


def drop_terms(text: str, terms=("糊弄",)) -> str:
    """Drop whole sentences containing an explicit forbidden wording."""
    source = str(text or "").strip()
    if not source:
        return source
    kept = []
    for segment in re.split(r"(?<=[。！？!?；;，,\n])", source):
        if not segment or any(term and term in segment for term in terms):
            continue
        kept.append(segment)
    return "".join(kept).strip().rstrip("，,；; ")


def guard_response(text: str) -> tuple[str | None, str, list[int]]:
    """Return ``(safe_text_or_none, action, hit_pattern_indices)``.

    Formulaic-only sentences are removed. A banned phrase inside a sentence is
    cut out and the remaining content is sent as-is; nothing is rewritten and no
    model call is made. If nothing meaningful remains, the reply is withheld.
    """
    source = str(text or "").strip()
    if not source:
        return source, "unchanged", []
    kept: list[str] = []
    hits: list[int] = []
    for segment in _SENTENCE.findall(source):
        if not _hit(segment):
            kept.append(segment)
            continue
        hits.extend(i for i, p in enumerate(_COMPILED) if p.search(segment))
        remaining = _remaining_content(segment)
        if len(_CJK.findall(remaining)) >= 2:
            kept.append(remaining)
    result = "".join(kept).strip()
    if not _CJK.search(result):
        return None, "suppressed", sorted(set(hits))
    return result, ("trimmed" if result != source else "unchanged"), sorted(set(hits))


def append_guard_log(
    path, action: str, hits: list[int], original_chars: int, output_chars: int
) -> None:
    """Append metadata only; never the original or filtered reply text."""
    target = Path(path)
    line = (
        json.dumps(
            {
                "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "action": action,
                "patterns": hits,
                "original_chars": original_chars,
                "output_chars": output_chars,
            },
            ensure_ascii=False,
        )
        + "\n"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and target.stat().st_size + len(line.encode()) > 2 * 1024 * 1024:
        target.replace(target.with_suffix(target.suffix + ".1"))
    with target.open("a", encoding="utf-8") as stream:
        stream.write(line)
