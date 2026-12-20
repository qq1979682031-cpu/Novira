"""Per-turn ownership and native AstrBot integration for Novira."""

from __future__ import annotations

import asyncio
from astrbot.api import logger
import time
from collections import OrderedDict
from copy import copy
from types import SimpleNamespace

LOG = logger
MODES = ("完整模式", "自由组合", "插件共存")
FINAL_OPTIONS = ("自动", "星芽", "AstrBot Agent")
# The schema, panel and routing use the same keys and defaults.
OPTIONS = {
    "history": (
        True,
        "同步外部对话",
        "保留本人私聊原文，供日记、约定和主动联系参考。只记录实际发送成功的文字回复。",
    ),
    "memory": (
        True,
        "向外部回复提供记忆",
        "按记忆设置检索，包含人物背景和日记。不会替换对方的人设。",
    ),
    "record": (
        True,
        "从聊天提取长期记忆",
        "同时遵守记忆提取页的开关。关闭后仍可单独学习相处方式。",
    ),
    "learning": (
        False,
        "关闭记忆提取时继续相处学习",
        "需已开启相处学习。仅处理新对话，沿用后台用量限制。",
    ),
    "interaction": (True, "向外部回复提供相处要求", "按已生效的要求与经验提供上下文。"),
    "mood": (
        True,
        "让外部对话影响心情",
        "根据本人说的话更新情绪，按聊天偏好传递给回复方。",
    ),
    "energy": (
        True,
        "聊天消耗精力",
        "每轮只扣一次。共存时按聊天偏好提供精力状态，作息曲线继续运转。",
    ),
    "promises": (
        True,
        "跟进愿望与约定",
        "用本人原话判断是否兑现，共存时可结合已同步的前文。",
    ),
    "proactive": (
        True,
        "允许星芽主动联系",
        "还需在主动消息中启用。交给其他插件时可关闭，避免重复联系。",
    ),
    "voice": (True, "提供语音工具", "仅控制星芽自己的语音工具。"),
    "draw": (True, "提供绘图工具", "画室已配置时生效。"),
    "meme": (
        True,
        "提供表情与图片工具",
        "包括查找、发送和收藏，其他插件的同名工具不受影响。",
    ),
}
TOOLS = {
    "speak_aloud": "voice",
    "draw_image": "draw",
    "send_meme": "meme",
    "save_meme": "meme",
    "meme_check": "meme",
    "save_image": "meme",
}


def custom(config):
    return config.get("coexist_mode") in MODES[1:]


def external(config):
    return config.get("coexist_mode") == MODES[2]


def final_speaker(config, private=True):
    """Return the final speaker; full mode always belongs to star itself."""
    if config.get("coexist_mode") == MODES[0]:
        return "star"
    key = "final_speaker_private" if private else "final_speaker_group"
    raw = str(config.get(key) or "自动").strip()
    if raw in ("星芽", "star"):
        return "star"
    if raw in ("AstrBot Agent", "astrbot", "agent"):
        return "agent"
    return "agent" if external(config) else "star"


def uses(config, part):
    return not custom(config) or config.get("coexist_" + part, OPTIONS[part][0]) is True


def mood_enabled(config):
    return config.get("affect_mode", "assist") in ("assist", "shadow") and (
        not external(config) or uses(config, "mood")
    )


def extracting(config):
    return uses(config, "record") and config.get("auto_extract", True) is True


def learning(config):
    return bool(
        config.get("enabled", True)
        and config.get("experience_enabled", True)
        and config.get("dialogue_learning_enabled", True)
        and (extracting(config) or (custom(config) and uses(config, "learning")))
    )


def filter_tools(plugin, req, config):
    """Filter only this instance's tools on a private request copy.

    Args:
        plugin: Owning instance.
        req: Framework request.
        config: Effective settings for this turn.
    """
    tools = getattr(req, "func_tool", None)
    if not custom(config) or not getattr(tools, "tools", None):
        return
    kept = []
    for item in tools.tools:
        name = getattr(item, "name", "")
        owner = getattr(
            getattr(getattr(item, "_wrapped", item), "handler", None), "__self__", None
        )
        if owner is plugin:
            if name in TOOLS and not uses(config, TOOLS[name]):
                continue
            if (
                external(config)
                and name == "search_chat_archive"
                and not uses(config, "memory")
            ):
                continue
        kept.append(item)
    if len(kept) != len(tools.tools):
        req.func_tool = copy(tools)
        req.func_tool.tools = kept


