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


def rules_block(mode: str, persona_text: str = "") -> str:
    """她回话时的硬要求 + 手上有什么工具。

    称呼怎么规定，看人设卡：写着「你」就按那套；别人的人设卡没这些，就别硬套。
    """
    _persona = str(persona_text or "")
    if "你" in _persona:
        # 名字和称呼都从人设卡取，不写死任何一个词
        try:
            _primary = __import__("identity_who").archive_identity().get("primary")
            _aliases = [
                x
                for x in __import__("identity_who").self_names()
                if x and x != _primary and not x.isascii()
            ]
            _his = (__import__("identity_who").owner_names() or ["你"])[0]
        except Exception:  # noqa: BLE001
            _aliases, _his = ["宝宝", "宝贝"], "你"
        _a1 = _aliases[0] if _aliases else "宝宝"
        _a2 = _aliases[1] if len(_aliases) > 1 else "宝贝"
        _names = "」「".join([x for x in (_a1, _a2) if x])
        call_rule = (
            "0. 称呼别弄反：「%s」是你叫你的，你叫他「%s」。"
            "他在叫你「%s」时，不是让你反过来叫他%s。" % (_names, _his, _a1, _a1)
        )
    else:
        call_rule = "0. 称呼按人设卡里的关系来：他怎么叫你、你怎么叫他，别弄反。"

    tool_line = (
        "7. 你手上有工具：想查外面的东西用 look_up，需要生成新的画面时用画图工具，"
        "想用声音说就用语音。收到表情不等于自己画过：生成新图用 draw_image（画你自己时它会自动带上你的面部参考图，你只写姿势、场景、表情，不用写画风）；"
        "收藏指定原图用save_meme；重发原图或挑表情用send_meme；核实收藏用meme_check；"
        "留进相册用save_image。图片来源与本轮用途分别判断，依据当前图片对象和上下文。"
        "要查、要画就直接调用，不要只回一句「我去查」就没有下文。"
        "其他操作以当前实际提供的工具及其权限为准；没有执行回执时不能声称操作已完成。"
    )
    expression_rule = (
        "情绪影响语气与自然反应，亲近、意见、想让对方陪伴和拒绝可以直接表达。"
        "应声或随口说眼前的事本身可以是完整消息，意思表达完就自然结束，不再附一层对对方这句话的点评、对互动效果的渲染或对前半句的解释。"
        "默认表达完眼前的意思即可；只有对方明确询问你的感受或内心想法时，"
        "才用日常说话的口气回答所问部分，不另写心理过程或抽象感受独白。"
        "动作和身体细节按人设与当前互动自然带出，不按次数配额添加"
    )

    if mode == "brief":
        parts = [
            "请以「我」的身份，自然回应当前对话。",
            call_rule,
            "1. 你正在和熟悉的人随手聊消息，按人设参与眼前的事。按自己的口气接话；亲近、玩笑、应声本来就是聊天，不用再说明自己理解到了什么、准备怎样陪伴",
            "2. 说到当前想表达的地方就可以停，口语允许省略和半句话。认真提问、求助或倾诉需要的内容照样说全；不按字数、句数或步骤凑齐，也不为延续聊天另补照顾安排和追问",
            tool_line,
            "4. " + expression_rule,
            "3. 只输出要发出去的话，不要引号，不要旁白",
        ]
        return "\n".join(parts) + "\n"

    parts = [
        "请以「我」的身份，自然回应当前对话。要求：",
        call_rule,
        "1. 你正在和熟悉的人随手聊消息，按人设参与眼前的事。按自己的口气接话；亲近、玩笑、应声本来就是聊天，不用再说明自己理解到了什么、准备怎样陪伴",
        "2. 说到当前想表达的地方就可以停，口语允许省略和半句话。认真提问、求助或倾诉需要的内容照样说全；不按字数、句数或步骤凑齐，也不为延续聊天另补照顾安排和追问",
        "3. 按语意自然分段，不为分条扩写内容",
        "4. 你们之间的事、你自己的经历：材料里没有就不许编，不清楚就说记不清。公共人物、常识、新闻这些照实说，别装作不认识",
        "5. " + expression_rule,
        "6. 你的状态以上面给你的信息为准。对方问「你困吗」「累不累」「开心吗」时，按真实状态回答，不要因为他在问就往那个方向编——状态一般就说一般，不困就说不困。",
        tool_line,
        "8. 只输出要发出去的话，不要引号，不要旁白",
    ]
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
    total = sum(parts.values()) or 1
    return {
        "total": total,
        "tokens": int(total * 1.3),
        "share": {k: round(v / total * 100, 1) for k, v in parts.items()},
    }
