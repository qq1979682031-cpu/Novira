"""Expose configured QQ actions and incoming interactions through Abilities."""

from __future__ import annotations

from typing import Any

from .poke_in import PokeInbox, parse_poke
from .runtime import PluginShim, load_abilities_config, save_abilities_config
from .service import QQExt


class Abilities:
    def __init__(self, plugin: Any) -> None:
        self.config = load_abilities_config()
        self.runtime = PluginShim(plugin, self.config)
        self.ext = QQExt(self.runtime)
        self.runtime.qqext = self.ext
        self.poke = PokeInbox(self.runtime)

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("enabled"))

    def attach(self, event: Any) -> None:
        try:
            self.runtime.attach_event(event)
        except Exception:
            pass

    async def handle_poke(self, event: Any):
        """戳一戳入站。产出要发回去的文本。"""
        if not self.enabled:
            return
        try:
            async for item in self.poke.handle(event):
                if item:
                    yield item
        except Exception:
            return

    async def status(self) -> dict[str, Any]:
        try:
            return await self.ext.status()
        except Exception as exc:
            return {"available": False, "reason": type(exc).__name__}


__all__ = [
    "Abilities",
    "PluginShim",
    "load_abilities_config",
    "save_abilities_config",
    "parse_poke",
]
