"""表情包：从 meme_manager 的图库里挑一张。

发不发是她的判断，不由掷骰子决定：

- 她自己在回复里写 `[表情: 类别]` → 走 pick_category
- 他明确要一张 → 走 pick_category
- 挑不到对应类别的图 → 不发，也不退回 happy 凑数
"""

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

import random
import re
from pathlib import Path

# 直接用我们自己的表情库；没有就退回空，不依赖别的插件
try:
    import meme_library as _lib
except Exception:  # pragma: no cover
    _lib = None

SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def _files(category: str) -> list[Path]:
    return []


def pick_category(category: str, rng=None) -> str | None:
    """按类别直接挑一张，不看概率、不要求情绪词。

    她自己决定要配图（或者他明确要一张）时走这里：
    发不发是她的判断，不该再抽一次签。
    """
    if rng is None:
        rng = random
    name = str(category or "").strip()
    if not name:
        return None
    if _lib is not None:
        item = _lib.random_by_category(name)
        if item and item.get("path"):
            return str(item["path"])
    files = _files(name)
    if not files:
        return None
    return str(rng.choice(files))


def categories() -> list[str]:
    if _lib is not None:
        try:
            return sorted(c["name"] for c in _lib.categories())
        except Exception:
            return []
    return []


def wants_meme(text: str) -> bool:
    """他是不是在要一张表情包。

    以前只认"发我一张表情"，可他会说"你有表情包吗""发我一张我看看你都存了啥"——
    句子里压根没有"表情"两个字，于是她要了也没发。
    """
    body = str(text or "")
    if re.search(r"(?:别|不要|不用|甭)(?:发|给|来)?\S{0,4}(?:表情|贴图)", body):
        return False
    if "表情" in body or "贴图" in body:
        return True
    if re.search(r"(?:发|给)我?(?:一|几)?张.{0,8}(?:看|看看|瞧瞧)", body):
        return True
    return False