def observe_send(event, state):
    """Collect only plain segments whose adapter send returned successfully.

    Args:
        event: Current private reply event.
        state: Turn-local receipt shared across callbacks.
    """
    original = event.send

    async def send(chain, *args, **kwargs):
        parts = [
            str(c.text)
            for c in getattr(chain, "chain", ()) or ()
            if type(c).__name__ == "Plain" and getattr(c, "text", "")
        ]
        result = await original(chain, *args, **kwargs)
        if result is not False and not state["finished"] and parts:
            state["sent"].append("".join(parts))
        return result

    event.send = send


async def prepare(plugin, event, req, owner, selected=None):
    """Observe one native request without taking over the reply.

    Args:
        plugin: Live plugin instance.
        event: Native AstrBot event.
        req: Incoming model request.
        owner: Configured private owner.
        selected: Settings resolved once for this request before tool filtering.

    Returns:
        Turn state, or None for unrelated or repeated requests.
    """
    if not owner or not event.is_private_chat() or str(event.get_sender_id()) != owner:
        return None
    if getattr(event, "_novira_turn", None) is not None:
        return None
    text = (event.message_str or "").strip()
    cfg = {
        k: v
        for k, v in (selected if selected is not None else plugin.config).items()
        if k.startswith("coexist_")
        or k
        in (
            "enabled",
            "auto_extract",
            "experience_enabled",
            "dialogue_learning_enabled",
            "affect_mode",
        )
    }
    components = getattr(getattr(event, "message_obj", None), "message", ()) or ()
    refs = [
        getattr(c, "url", None) or getattr(c, "file", None)
        for c in components
        if type(c).__name__ == "Image" and (uses(cfg, "meme") or uses(cfg, "draw"))
    ]
    if not text and not any(refs):
        return None
    key = plugin._behavior_request_key(event)
    cache = plugin.__dict__.setdefault("_novira_seen", OrderedDict())
    if key and key in cache:
        return None
    ids = plugin._obs_from_event(event)
    now = time.time()
    state = {
        "config": cfg,
        "at": now,
        "sent": [],
        "finished": False,
        "text": text,
        "owner": owner,
        "ids": ids,
        "facts": {},
        "bound": False,
        "key": key,
    }
    event._novira_turn = state
    if key:
        cache[key] = True
        if len(cache) > 512:
            cache.popitem(last=False)
    from .reply import prompt_profile

    profile = prompt_profile.config()
    notes = []
    if any(refs):
        try:
            import image_pool

            records = [
                {"ref": str(ref), "message_id": ids["message_id"]}
                for ref in refs
                if ref
            ]
            image_pool.remember(ids["session_id"], records)
        except Exception:
            LOG.exception("Native picture storage unavailable")
    if uses(cfg, "meme") or uses(cfg, "draw"):
        try:
            import image_pool

            catalog = image_pool.list_recent(ids["session_id"])[-6:]
            if catalog:
                event._nebula_media = {
                    "catalog": catalog,
                    "outcomes": [],
                    "receipts": {},
                    "plan": {"actions": []},
                    "context": "",
                }
                if any(refs):
                    notes.append(
                        "本轮收到原图，图片来源是对方。未调用工具前没有完成收藏或绘图。"
                    )
        except Exception:
            LOG.exception("Native picture catalog unavailable")
    history = plugin.history
    recent = history.turns(owner, 24) if history and uses(cfg, "history") else []
    source = {
        "role": "user",
        "text": text,
        "at": ids["occurred_at"] or now,
        "message_id": ids["message_id"],
        "sender_id": owner,
        "umo": ids["session_id"],
    }
    state["source"] = source
    if text and uses(cfg, "history") and history:
        try:
            from .store.archive import record

            history.append(owner, "user", text, source["at"], meta=source)
            history.save()
            record(
                plugin.store,
                owner,
                "user",
                text,
                source["at"],
                kind="private",
                meta=source,
            )
        except Exception:
            LOG.exception("Native user history unavailable")
    energy_text = ""
    sleep_enabled = False
    if uses(cfg, "energy"):
        try:
            from . import energy

            if energy.config()["enabled"]:
                sleep_enabled = True
                value = energy.consume()["value"]
                if profile["energy"] != "off":
                    energy_text = energy.describe(value)
                    if profile["energy"] == "detailed":
                        energy_text += " " + energy.hint_text(value)
                    notes.append("当前精力：" + energy_text.strip())
        except Exception:
            LOG.exception("Native energy unavailable")
    # Understanding still supplies reference resolution for memory and interaction.
    if text and (mood_enabled(cfg) or uses(cfg, "memory") or uses(cfg, "interaction")):
        try:
            from . import turn_understanding

            facts = turn_understanding.capture(
                plugin.store.db_path, now, owner_private=True, energy_text=energy_text,
                sleep_enabled=sleep_enabled
            )
            state["facts"] = facts
            task = None
            if plugin._claim_understanding(event, "coexistence"):
                task = plugin._schedule_affect(
                    text,
                    await asyncio.to_thread(plugin._persona_relation),
                    session_id=ids["session_id"],
                    message_id=ids["message_id"],
                    event_key=plugin._affect_event_key(event) or key,
                    occurred_at=ids["occurred_at"],
                    request_id=ids["message_id"] or key,
                    understanding_state=facts,
                    allow_emotion=mood_enabled(cfg),
                    understanding_context=turn_understanding.render(
                        facts, recent=recent[-10:]
                    ),
                )
            if task is not None:
                facts["meaning"] = await asyncio.wait_for(
                    asyncio.shield(task), timeout=12
                )
            if (
                mood_enabled(cfg)
                and cfg.get("affect_mode", "assist") == "assist"
                and profile["affect"] != "off"
            ):
                from .reply.persona import mood_text

                notes.append(mood_text(limit=1 if profile["affect"] == "basic" else 3))
        except Exception:
            LOG.exception("Native mood unavailable")
    if text and uses(cfg, "interaction"):
        try:
            from . import behavior_understanding as bu
            from .identity_who import persona_id, persona_prompt

            if getattr(plugin.behavior, "mode", "off") == "assist":
                rules = plugin.behavior.active_rules("dad", "private", limit=2)
                bundle = bu.context(
                    plugin.store.db_path,
                    owner="dad",
                    scope="private",
                    selected_ids=[r["id"] for r in rules],
                    identity=bu.identity_key(owner, persona_id(), persona_prompt()),
                )
                notes.append(bundle.get("prompt"))
            if key:
                state["interaction"] = {"hit_ids": [], "experience_ids": []}
            if not uses(cfg, "memory") and plugin.experiences.enabled:
                chosen = await asyncio.to_thread(plugin.experiences.select, text, owner)
                units = plugin.experiences.units(chosen) or []
                adjustments = await asyncio.to_thread(
                    plugin.experiences.adjustments,
                    text,
                    owner,
                    understanding=state["facts"],
                )
                units.extend(plugin.experiences.adjustment_units(adjustments) or [])
                notes.extend(u.get("text") for u in units[:4])
                if key:
                    state["interaction"]["experience_ids"] = [
                        u["id"] for u in units[:4] if u.get("kind") == "experience"
                    ]
        except Exception:
            LOG.exception("Native interaction unavailable")
    if text and uses(cfg, "promises"):
        try:
            from . import commitments, wish

            provider = plugin.context.get_using_provider()
            if provider is not None:
                try:
                    await wish.mark_fulfilled(
                        plugin.store.db_path, text, provider, recent=recent[-6:]
                    )
                except Exception:
                    LOG.exception("Native wish unavailable")
                if ids["message_id"]:
                    state["sources"] = recent + [source]
                    await commitments.assess_completion(
                        plugin.store.db_path,
                        state["sources"],
                        provider,
                        owner=owner,
                        now_ts=now,
                    )
        except Exception:
            LOG.exception("Native commitments unavailable")
    if text and uses(cfg, "proactive"):
        try:
            from .proactive.config import load_live_config

            live = load_live_config()
            if live.get("enabled") and live.get("send_enabled"):
                await plugin._detect_busy_window(text)
        except Exception:
            LOG.exception("Native busy state unavailable")
    for note in notes:
        if note:
            plugin._append(req, str(note))
    return state


async def finish(plugin, event, state):
    """Commit the joined, observed text once, without generating any reply.

    Args:
        plugin: Plugin instance.
        event: Sent event.
        state: Original settings and observed send receipts.
    """
    if state["finished"] or not state["sent"]:
        return
    state["finished"] = True
    reply = "\n".join(state["sent"]).strip()
    if not reply:
        return
    cfg, owner, now = state["config"], state["owner"], time.time()
    if state["text"] and uses(cfg, "history") and plugin.history:
        try:
            from .store.archive import record

            plugin.history.append(owner, "assistant", reply, now)
            plugin.history.save()
            record(plugin.store, owner, "assistant", reply, now, kind="private")
        except Exception:
            LOG.exception("Native assistant history unavailable")
    if state.get("sources"):
        try:
            from . import commitments

            await commitments.assess_completion(
                plugin.store.db_path,
                state["sources"],
                plugin.context.get_using_provider(),
                owner=owner,
                now_ts=now,
                sent_text=reply,
            )
        except Exception:
            LOG.exception("Native commitment mention unavailable")
    if state["text"]:
        await plugin.capture_turn(
            event, SimpleNamespace(completion_text=reply, _novira_receipt=True)
        )
