"""软依赖：某个库不在时，只让用它的那个功能报错，别拖垮整个插件。"""

from __future__ import annotations


class Missing:
    """缺这个库时的占位：谁用它，谁收到一句人话。"""

    def __init__(self, name: str, why: str = "") -> None:
        self._name = name
        self._why = why or "这个环境里没装 %s" % name

    def __getattr__(self, item):
        raise RuntimeError("%s（用到它的功能会不可用，其他功能照常）" % self._why)

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return "<missing %s>" % self._name


def optional(name: str):
    """能导入就返回模块，不能就返回占位。"""
    try:
        return __import__(name)
    except Exception:  # noqa: BLE001
        return Missing(name)
