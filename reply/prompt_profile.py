"""Measure prompt components and apply the configured context budgets."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_plugin_dir = str(_Path(__file__).resolve().parent)
for _up in (0, 1):
    _cand = str(_Path(_plugin_dir).parents[_up - 1]) if _up else _plugin_dir
    if (_Path(_cand) / "paths.py").exists():
        _plugin_dir = _cand
        break
if _plugin_dir not in _sys.path:
    _sys.path.insert(0, _plugin_dir)
import paths as _paths

import json
from pathlib import Path

CONFIG_PATH = _paths.PLUGIN_DATA_DIR / "prompt_config.json"

DEFAULTS = {
    "persona": "full",  # full / compact / minimal
    "energy": "basic",
    "affect": "basic",  # off / basic / detailed
    "memory_top": 9,  # 3 - 30
    "history_turns": 20,  # 4 - 40
    "rules": "full",  # brief / full
    # 输出清理：emoji 图标默认去；括号颜文字默认留
    "clean_emoji": True,
    "clean_kaomoji": False,
}

PERSONA_LABEL = {
    "full": "完整人设",
    "compact": "精简人设",
    "minimal": "只留身份",
}

AFFECT_LABEL = {
    "off": "不注入",
    "basic": "主要心情",
    "detailed": "详细心情",
}

ENERGY_LABEL = {"off": "不带入", "basic": "当前体力", "detailed": "体力与节奏提示"}

AFFECT_DETAIL = {
    "tired": "身体累会影响节奏，语气可以松一些；保留必要内容和对当下问题的完整回应。",
    "sleepy": "困倦时可以放慢节奏、减少铺垫；需要安慰、解释和确认的必要内容仍要保留。",
    "asleep": "这个点在睡，是被叫醒的：句子短、反应慢，可以迷糊，但不冷淡；必要的内容仍要答完。",
    "normal": "按当前话题自然回应，保留必要内容，不为凑长短而增删。",
    "clear": "",
}


def config() -> dict:
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    out = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        if key in ("clean_emoji", "clean_kaomoji"):
            value = data.get(key, default)
            out[key] = (
                bool(value)
                if isinstance(value, bool)
                else str(value).lower() in ("1", "true", "yes")
            )
            continue
        value = data.get(key, default)
        if key in ("memory_top", "history_turns"):
            try:
                value = int(value)
            except (TypeError, ValueError):
                value = default
        out[key] = value
    out["memory_top"] = max(3, min(30, int(out["memory_top"])))
    out["history_turns"] = max(4, min(60, int(out["history_turns"])))
    if out["persona"] not in PERSONA_LABEL:
        out["persona"] = "full"
    if out["affect"] not in AFFECT_LABEL:
        out["affect"] = "basic"
    if out["energy"] not in ENERGY_LABEL:
        out["energy"] = "basic"
    if out["rules"] not in ("brief", "full"):
        out["rules"] = "full"
    return out


def save(values: dict) -> dict:
    data = config()
    for key in ("persona", "affect", "energy", "rules"):
        if key in values:
            data[key] = str(values[key])
    for key in ("clean_emoji", "clean_kaomoji"):
        if key in values and values[key] is not None:
            value = values[key]
            if isinstance(value, bool):
                data[key] = value
            else:
                data[key] = str(value).strip().lower() in ("1", "true", "yes", "on")
    for key in ("memory_top", "history_turns"):
        if key in values:
            try:
                data[key] = int(values[key])
            except (TypeError, ValueError):
                pass
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return config()


def trim_persona(text: str, mode: str) -> str:
    """按模式裁人设。裁的时候尽量停在段落边界，别把一句话劈开。"""
    text = (text or "").strip()
    if not text or mode == "full":
        return text
    parts = text.split("\n## ")
    if mode == "minimal":
        # 标题 + 身份，够说清她是谁
        out = "\n## ".join(parts[:2]).strip()
        return out[:500]
    # compact：标题 + 身份 + 性格 + 说话方式，砍掉后面的细节
    out = "\n## ".join(parts[:4]).strip()
    return out[:1200]


def rules_block(mode: str, persona_text: str = "", *, compact=False) -> str:
    """Preserve tool boundaries and role direction across both verbosity settings."""
    call_rule = "称呼以当前人设和场合为准，不把对方叫你的称呼反过来叫对方。"
    if "你" in str(persona_text or ""):
        try:
            import identity_who

            owner = set(identity_who.owner_names())
            aliases = [
                name
                for name in identity_who.self_names()
                if name and name != "角色" and name not in owner
            ]
            if aliases:
                call_rule += "你的名字或别称：" + "、".join(aliases[:3]) + "。"
        except (ImportError, AttributeError, TypeError, ValueError, OSError):
            pass
    parts = [
        call_rule,
        "以我自己的口气参与聊天。应声、亲近、玩笑可以说完就停，不复述分析、追加点评、叮嘱或追问。"
        "认真提问、求助、倾诉该说的说全。按语意分段，不凑长度。",
        "情绪自然影响语气。可以有主见、表达亲近、希望对方陪伴或拒绝。动作随情境，只有明确问起内心才聊所问的感受，不写心理过程。",
    ]
    if mode != "brief":
        parts.append(
            "经历以事实为准，记不清就直说。公共人物、常识、新闻照实说。困不困、开不开心看当前真实状态，不随问法猜。"
        )
    parts.extend(
        [
            "本轮未选工具，以回执确认动作，不虚构结果。图片来源按原消息核对。" if compact else
            "按权限用实际工具，以回执确认结果，不能光许诺。联网 look_up，想用声音可发语音。"
            "看清图片来源与本轮用途，收到表情不代表自己画过。新图用当前画图工具（xiaop_draw_image 或 draw_image，画自己自动带面部参考，只写姿势、场景、表情，不写画风）；"
            "收藏指定原图用save_meme，核实用meme_check，重发原图或挑表情用send_meme，留进相册用save_image。",
            "只输出要发的话，不加引号和旁白。",
        ]
    )
    return "\n".join(parts) + "\n"


def affect_block(mood: str, energy_hint: str, energy_mode: str, mode: str) -> str:
    """情绪 + 精力那一段。detailed 时会多给具体该怎么说话。"""
    if mode == "off":
        return ""
    pieces = []
    if mood:
        pieces.append(f"你现在的心情（会自然影响语气，但不要直接报数值）：\n{mood}")
    if mode == "detailed" and energy_hint:
        pieces.append(energy_hint)
        extra = AFFECT_DETAIL.get(energy_mode, "")
        if extra:
            pieces.append(extra)
    elif energy_hint and mode == "basic":
        pieces.append(energy_hint)
    return "\n".join(p for p in pieces if p.strip())


def estimate(parts: dict[str, int]) -> dict:
    total = sum(parts.values())
    return {
        "total": total,
        "tokens": round(total * 0.59),
        "share": {k: round(v / max(total, 1) * 100, 1) for k, v in parts.items()},
    }
