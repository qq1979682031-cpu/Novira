# -*- coding: utf-8 -*-
"""Resolve configured accounts, display names and aliases for the active persona."""

from __future__ import annotations

import json
import os
import pathlib
import re

try:
    try:
        from . import paths as _paths
    except ImportError:
        import paths as _paths

    PLUGIN_CONFIG = _paths.PLUGIN_CONFIG
    PERSONA_DB = getattr(_paths, "PERSONA_DB", None)
except Exception:  # pragma: no cover
    PLUGIN_CONFIG = pathlib.Path(str(__import__("paths").PLUGIN_CONFIG))
    PERSONA_DB = None

_CACHE: dict = {"owner": None, "name": None, "at": 0.0}


def _load_config() -> dict:
    try:
        return json.loads(PLUGIN_CONFIG.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def owner_id() -> str:
    """Return the explicitly configured owner without guessing an account."""
    return str(
        os.environ.get("XIAOP_OWNER_ID") or _load_config().get("owner_id") or ""
    ).strip()


def is_owner(candidate) -> bool:
    """这个账号是不是本人。没配置本人时，一律不算（不猜）。"""
    mine = owner_id()
    return bool(mine) and str(candidate or "") == mine


def persona_name() -> str:
    """Return the current card title or its stable persona identifier."""
    try:
        from reply import persona_choice

        text = persona_choice.system_prompt()
        for line in text.splitlines():
            if line.strip().startswith("#"):
                return line.lstrip("# ").split("（")[0].split("(")[0].strip()
        return persona_id() or "当前角色"
    except Exception:
        return persona_id() or "当前角色"


def self_name() -> str:
    """她叫什么，从人设卡取；取不到就用「她」。"""
    try:
        name = str(persona_name() or "").strip()
        if name and name not in ("当前角色", "未命名"):
            return name
    except Exception:  # noqa: BLE001
        pass
    return "她"


def refresh() -> None:
    """人设或配置改了，清一下缓存。"""
    _CACHE.update({"owner": None, "name": None, "at": 0.0})


# 代码里写死的旧名字 → 按当前用户替换
_ALIAS_CACHE = {"card_sha": "", "self": [], "owner": []}


def _card_text() -> str:
    try:
        return str(persona_prompt() or "")
    except Exception:  # noqa: BLE001
        return ""


def _alias_lists():
    """从人设卡里读「她可以被叫」和「她怎么称呼主人」。"""
    card = _card_text()
    sha = str(hash(card))
    if _ALIAS_CACHE["card_sha"] == sha:
        return _ALIAS_CACHE["self"], _ALIAS_CACHE["owner"]

    mine = []
    name = ""
    try:
        name = str(self_name() or "").strip()
    except Exception:  # noqa: BLE001
        name = ""
    if name:
        mine.append(name)

    # 「小名：…」「也可以被叫…」「昵称…」
    for m in re.finditer(r"(?:小名|昵称|别名)[^：:\n]{0,4}[：:]\s*([^\n。；]{1,20})", card):
        for part in re.split(r"[、,，/\s]+", m.group(1)):
            part = part.strip("「」“”\"' ")
            if 1 <= len(part) <= 6:
                mine.append(part)
    for m in re.finditer(r"(?:也可以被叫|也可以叫|也可以喊|可以叫我?|也被叫)([^。\n]{1,30})", card):
        for part in re.split(r"[、,，/\s]+", m.group(1)):
            part = part.strip("「」“”\"' ")
            if 1 <= len(part) <= 6:
                mine.append(part)

    owner = []
    try:
        label = str(owner_label() or "").strip()
        if label:
            owner.append(label)
    except Exception:  # noqa: BLE001
        pass
    for m in re.finditer(r"(?:叫我|称呼我|叫我做|喊我)([^。\n，,；]{1,6})", card):
        part = m.group(1).strip("「」“”\"' ")
        if 1 <= len(part) <= 6:
            owner.append(part)
    for m in re.finditer(r"(?:你叫我|称呼你|喊你)([^。\n，,；]{1,6})", card):
        part = m.group(1).strip("「」“”\"' ")
        if 1 <= len(part) <= 6:
            owner.append(part)

    mine = list(dict.fromkeys([x for x in mine if x]))
    owner = list(dict.fromkeys([x for x in owner if x]))
    _ALIAS_CACHE.update({"card_sha": sha, "self": mine, "owner": owner})
    return mine, owner


def self_names() -> list:
    """她可能被叫的所有名字（卡里写的）。"""
    mine, _ = _alias_lists()
    return mine


def owner_names() -> list:
    """她怎么称呼主人（卡里写的）。"""
    _, owner = _alias_lists()
    return owner


def canonicalize(text: str) -> str:
    """把文本里写死的旧称呼换成人设卡里的当前叫法。"""
    body = str(text or "")
    if not body:
        return body
    mine, owner = _alias_lists()
    her = self_name()
    his = ""
    try:
        his = str(owner_label() or "").strip()
    except Exception:  # noqa: BLE001
        his = ""

    # 长的先换，避免短名字拆坏长名字
    for alias in sorted(mine, key=len, reverse=True):
        if alias and alias != her:
            body = body.replace(alias, her)
    if his:
        for alias in sorted(owner, key=len, reverse=True):
            if alias and alias != his:
                body = body.replace(alias, his)
    return body


def _hers() -> tuple:
    """她自己可能被叫的名字：人设卡标题 + 配置里写的别名。"""
    names = []
    try:
        names.append(str(persona_name() or "").strip())
    except Exception:  # noqa: BLE001
        pass
    return tuple(n for n in dict.fromkeys(names) if n)


_HERS = ()
_HIS = ("你",)


# 人设卡里可能出现的称呼写法
_LABEL_HINTS = (
    "你叫我",
    "叫我",
    "喊我",
    "称呼我",
    "你喊他",
    "你叫他",
    "称呼他",
    "称他",
    "称你",
)

_CALL_RE = re.compile(
    r"(?:叫我|喊我|称呼我|称我)\s*[「“\"']?([^\s，。！？、」”\"']{1,6})"
)

CALL_RE = re.compile(
    r"(?:以后|后|就)?(?:叫我|喊我|称呼我|管我叫)\s*[「“\"]?([^\s，。！？、」”\"]{1,6})"
)


_QUOTED = re.compile(r'(?:叫|称呼|称)[「“"』]([^」”"』]{1,6})[」”"』]')

_NOISE_PREFIX = ("一下", "一声", "一句", "声", "个", "下")
_NOISE_SUFFIX = (
    "就行",
    "就好",
    "就好了",
    "吧",
    "啊",
    "呀",
    "了",
    "嘛",
    "哦",
    "哈",
    "就行啦",
)


def _clean_label(value: str) -> str:
    """把「一声哥」「大叔就行」这种尾巴削掉。"""
    v = str(value or "").strip()
    for p in _NOISE_PREFIX:
        if v.startswith(p) and len(v) > len(p):
            v = v[len(p) :]
            break
    changed = True
    while changed and v:
        changed = False
        for s in _NOISE_SUFFIX:
            if v.endswith(s) and len(v) > len(s):
                v = v[: -len(s)]
                changed = True
                break
    return v[:6]


def _label_from_persona() -> str:
    """从人设卡里找她怎么称呼本人：优先「私聊」那一句，其次任意一句。"""
    try:
        text = persona_prompt() or ""
    except Exception:  # noqa: BLE001
        return ""
    lines = [l for l in text.splitlines() if l.strip()]
    # 先看明确说私聊/当面怎么叫的
    for line in lines:
        if "私聊" not in line and "当面" not in line:
            continue
        m = _QUOTED.search(line)
        if m:
            return _clean_label(m.group(1))
    for line in lines:
        m = _QUOTED.search(line)
        if m:
            label = _clean_label(m.group(1))
            # 人设里也可能写着「别人叫你」，只取像称呼的
            if label and label not in ("我", "你", "他", "她"):
                return label
    return ""


def owner_label() -> str:
    """她怎么称呼本人：优先配置（她听来的），其次人设卡，最后留空。"""
    value = str(_load_config().get("owner_label") or "").strip()
    if value:
        return value
    return _label_from_persona()


def owner_label_group() -> str:
    """Group-scene address, falling back to the private label for old installs."""
    value = str(_load_config().get("owner_label_group") or "").strip()
    return value or owner_label()


_NEGATED_CALL = re.compile(
    r"(?:不是|没|别|不要|不用|谁|哪|是不是|谁说|凭什么)"
    r"[^，。！？\n]{0,6}(?:叫我|喊我|称呼我|管我叫)"
)
# 记下来像称呼的词：出现这些就是一句话，不是名字
_NOT_A_NAME = (
    "记得", "忙", "做", "说", "喝", "睡", "走", "来", "去",
    "什么", "啥", "干嘛", "一下", "一声", "吧", "吗", "呢", "不",
)


def remember_label(text) -> str:
    """本人亲口说「叫我X」时记下来，写回配置。返回记到的称呼。"""
    raw = str(text or "")
    # 「你不是叫我…」这种反问不是改名
    if _NEGATED_CALL.search(raw):
        return ""
    m = CALL_RE.search(raw)
    if not m:
        return ""
    value = _clean_label(m.group(1))
    if not value or len(value) > 4:
        return ""
    if any(word in value for word in _NOT_A_NAME):
        return ""
    # 排除「叫我一下」「叫我来」这类不是称呼的
    if value in ("一下", "来", "过去", "走", "醒", "起床", "过来", "别看", "知道"):
        return ""
    try:
        data = _load_config()
        if data.get("owner_label") == value:
            return value
        data["owner_label"] = value
        PLUGIN_CONFIG.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        refresh()
        return value
    except Exception:  # noqa: BLE001
        return ""


def localize(text):
    """原样返回：人设卡文本不能被改写。"""
    return text


def persona_id() -> str:
    """Return the selected identity before legacy configuration overrides."""
    try:
        from reply import persona_choice

        return (
            persona_choice.current_choice()
            or str(_load_config().get("persona_id") or "")
            or persona_choice.default_persona_id()
        )
    except Exception:
        return str(_load_config().get("persona_id") or "")


def persona_prompt() -> str:
    """Read full identity material for persona-dependent decisions and writing."""
    try:
        from reply import persona_choice

        return persona_choice.system_prompt(persona_id())
    except Exception:
        return ""


def bot_id() -> str:
    """Return the configured bot account, distinct from the conversation owner."""
    value = str(
        os.environ.get("XIAOP_BOT_ID") or _load_config().get("bot_id") or ""
    ).strip()
    if value:
        return value
    # 新用户没填机器人 QQ 时，从 AstrBot 的 QQ 平台配置里取（id 形如 qq123456789）
    try:
        cfg = json.loads(
            (_paths.ASTROBOT_ROOT / "data" / "cmd_config.json").read_text(
                encoding="utf-8-sig"
            )
        )
        for p in cfg.get("platform") or []:
            if str(p.get("type") or "") != "aiocqhttp" or p.get("enable") is False:
                continue
            found = re.search(r"(\d{5,12})", str(p.get("id") or ""))
            if found:
                return found.group(1)
    except (OSError, ValueError):
        pass
    return ""


def archive_identity() -> dict:
    """Read optional account links scoped to the current local installation.

    Returns:
        Validated archive identifiers and aliases for the configured account pair.
        Missing or mismatched associations yield an empty mapping.
    """
    try:
        source = _paths.PLUGIN_DATA_DIR / "archive_identity.json"
        mapping = json.loads(source.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, AttributeError):
        return {}
    if not isinstance(mapping, dict):
        return {}
    owner, bot = owner_id(), bot_id()
    if not owner or not bot or mapping.get("owner") != owner or mapping.get("bot") != bot:
        return {}
    return {k: v for k, v in mapping.items() if isinstance(v, str) and v.strip()}


def message_archive():
    """Resolve the selected bot's original message archive without guessing accounts."""
    explicit = os.environ.get("XIAOP_QQ_DB") or os.environ.get("NEBULA_QQ_DB")
    if explicit:
        return pathlib.Path(explicit)
    account = bot_id()
    if not account:
        return None
    try:
        root = _paths.find_snowluma_root()
    except AttributeError:
        root = _paths.SNOWLUMA_ROOT
    candidate = root / "data" / account / "messages.db"
    return candidate if candidate.exists() else None
