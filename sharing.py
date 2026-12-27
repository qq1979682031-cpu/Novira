"""Select local responsibilities without changing other plugins or persistent switches."""

from astrbot.api import logger
import re

LOG = logger

# These are functional roles, never plugin names. History and independent learning
# remain explicit user choices. Reply ownership is configured separately.
ROLES = (
    "web",
    "compose",
    "understanding",
    "group",
    "profile",
    "life",
    "diary",
    "qq",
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
POLICIES = ("自动", "星芽优先", "自动让位")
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


def _tool_roles(tools, plugin, declined=None):
    names = set()
    for item in tools:
        base = getattr(item, "_wrapped", item)
        if not getattr(base, "active", True):
            continue
        handler = getattr(base, "handler", None)
        if not handler or getattr(handler, "__self__", None) is plugin:
            continue
        name = getattr(base, "name", "")
        if any(name in family for role in (declined or {}).get(id(getattr(handler, "__self__", None)), ())
               for family in TOOL_SETS.get(role, ())):
            continue
        names.add(name)
    return {
        key for key, choices in TOOL_SETS.items() if any(s <= names for s in choices)
    }


def valid_policy(value):
    return isinstance(value, str) and (
        value in POLICIES or bool(re.fullmatch(r"(?:plugin:|指定:|核验:)[\w.\-]{1,128}", value))
    )


def snapshot(plugin, event=None, req=None):
    """Fresh snapshot. Ignore unknown, disabled, out-of-scope and already-yielding providers."""
    found = {}
    available = {}
    declined = {}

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
    receipts = getattr(event, "novira_handoffs", None)
    receipts = receipts if isinstance(receipts, dict) else {}
    for meta in stars:
        try:
            instance = getattr(meta, "star_cls", None)
            name = str(getattr(meta, "name", "") or getattr(meta, "root_dir_name", ""))
            if (not valid_policy("plugin:" + name) or getattr(meta, "reserved", False)
                    or instance is plugin or (allow is not None and "*" not in allow and name not in allow)):
                continue
            status = receipts.get(name)
            if isinstance(status, dict):
                # A stopped peer may have already acted before it went offline.
                held = sorted(k for k in ROLES if status.get(k) in ("done", "processing", "unknown"))
                if held:
                    label = str(getattr(meta, "display_name", "") or name)[:64]
                    available[name] = {"label": label, "roles": held, "unavailable": sorted(set(ROLES)-set(held))}
                    for k in held:
                        add(k, label)
            if (
                instance is None
                or isinstance(instance, type)
                or not getattr(meta, "activated", False)
                or getattr(instance, "_stopping", False) is True
            ):
                continue
            if getattr(instance, "enabled", None) is False:
                continue
            if getattr(instance, "config", None) is not None:
                settings = instance.config
                if isinstance(settings, dict) and settings.get("enabled") is False:
                    continue
            label = str(getattr(meta, "display_name", "") or name)[:64]
            adapter = ADAPTERS.get(name)
            if adapter:
                if not instance.cfg.bool("basic.enabled", True):
                    continue
                roles = set(adapter(instance, event))
                # The adapter only knows these responsibilities.
                unavailable = {"memory", "record", "proactive"} - roles
            else:
                # Opt-in, declarative capability map. True means currently handling
                # that role, not merely being able to handle it. No arbitrary callbacks.
                declared = getattr(instance, "novira_capabilities", None)
                declared = declared if isinstance(declared, dict) else {}
                roles = {key for key in ROLES if declared.get(key) is True}
                unavailable = {key for key in ROLES if declared.get(key) is False}
            # Optional per-event receipts from a participating provider. Absence is
            # not proof of a failed send. Never let one peer clear another's claim.
            if isinstance(status, dict):
                for role in ROLES:
                    value = status.get(role)
                    if value == "not_started":
                        declined.setdefault(id(instance), set()).add(role)
                        roles.discard(role)
                        unavailable.add(role)
                    elif value in ("processing", "done", "unknown"):
                        roles.add(role)
                        unavailable.discard(role)
            available[name] = {"label": label, "roles": sorted(roles), "unavailable": sorted(unavailable)}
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
        for role in _tool_roles(getattr(toolset, "tools", ()) or (), plugin, declined):
            add(role, "外部工具")
    except Exception:
        LOG.debug("Tool information unavailable", exc_info=True)
    return {"providers": found, "plugins": available}


def _choice(config, raw):
    """Old free-mode settings often contain inactive automatic or named policies."""
    if valid_policy(raw) and (raw == "自动让位" or raw.startswith(("指定:", "核验:"))):
        return raw
    if config.get("coexist_mode") == "插件共存":
        if not valid_policy(raw) or raw == "自动":
            return "自动让位"
        if raw.startswith("plugin:"):
            return "指定:" + raw[7:]
    return "星芽优先"


def policies(original):
    for key in ROLES:
        raw = original.get("coexist_policy_" + key, "自动")
        yield key, _choice(original, raw)


def panel_config(config):
    """Project old settings without writing them or changing the effective speaker."""
    values = dict(config)
    for key, choice in policies(config):
        values["coexist_policy_" + key] = choice
    if config.get("coexist_mode") == "插件共存":
        values["coexist_mode"] = "自由组合"
        for room in ("private", "group"):
            key = "final_speaker_" + room
            star = str(config.get(key, "")).strip() in ("星芽", "star")
            values[key] = "星芽" if star else "AstrBot Agent"
    return values


def needs_view(config):
    return config.get("coexist_mode") in ("插件共存", "自由组合") and any(
        config.get("coexist_" + key, True) and choice != "星芽优先"
        for key, choice in policies(config)
    )


def resolve(plugin, event=None, req=None):
    """Only narrow the current turn. Never enable an explicitly disabled feature."""
    original = plugin.config
    if not needs_view(original):
        return original
    return apply_view(original, snapshot(plugin, event, req))


def apply_view(original, view):
    """The panel and the running plugin use the same resolution rules."""
    values = dict(original)
    if original.get("coexist_mode") not in ("插件共存", "自由组合"):
        return values
    for key, choice in policies(original):
        if choice == "自动让位":
            give_way = bool(view.get("providers", {}).get(key))
        elif choice.startswith(("指定:", "核验:")):
            peer = view.get("plugins", {}).get(choice[3:])
            # Historical and explicitly forced assignments retain ownership.
            give_way = (peer is not None and key not in peer.get("unavailable", ())
                        and (choice.startswith("指定:") or key in peer.get("roles", ())))
        else:
            give_way = False
        if give_way:
            values["coexist_" + key] = False
    return values


def routing_keys(config):
    """Never attach the complete plugin configuration or credentials to an event."""
    return {key: value for key, value in config.items() if key.startswith(("coexist_", "final_speaker_"))
            or key in ("enabled", "auto_extract", "affect_mode", "dialogue_learning_enabled", "experience_enabled")}


def for_event(plugin, event, req=None):
    """Use one decision from admission to receipt, without mutating shared settings."""
    selected = getattr(event, "_novira_selected", None)
    if not isinstance(selected, dict):
        selected = routing_keys(resolve(plugin, event, req))
        event._novira_selected = selected
    return selected
