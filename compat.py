"""AstrBot 接口适配层。

目的：升级 AstrBot 后，插件先自己体检一遍——
  · 用到的内部接口还在不在
  · 哪几个新版本换了位置
  · 缺了哪个就明确说缺哪个，而不是整插件崩掉

这里只做探测和兜底，不改业务逻辑。
"""

from __future__ import annotations

import importlib
from typing import Any

# 我们依赖的内部接口：(模块, 符号, 用途)
REQUIRED = [
    ("astrbot.core.message.components", "Image", "收图"),
    ("astrbot.core.message.components", "Plain", "发文字"),
    ("astrbot.core.star.star_handler", "star_handlers_registry", "核对已注册工具"),
    ("astrbot.core.star.star", "star_map", "找插件实例"),
    ("astrbot.core.message.message_event_result", "MessageChain", "拼消息"),
]

OPTIONAL = [
    ("astrbot.core.agent.message", "TextPart", "请求材料分块（缺了退回整段文本）"),
    ("astrbot.core.agent.tool", "ToolSet", "工具集类型（缺了退回普通列表）"),
    (
        "astrbot.core.star.filter.platform_adapter_type",
        "PlatformAdapterType",
        "换头像的平台筛选（缺了跳过该能力）",
    ),
]


def _probe(module: str, symbol: str) -> bool:
    try:
        mod = importlib.import_module(module)
    except Exception:  # noqa: BLE001
        return False
    return hasattr(mod, symbol)


def version() -> str:
    try:
        import astrbot

        return str(getattr(astrbot, "__version__", "") or "")
    except Exception:  # noqa: BLE001
        return ""


def report() -> dict[str, Any]:
    """体检结果：缺了哪个、版本多少。"""
    missing_required = [
        f"{mod}.{sym}" for mod, sym, _ in REQUIRED if not _probe(mod, sym)
    ]
    missing_optional = [
        f"{mod}.{sym}" for mod, sym, _ in OPTIONAL if not _probe(mod, sym)
    ]
    return {
        "version": version(),
        "ok": not missing_required,
        "missing_required": missing_required,
        "missing_optional": missing_optional,
    }


def summary() -> str:
    """一句话给人看：这个版本能不能跑。"""
    r = report()
    if r["ok"] and not r["missing_optional"]:
        return "AstrBot %s：接口齐全" % (r["version"] or "?")
    if r["ok"]:
        return "AstrBot %s：能用，%d 项可选接口不在（已退回简化路径）" % (
            r["version"] or "?",
            len(r["missing_optional"]),
        )
    return "AstrBot %s：缺 %s，这些功能会不可用" % (
        r["version"] or "?",
        "、".join(r["missing_required"]),
    )
