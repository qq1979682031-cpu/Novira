"""Select local responsibilities without changing other plugins or persistent switches."""

import logging
import re

LOG = logging.getLogger(__name__)

# These are functional roles, never plugin names. History and independent learning
# remain explicit user choices. The current reply itself belongs to AstrBot in shared mode.
ROLES = (
    "memory",
    "record",
    "interaction",
    "mood",
    "energy",
    "promises",
    "proactive",
    "voice",
    "draw",
    "meme",
)
POLICIES = ("自动", "星芽优先")
# A tool name is only evidence when this exact tool is active on this request.
TOOL_SETS = {
    "voice": ({"speak_aloud"}, {"text_to_speech"}),
    "draw": ({"draw_image"}, {"generate_image"}, {"text_to_image"}),
    "meme": ({"send_meme", "save_meme", "meme_check", "save_image"},),
}


def _congling(instance, event):
    """Optional read-only adapter. A yielded or unavailable service is not an owner."""
    cfg = instance.cfg
    if not cfg.bool("basic.enabled", True):
        return set()
    if event is not None and not instance.enabled_for(event):
        return set()
    roles = set()
    if (
        instance.memory is not None
        and cfg.bool("memory.enabled", True)
        and cfg.bool("basic.enable_private", True)
        and not (
            cfg.bool("compat.yield_memory", True)
            and instance.probe.should_yield("memory")
        )
    ):
        roles.update(("memory", "record"))
    if instance.proactive is not None and cfg.bool("proactive.enabled", False):
        roles.add("proactive")
    return roles


ADAPTERS = {"astrbot_plugin_congling": _congling}


def _tool_roles(tools, plugin):
    names = set()
    for item in tools:
        base = getattr(item, "_wrapped", item)
        if not getattr(base, "active", True):
            continue
        handler = getattr(base, "handler", None)
        if not handler or getattr(handler, "__self__", None) is plugin:
            continue
        names.add(getattr(base, "name", ""))
    return {
        key for key, choices in TOOL_SETS.items() if any(s <= names for s in choices)
    }


def valid_policy(value):
    return isinstance(value, str) and (
        value in POLICIES or bool(re.fullmatch(r"plugin:[\w.\-]{1,128}", value))
    )


def snapshot(plugin, event=None, req=None):
    """Fresh snapshot. Ignore unknown, disabled, out-of-scope and already-yielding providers."""
    found = {}
    available = {}

    def add(role, label):
        names = found.setdefault(role, [])
        if label not in names:
            names.append(label)

    try:
        stars = list(plugin.context.get_all_stars() or ())
    except Exception:
        LOG.debug("Could not read AstrBot plugin list", exc_info=True)
        stars = []
    allow = getattr(event, "plugins_name", None)
    for meta in stars:
        try:
            instance = getattr(meta, "star_cls", None)
            if (
                instance is None
                or instance is plugin
                or isinstance(instance, type)
                or not getattr(meta, "activated", False)
                or getattr(instance, "_stopping", False) is True
            ):
                continue
            name = str(getattr(meta, "name", "") or getattr(meta, "root_dir_name", ""))
            if not valid_policy("plugin:" + name) or getattr(meta, "reserved", False):
                continue
            if getattr(instance, "enabled", None) is False:
                continue
            if getattr(instance, "config", None) is not None:
                settings = instance.config
                if isinstance(settings, dict) and settings.get("enabled") is False:
                    continue
            if allow is not None and "*" not in allow and name not in allow:
                continue
            label = str(getattr(meta, "display_name", "") or name)[:64]
            adapter = ADAPTERS.get(name)
            if adapter:
                if not instance.cfg.bool("basic.enabled", True):
                    continue
                roles = adapter(instance, event)
                # The adapter only knows these responsibilities.
                unavailable = {"memory", "record", "proactive"} - roles
            else:
                # Opt-in, declarative capability map. True means currently handling
                # that role, not merely being able to handle it. No arbitrary callbacks.
                declared = getattr(instance, "novira_capabilities", None)
                declared = declared if isinstance(declared, dict) else {}
                roles = {key for key in ROLES if declared.get(key) is True}
                unavailable = {key for key in ROLES if declared.get(key) is False}
            available[name] = {"label": label, "unavailable": sorted(unavailable)}
            for role in sorted(roles):
                add(role, label)
        except Exception:
            LOG.debug("Ignoring unavailable capability information", exc_info=True)
    try:
        toolset = (
            plugin.context.get_llm_tool_manager().get_full_tool_set()
            if req is None
            else getattr(req, "func_tool", None)
        )
        for role in _tool_roles(getattr(toolset, "tools", ()) or (), plugin):
            add(role, "外部工具")
    except Exception:
        LOG.debug("Tool information unavailable", exc_info=True)
    return {"providers": found, "plugins": available}


def resolve(plugin, event=None, req=None):
    """Only narrow the current turn. Never enable an explicitly disabled feature."""
    original = plugin.config
    if original.get("coexist_mode") != "插件共存":
        return original
    values = dict(original)
    view = snapshot(plugin, event, req)
    for key in ROLES:
        choice = original.get("coexist_policy_" + key, "自动")
        if not valid_policy(choice):
            choice = "自动"
        if choice == "自动":
            give_way = bool(view["providers"].get(key))
        elif choice.startswith("plugin:"):
            peer = view["plugins"].get(choice[7:])
            give_way = peer is not None and key not in peer["unavailable"]
        else:
            give_way = False
        if give_way:
            values["coexist_" + key] = False
    return values
